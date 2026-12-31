"""Boundary between the HTTP API and the analysis pipeline."""

import asyncio
import logging
import time

from pydantic import ValidationError

from . import hybrid, limits, provider, rules
from .drafts import build_draft
from .evidence import EvidenceError, check_website, review
from .schemas import AnalysisRequest, AnalysisResponse, ModelAnalysis
from .scoring import readiness

PRIORITIES = {"high": 0, "medium": 1, "low": 2}


class InvalidAnalysis(Exception):
    def __init__(self, seconds: int | None = None):
        self.seconds = seconds


def rejection_category(exc: Exception, stage: str) -> str:
    if isinstance(exc, (hybrid.ReviewError, EvidenceError)):
        return exc.category
    if isinstance(exc, provider.Incomplete):
        return "incomplete_output"
    if isinstance(exc, ValidationError):
        return "candidate_schema" if stage == "provider" else "response_schema"
    return "invalid_payload" if stage == "provider" else "reconciliation"


def assemble(request: AnalysisRequest, data: ModelAnalysis) -> AnalysisResponse:
    mode = data.detected_type if request.mode == "auto" else request.mode
    website = mode == "website"
    by_id = {f.id: f for f in data.findings}
    if not by_id or len(by_id) != len(data.findings):
        raise ValueError("Return nonempty findings with unique IDs.")
    unresolved = {f.id for f in data.findings if f.status != "confirmed"}
    referenced = {key for question in data.questions for key in question.finding_ids}
    if unresolved != referenced:
        raise ValueError("Questions must cover all unresolved IDs and only those IDs.")
    findings = review(request.text, data.findings, website)
    score = readiness(findings) if website else None
    if website:
        check_website(request.text, by_id)
    return AnalysisResponse(
        detected_type=data.detected_type,
        effective_type=mode,
        findings=findings,
        questions=sorted(data.questions, key=lambda q: PRIORITIES[q.priority]),
        readiness=score,
        draft=build_draft(findings, website),
    )


async def run(request: AnalysisRequest, address: str = "local") -> AnalysisResponse:
    ledger = limits.ledger
    primary = provider.primary()
    async with asyncio.timeout(30):
        # Even a loopback peer can be a reverse proxy. HTTP always uses public
        # caps. Only the separate local evaluator can opt into development limits.
        with ledger.admit(address, public=True) as ticket:
            observations = rules.extract_website(request.text) if request.mode != "general" else None
            name = ledger.route(primary)
            correction = None
            reason = "upstream_hold" if name == "gemini" else "primary"
            for attempt in (1, 2):
                call = provider.prepare(name, request, correction, observations=observations)
                try:
                    row = ledger.reserve(ticket, call, public=True)
                except (provider.RateLimited, provider.TooLarge) as blocked:
                    if correction:
                        raise InvalidAnalysis(getattr(blocked, "seconds", None)) from None
                    raise
                failure = None
                stage = "provider"
                started = time.monotonic()
                try:
                    candidate = await provider.fetch(call)
                    stage = "reconcile"
                    return hybrid.reconcile(request, observations, candidate)
                except (provider.Throttled, provider.Temporary, TimeoutError) as exc:
                    failure = exc
                    if attempt == 2 or name != "groq" or not limits.gemini_enabled():
                        raise
                    name = "gemini"
                except (ValueError, provider.Incomplete) as exc:
                    failure = exc
                    call.category = rejection_category(exc, stage)
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    ledger.finish(row, call, failure)
                    outcome = type(failure).__name__ if failure else "verified"
                    logging.getLogger("briefready").log(
                        logging.WARNING if failure else logging.INFO,
                        "request=%s provider=%s model=%s attempt=%d route=%s ms=%d outcome=%s stage=%s "
                        "http=%s finish=%s category=%s",
                        ticket, call.name, call.payload.get("model", provider.HELIUM),
                        attempt, reason, (time.monotonic()-started)*1000, outcome, stage,
                        call.status, call.finish, call.category,
                    )
                    reason = outcome
                if isinstance(failure, (ValueError, provider.Incomplete)):
                    # Reconcile usage first. Never sleep through the shared deadline or
                    # reserve an ineligible correction just to learn the retry delay.
                    delay = ledger.retry_delay(ticket, call, public=True)
                    if delay or attempt == 2 or name != "groq" or isinstance(failure, provider.Incomplete):
                        logging.getLogger("briefready").warning(
                            "request=%s correction=skipped category=%s retry_after=%s",
                            ticket, call.category, delay or None,
                        )
                        raise InvalidAnalysis(delay or None)
                    correction = "Follow the schema and review every requested ID with exact evidence."

