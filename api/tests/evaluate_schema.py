"""Bounded local evaluation with the demo ledger. Never called by the public API."""
import asyncio
import os
import sys
import time
from unittest.mock import patch

from pydantic import ValidationError

from app import analysis, limits, provider, website
from app.schemas import AnalysisRequest
from tests.checkpoint import CASES, verify


def check_questions(result):
    unresolved = {f.id for f in result.findings if f.status != "confirmed"}
    assert {k for q in result.questions for k in q.finding_ids} == unresolved
    if result.effective_type == "website":
        assert len(result.questions) == len(unresolved)
        for q in result.questions:
            assert len(q.finding_ids) == 1
            assert (q.priority, q.text) == website.QUESTIONS[q.finding_ids[0]]


async def run_case(case, name):
    source, _, expected = CASES[case]
    fixed = expected is not None
    request = AnalysisRequest(text=source, mode="website" if fixed else "auto")
    call = provider.prepare(name, request, fixed_website=fixed)
    db = limits.ledger
    started = time.monotonic()
    stage = "admission"
    failure = None
    try:
        async with asyncio.timeout(30):
            with db.admit("schema-evaluation" if name == "groq" else "flash-evaluation") as ticket:
                row = db.reserve(ticket, call)
                stage = "provider"
                try:
                    data = await provider.fetch(call)
                    stage = "assembly"
                    result = analysis.assemble(request, data)
                    stage = "fixture"
                    if fixed:
                        print("statuses", {f.id: f.status for f in result.findings}, flush=True)
                    verify(case, result)
                    check_questions(result)
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    db.finish(row, call, failure)
        print(case, "pass", result.readiness, "questions", len(result.questions), flush=True)
        return "pass"
    except ValidationError as exc:
        code = exc.errors(include_input=False)[0]["type"]
        print(case, "invalid schema", code, flush=True)
        return "schema"
    except (ValueError, AssertionError) as exc:
        # Only local validation constants. Never print evidence or raw model data.
        reason = str(exc) if type(exc) is ValueError and stage != "fixture" else stage
        print(case, "rejected", reason, flush=True)
        return reason
    except (provider.Temporary, TimeoutError):
        print(case, "transient failure", flush=True)
        return "transient"
    except (provider.AnalysisUnavailable, provider.Incomplete,
            provider.RateLimited, provider.TooLarge) as exc:
        print(case, stage, type(exc).__name__, getattr(exc, "seconds", None), flush=True)
        return "stop"
    finally:
        print("seconds", round(time.monotonic()-started, 2), "http", call.status, "finish", call.finish,
              "response_bytes", call.response_bytes, "total_tokens", call.used,
              "output_tokens", call.completion, "version", call.reported_model,
              "category", call.category, flush=True)


async def main(name="groq"):
    outcomes = []
    start = time.monotonic()
    for i, case in enumerate(("sample", "simple", "conflict", "logo")):
        if i:
            # Respect one provider start per 61s and three admissions in five minutes.
            await asyncio.sleep(max(62, start + 301 - time.monotonic() if i == 3 else 0))
        outcome = await run_case(case, name)
        if outcome == "stop" or (outcome != "pass" and outcome in outcomes):
            return False
        outcomes.append(outcome)
    return outcomes == ["pass"] * 4


if __name__ == "__main__":
    if sys.argv[1:] == ["--flash-free-quota-checked"]:
        # One isolated comparison process. No app router, server settings or .env edits.
        # Free project: 5 RPM, 20 RPD and 250K TPM. Impose a lower local token budget.
        url = provider.GOOGLE.replace(provider.HELIUM, "gemini-3.5-flash")
        with patch.object(provider, "GOOGLE", url), patch.dict(
            os.environ, BR_GEMINI_VERIFIED="1", BR_GEMINI_RPM="5", BR_GEMINI_RPD="20",
            BR_GEMINI_TPM="250000", BR_GEMINI_TPD="40000"
        ):
            raise SystemExit(0 if asyncio.run(main("gemini")) else 1)
    if sys.argv[1:]:
        raise SystemExit("Unsupported evaluation option")
    raise SystemExit(0 if asyncio.run(main()) else 1)
