import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import analysis, limits, provider as p
from app.main import app
from app.schemas import AnalysisRequest
from tests.test_analysis import SAMPLE, website
from tests.checkpoint import SIMPLE, CONFLICT, verify
from app.schemas import Question


def hybrid_json(data=None):
    src = data or website()
    return json.dumps({
        "detected_type": src.detected_type,
        "findings": [f.model_dump() for f in src.findings],
        "counterevidence": [],
    })


def success(gemini=False, finish=None, content=None):
    content = content or hybrid_json()
    if gemini:
        return httpx.Response(200, json={"candidates": [{
            "finishReason": finish or "STOP", "content": {"parts": [{"text": content}]}
        }]})
    return httpx.Response(200, json={"choices": [{
        "finish_reason": finish or "stop", "message": {"content": content}
    }]})


class Reliability(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 10000
        self.db = limits.Ledger(Path(tmp) / "limits.db", clock=lambda: self.now)
        self.enterContext(patch.object(limits, "ledger", self.db))
        self.enterContext(patch.dict(os.environ, {
            "GROQ_API_KEY": "mock-primary", "GEMINI_API_KEY": "mock-secondary",
            "BR_PRIMARY_PROVIDER": "groq", "BR_GEMINI_VERIFIED": "0", "BR_GEMINI_RPM": "4", "BR_GEMINI_RPD": "100",
            "BR_GEMINI_TPM": "100000", "BR_GEMINI_TPD": "200000",
        }))
        self.post = self.enterContext(patch("httpx.AsyncClient.post"))
        # Preserve historical fallback simulations without a runtime activation flag.
        self.enterContext(patch.object(limits, "gemini_enabled", return_value=True))
        self.request = AnalysisRequest(text=SAMPLE)

    async def test_cafes_through_fallback(self):
        for case, source, decisions in [
            ("simple", SIMPLE, [
                ("3", ["three-page"]), ("Home, Menu and Contact", ["Home", "Menu", "Contact"]),
                (None, ["modern"]), ("Client", ["I’ll provide the logo"]),
                (None, ["by January 20"]), (None, []),
            ]),
            ("conflict", CONFLICT, [
                (None, ["five-page", "six pages"]),
                (None, ["Home, Menu, About, Gallery and Contact", "online ordering page"]),
                (None, ["reference websites we'll send you"]),
                ("Designer", ["Our designer will supply the logo"]),
                ("February 10", ["first draft by February 10"]),
                ("Marketing manager after checks", ["marketing manager",
                    "mobile layout and menu links work correctly"]),
            ]),
        ]:
            self.now += 301
            data = website()
            data.questions = []
            for finding, (value, quotes) in zip(data.findings, decisions, strict=True):
                finding.value, finding.quotes = value, quotes
                finding.status = "confirmed" if value else "unclear" if quotes else "missing"
                if not value:
                    data.questions.append(Question(text="Please clarify", priority="high",
                                                   finding_ids=[finding.id]))
            self.post.side_effect = [httpx.Response(503), success(True, content=hybrid_json(data))]
            result = await analysis.run(AnalysisRequest(text=source))
            verify(case, result)

    async def test_transient_only(self):
        for status in [429, 500, 502, 503, 504, None]:
            self.now += 86401
            self.post.reset_mock()
            self.post.side_effect = [httpx.Response(status) if status else httpx.ReadTimeout(""),
                                     success(True)]
            result = await analysis.run(self.request)
            self.assertEqual(result.readiness.percent, 33.3)
            self.assertEqual([c.args[0] for c in self.post.await_args_list], [p.URL, p.GOOGLE])
            payload = self.post.await_args.kwargs["json"]
            self.assertEqual(payload["contents"][0]["parts"][0]["text"], SAMPLE)
            self.assertNotIn("mock-secondary", str(payload))

    def test_google_diagnostics_are_bounded(self):
        call = p.prepare("gemini", self.request)
        settings = call.payload["generationConfig"]
        self.assertEqual(settings["thinkingConfig"], {"thinkingLevel": "minimal"})
        self.assertEqual(settings["maxOutputTokens"], 768)
        self.assertEqual(settings["responseJsonSchema"], p.gemini_schema())
        self.assertTrue(p.GOOGLE.endswith("/v1beta/models/gemini-helium:generateContent"))
        with self.assertRaises(p.Temporary):
            p.decode(call, httpx.Response(503, json={"error": {"status": "UNAVAILABLE",
                                                               "message": "private-response"}}))
        self.assertEqual((call.status, call.category), (503, "UNAVAILABLE"))
        self.assertNotIn("private-response", repr(call))
        call = p.prepare("gemini", self.request)
        with self.assertRaises(p.Incomplete):
            p.decode(call, success(True, "MAX_TOKENS"))
        self.assertEqual(call.finish, "MAX_TOKENS")
        with self.assertRaises(p.Incomplete):
            p.decode(call, success(True, "arbitrary sensitive reason"))
        self.assertEqual(call.finish, "unknown")
        self.assertNotIn(SAMPLE, repr(call))

    async def test_logs_exclude_sensitive_text_and_provider_messages(self):
        self.post.side_effect = [httpx.Response(503, text="sensitive upstream message"),
                                 success(True)]
        with self.assertLogs("briefready", level="INFO") as captured:
            await analysis.run(self.request)
        log = " ".join(captured.output)
        self.assertIn("http=503", log)
        self.assertIn("finish=STOP", log)
        for private in (SAMPLE, "sensitive upstream message", "mock-primary", "mock-secondary"):
            self.assertNotIn(private, log)

    def test_combined_token_budget_includes_reasoning(self):
        data = success(True).json()
        data["usageMetadata"] = {"candidatesTokenCount": 751, "thoughtsTokenCount": 18}
        call = p.prepare("gemini", self.request)
        with self.assertRaises(p.Incomplete):
            p.decode(call, httpx.Response(200, json=data))
        self.assertEqual(call.completion, 769)

    def test_reject_inconsistent_nullable_values(self):
        for index, value in ((0, None), (1, "unknown"), (2, "vague")):
            data = website()
            data.findings[index].value = value
            with self.assertRaises(ValueError):
                analysis.assemble(self.request, data)

    async def test_real_hold_and_expiry(self):
        self.post.side_effect = [httpx.Response(429, headers={"Retry-After": "180"}),
                                 success(True), success(True), success()]
        await analysis.run(self.request)
        self.now += 1
        with self.assertRaises(p.RateLimited):
            await analysis.run(self.request)
        self.now += 61
        await analysis.run(self.request)
        self.now += 118
        await analysis.run(self.request)
        self.assertEqual([c.args[0] for c in self.post.await_args_list],
                         [p.URL, p.GOOGLE, p.GOOGLE, p.URL])

    async def test_no_bypass_on_local_limits_or_unverified_access(self):
        self.post.return_value = success()
        await analysis.run(self.request)
        with self.assertRaises(p.RateLimited):
            await analysis.run(self.request)
        self.assertEqual(self.post.await_count, 1)
        self.now += 62
        with patch.object(limits, "gemini_enabled", return_value=False):
            self.post.return_value = httpx.Response(503)
            with self.assertRaises(p.AnalysisUnavailable):
                await analysis.run(self.request)
        self.assertEqual(self.post.await_count, 2)

    async def test_budget_blocks_fallback(self):
        for settings in [dict(BR_TOTAL_DAY="1"), dict(BR_TOTAL_TPD="4000"),
                         dict(BR_BUDGET_MICRO_USD="10", BR_GROQ_MAX_MICRO_USD="6",
                              BR_GEMINI_MAX_MICRO_USD="6")]:
            self.now += 86401
            self.post.reset_mock()
            self.post.return_value = httpx.Response(503)
            with patch.dict(os.environ, **settings), self.assertRaises(p.RateLimited):
                await analysis.run(self.request)
            self.assertEqual(self.post.await_count, 1)

    async def test_no_third_call_or_unverified_result(self):
        for second in [httpx.Response(503), success(True, "MAX_TOKENS"),
                       success(True, content=hybrid_json().replace("modern", "fake"))]:
            self.now += 86401
            self.post.reset_mock()
            self.post.side_effect = [httpx.Response(502), second]
            with self.assertRaises((p.AnalysisUnavailable, p.Incomplete, analysis.InvalidAnalysis)):
                await analysis.run(self.request)
            self.assertEqual(self.post.await_count, 2)

    async def test_permanent_safety_and_validation_stop(self):
        for first in [httpx.Response(401), httpx.Response(400), httpx.Response(403),
                      httpx.Response(429, text="Request too large"),
                      success(finish="content_filter"), success(finish="length"),
                      success(content="{" ), success(content=" " * 65537),
                      httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})]:
            self.now += 86401
            self.post.reset_mock()
            self.post.return_value = first
            with self.assertRaises((p.AnalysisUnavailable, p.Incomplete, p.TooLarge, analysis.InvalidAnalysis)):
                await analysis.run(self.request)
            self.assertEqual(self.post.await_count, 1)

    async def test_three_analyses_and_overlap(self):
        self.post.return_value = success()
        with self.db.admit("visitor"):
            for address in ("visitor", "other"):
                with self.assertRaises(p.RateLimited):
                    await analysis.run(self.request, address)
        self.post.assert_not_awaited()
        for _ in range(3):
            await analysis.run(self.request)
            self.now += 61
        with self.assertRaises(p.RateLimited) as caught:
            await analysis.run(self.request)
        self.assertEqual(caught.exception.seconds, 117)
        self.now += 117
        await analysis.run(self.request)

    async def test_cancel_releases_slot_and_preserves_attempt(self):
        self.post.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await analysis.run(self.request)
        with self.db.admit("another"):
            pass
        with self.assertRaises(p.RateLimited):
            await analysis.run(self.request)
        self.assertEqual(self.post.await_count, 1)

    async def test_overlapping_visitors_at_http_boundary(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_provider(*args, **kwargs):
            started.set()
            await release.wait()
            return success()

        self.post.side_effect = slow_provider

        async def submit(ip):
            transport = httpx.ASGITransport(app=app, client=(ip, 1234))
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request("POST", "/api/analyze", json={"text": SAMPLE})

        first = asyncio.create_task(submit("192.0.2.1"))
        try:
            await asyncio.wait_for(started.wait(), 2)
            for address in ("192.0.2.1", "192.0.2.2"):
                busy = await submit(address)
                self.assertEqual(busy.status_code, 429)
                self.assertNotIn("readiness", busy.json())
        finally:
            release.set()
            self.assertEqual((await first).status_code, 200)
        retry = await submit("192.0.2.2")
        self.assertEqual(retry.headers["Retry-After"], "61")
        self.assertEqual(self.post.await_count, 1)
        self.now += 61
        self.assertEqual((await submit("192.0.2.2")).status_code, 200)

    async def test_size_matrix(self):
        for length in (1500, 6000, 9900, 9999, 10000):
            for fill in ("café background. ", "😀#"):
                source = SIMPLE if length == 1500 else CONFLICT if length == 6000 else SAMPLE
                before, after = source.split(" ", 1)
                text = before + " " + (fill * length)[:length-len(source)] + after
                req = AnalysisRequest(text=text)
                self.assertEqual(len(text), length)
                for name in ("groq", "gemini"):
                    call = p.prepare(name, req)
                    self.assertIn(text, json.dumps(call.payload, ensure_ascii=False))
                    if name == "groq":
                        with self.assertRaises(p.TooLarge):
                            await analysis.run(req)
        self.post.assert_not_awaited()

    async def test_reopen_and_client_daily_reset(self):
        self.post.return_value = success()
        with patch.dict(os.environ, BR_CLIENT_DAY="1"):
            await analysis.run(self.request)
            db = limits.Ledger(self.db.path, clock=lambda: self.now)
            self.now += 600
            with db.admit("other"):
                with self.assertRaises(p.RateLimited):
                    with self.db.admit("third"):
                        self.fail("Worker ignored existing lease")
            with self.assertRaises(p.RateLimited) as caught:
                with db.admit("local"):
                    self.fail("Lost daily limit on restart")
            self.assertEqual(caught.exception.seconds, 85800)
            self.now += 85800
            await analysis.run(self.request)

    async def test_counter_failure_stops_dispatch(self):
        with patch.object(self.db, "path", self.db.path.parent / "missing" / "file"):
            with self.assertRaises(p.AnalysisUnavailable):
                await analysis.run(self.request)
        self.post.assert_not_awaited()

    async def test_provider_cooldown_backoff(self):
        with patch.object(limits, "gemini_enabled", return_value=False):
            self.post.return_value = httpx.Response(503)
            for delay in (15, 30, 60, 60):
                with self.assertRaises(p.Temporary):
                    await analysis.run(self.request)
                with self.db.transaction() as (db, now):
                    until = db.execute("SELECT until FROM holds WHERE name='groq'").fetchone()[0]
                    self.assertEqual(until - now, delay)
                self.now += 301

    async def test_general_fallback_and_safety(self):
        data = website()
        data.findings = [data.findings[3]]
        data.questions = []
        self.post.side_effect = [httpx.Response(503), success(True, content=hybrid_json(data))]
        result = await analysis.run(AnalysisRequest(text=SAMPLE, mode="general"))
        self.assertIsNone(result.readiness)
        self.now += 61
        self.post.side_effect = [httpx.Response(503), httpx.Response(
            200, json={"promptFeedback": {"blockReason": "SAFETY"}})]
        with self.assertRaises(p.AnalysisUnavailable):
            await analysis.run(self.request)
        self.assertEqual(self.post.await_count, 4)

