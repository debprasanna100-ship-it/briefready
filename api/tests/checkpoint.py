"""Explicit, fictional adapter checks. Never run as part of offline discovery."""
import asyncio
import sys
import time
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app.main import app  # load server configuration
from app import provider, analysis
from app.scoring import DECISIONS
from app.schemas import AnalysisRequest
from tests.test_analysis import SAMPLE

LITE = "gemini-3.5-flash-lite"

SIMPLE = "Build a three-page website for my café. The pages are Home, Menu and Contact. I’ll provide the logo. Make it modern and have it ready by January 20."
CONFLICT = "Hey, we need a five-page website for our new café: Home, Menu, About, Gallery and Contact. Actually, we might also need an online ordering page, so maybe six pages. Please follow the style of the reference websites we'll send you. Our designer will supply the logo. We need the first draft by February 10, and our marketing manager will approve it once the mobile layout and menu links work correctly."
CASES = {
    "sample": (SAMPLE, "auto", {"page_count", "logo_provider"}),
    "simple": (SIMPLE, "auto", {"page_count", "page_names", "logo_provider"}),
    "conflict": (CONFLICT, "auto", {"logo_provider", "first_draft", "approval"}),
    "logo": ("Design a logo for my bakery.", "auto", None),
    "override": (SAMPLE, "general", None),
}


def verify(case, result):
    source, _, expected = CASES[case]
    if expected is None:
        assert result.effective_type == "general" and result.readiness is None
        if case == "logo":
            assert any("logo" in e.quote.lower() for f in result.findings for e in f.evidence)
    else:
        states = {f.id: f.status for f in result.findings if f.id in DECISIONS}
        missing = {"sample": {"page_names", "approval"}, "simple": {"approval"},
                   "conflict": set()}[case]
        assert states == {k: "confirmed" if k in expected else "missing" if k in missing
                          else "unclear" for k in DECISIONS}
        assert result.readiness.confirmed == len(expected)
        assert result.readiness.percent == round(len(expected) * 100 / 6, 1)
        evidence = {f.id: " ".join(s.quote.lower() for s in f.evidence) for f in result.findings}
        assert "logo" in evidence["logo_provider"]
        if case == "simple":
            assert all(name in evidence["page_names"] for name in ("home", "menu", "contact"))
        if case == "conflict":
            assert "designer" in evidence["logo_provider"]
            assert "first draft" in evidence["first_draft"] and "february 10" in evidence["first_draft"]
            assert "online ordering" in evidence["page_names"]
            words = evidence["approval"]
            assert all(term in words for term in ("marketing manager", "mobile layout", "menu links"))
    encoded = source.encode("utf-16-le")
    for finding in result.findings:
        for span in finding.evidence:
            assert encoded[2 * span.start:2 * span.end].decode("utf-16-le") == span.quote


async def check(name, case):
    source, mode, _ = CASES[case]
    request = AnalysisRequest(text=source, mode=mode)
    call = provider.prepare(name, request)
    print(name, case, "reservation", call.reservation, flush=True)
    start = time.monotonic()
    stage = "provider"
    try:
        async with asyncio.timeout(30):
            data = await provider.fetch(call)
            stage = "validation"
            for f in data.findings:
                if f.id in DECISIONS:
                    print(f.id, f.status, "null", f.value is None, "quotes", len(f.quotes),
                          "exact", all(q in source for q in f.quotes))
            result = analysis.assemble(request, data)
            stage = "fixture"
            verify(case, result)
        print("verified", result.readiness, flush=True)
    except ValidationError as exc:
        print("schema", [err["type"] for err in exc.errors(include_input=False)])
        return False
    except Exception as exc:
        print("failed", stage, type(exc).__name__, call.category,
              str(exc) if stage == "validation" and type(exc) is ValueError else "", flush=True)
        if isinstance(exc, provider.RateLimited):
            raise SystemExit("Stopping on upstream rate limit.")
        return False
    finally:
        print("HTTP", call.status, "finish", call.finish, "tokens", call.used,
              "completion", call.completion, "thinking", call.thoughts,
              "seconds", round(time.monotonic()-start, 2), flush=True)
    return True


if __name__ == "__main__":
    async def suite(name, *cases):
        if name not in {"gemini", "groq", LITE} or not 1 <= len(cases) <= 5 or len(set(cases)) != len(cases):
            raise SystemExit("Specify provider and 1–5 fictional cases.")
        if name == LITE:
            url = provider.GOOGLE.replace(provider.HELIUM, LITE)
            async with asyncio.timeout(14), httpx.AsyncClient(timeout=14) as client:
                meta = await client.get(url.split(":generateContent")[0],
                                        headers={"x-goog-api-key": provider.key("gemini")})
            if (meta.status_code != 200 or meta.json().get("name") != "models/" + LITE
                    or "generateContent" not in meta.json().get("supportedGenerationMethods", [])):
                raise SystemExit(f"Comparison access unavailable, HTTP {meta.status_code}")
            print(LITE, "access confirmed", flush=True)
            with patch.object(provider, "GOOGLE", url):
                return await suite("gemini", *cases)
        passed = True
        for index, case in enumerate(cases):
            if index:
                await asyncio.sleep(62)
            passed &= await check(name, case)
        return passed

    raise SystemExit(0 if asyncio.run(suite(*sys.argv[1:])) else 1)
