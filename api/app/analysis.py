"""Boundary between the HTTP API and the analysis pipeline."""

import asyncio
import logging
import time

from . import limits, provider
from .drafts import build_draft
from .evidence import check_website, review
from .schemas import AnalysisRequest, AnalysisResponse, ModelAnalysis
from .scoring import readiness

PRIORITIES = {"high": 0, "medium": 1, "low": 2}


class InvalidAnalysis(Exception):
    pass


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
    if not provider.key("groq"):
        raise provider.AnalysisUnavailable
    async with asyncio.timeout(30):
        with ledger.admit(address) as ticket:
            name = ledger.route()
            correction = None
            reason = "upstream_hold" if name == "gemini" else "primary"
            for attempt in (1, 2):
                call = provider.prepare(name, request, correction)
                try:
                    row = ledger.reserve(ticket, call)
                except provider.RateLimited:
                    if correction:
                        raise InvalidAnalysis from None
                    raise
                failure = None
                started = time.monotonic()
                try:
                    data = await provider.fetch(call)
                    return assemble(request, data)
                except (provider.Throttled, provider.Temporary, TimeoutError) as exc:
                    failure = exc
                    if attempt == 2 or name == "gemini" or not limits.enabled():
                        raise
                    name = "gemini"
                except ValueError as exc:
                    failure = exc
                    if attempt == 2 or name == "gemini":
                        raise InvalidAnalysis from None
                    correction = str(exc) if type(exc) is ValueError else "Follow the supplied schema."
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    ledger.finish(row, call, failure)
                    outcome = type(failure).__name__ if failure else "verified"
                    logging.getLogger("briefready").info(
                        "request=%s model=%s attempt=%d route=%s ms=%d outcome=%s "
                        "http=%s finish=%s category=%s",
                        ticket, provider.MODEL if call.name == "groq" else provider.HELIUM,
                        attempt, reason, (time.monotonic()-started)*1000, outcome,
                        call.status, call.finish, call.category,
                    )
                    reason = outcome

