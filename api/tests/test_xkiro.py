"""Experimental provider checks. All HTTP transport is mocked and ledgers are temporary."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import httpx

from app import analysis, limits, provider, rules
from app.schemas import AnalysisRequest
from tests import evaluate_hybrid as runner
from tests.fixtures import FIXTURES, HOLDOUT
from tests.test_hybrid import _candidate, _cand_finding, _model_candidates_for_fixture


def reply(content, model=provider.XKIRO_MODEL, finish="stop"):
    return httpx.Response(200, json={
        "model": model, "usage": {"total_tokens": 650, "completion_tokens": 150},
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
    })


class ExperimentalProvider(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 100000
        self.ledger = limits.Ledger(Path(root) / "quota.db", clock=lambda: self.now)
        self.enterContext(patch.object(limits, "ledger", self.ledger))
        self.enterContext(patch.dict(os.environ, {
            "BR_PRIMARY_PROVIDER": "groq", "BR_LOCAL_DEV": "1", "BR_XKIRO_ENABLED": "1", "BR_GEMINI_VERIFIED": "0",
            "XKIRO_API_KEY": "test-x-secret", "GROQ_API_KEY": "test-g-secret",
            "XKIRO_MODEL": "qwen/qwen3.8-max:free", "BR_CLIENT_DAY": "6",
        }))
        os.environ.pop("BR_LOCAL_XKIRO_DAY", None)
        self.post = self.enterContext(patch("httpx.AsyncClient.post"))
        self.request = AnalysisRequest(text=FIXTURES["sample"].text)
        self.valid = _model_candidates_for_fixture("sample").model_dump_json()

    async def evaluate(self, expected, name="sample", backend="xkiro"):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(await runner.run_case(name, "127.0.0.1", backend), expected)
        line = output.getvalue()
        for secret in ("test-x-secret", "test-g-secret", self.request.text, "private-output"):
            self.assertNotIn(secret, line)
        return line

    async def test_manual_groq_selection_and_local_experiment_fail_closed(self):
        self.post.return_value = reply(self.valid, provider.MODEL)
        result = await analysis.run(self.request)
        self.assertEqual(result.readiness.confirmed, 2)
        self.assertEqual(self.post.await_args.args[0], provider.URL)
        for override in ({"BR_LOCAL_DEV": "0"}, {"BR_XKIRO_ENABLED": "0"},
                         {"XKIRO_API_KEY": ""}, {"XKIRO_MODEL": "qwen/qwen3.8-max"}):
            with patch.dict(os.environ, override):
                self.assertIn("configuration", await self.evaluate(False))
        with self.assertRaises(provider.AnalysisUnavailable):
            provider.prepare("unknown", self.request)
        call = provider.prepare("xkiro", self.request)
        call.payload["model"] = "qwen/qwen3.8-max"
        with self.assertRaises(provider.AnalysisUnavailable):
            await provider.fetch(call)
        self.assertEqual(self.post.await_count, 1)

    async def test_free_json_request_and_secret_boundaries(self):
        self.post.return_value = reply(self.valid)
        line = await self.evaluate(True)
        self.assertIn("score=2/6", line)
        self.assertIn("ms=", line)
        args, kwargs = self.post.await_args
        self.assertEqual(args[0], "https://api.xkiro.com/v1/chat/completions")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer test-x-secret"})
        body = kwargs["json"]
        self.assertEqual(body["model"], "qwen/qwen3.8-max:free")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["max_tokens"], 768)
        self.assertNotIn("reasoning_effort", body)
        self.assertIn("counterevidence", body["messages"][0]["content"])
        self.assertNotIn("test-x-secret", str(body))
        self.assertNotIn(self.request.text, repr(provider.prepare("xkiro", self.request)))

    async def test_invalid_responses_never_retry_or_switch(self):
        for response, category in [
            (reply("private-output"), "invalid_json"),
            (reply('{"extra":"private-output"}'), "ValidationError"),
            (reply(self.valid.replace("modern", "private-output")), "unsupported_quote"),
            (reply(self.valid, finish="length"), "incomplete_output"),
            (reply(self.valid, model="qwen/qwen3.8-max"), "model_mismatch"),
        ]:
            self.now += 301
            self.post.return_value = response
            self.assertIn(category, await self.evaluate(False))
        self.assertEqual(self.post.await_count, 5)

    async def test_timeout_rate_limit_and_shared_global_cap(self):
        self.post.side_effect = httpx.ReadTimeout("private-output")
        self.assertIn("network_timeout", await self.evaluate(False))
        self.now += 62
        self.post.side_effect = None
        self.post.return_value = httpx.Response(429, headers={"Retry-After": "210",
            "X-Should-Retry": "false"}, text="private-output")
        self.assertIn("retry_after=210", await self.evaluate(False))
        self.now += 70
        self.assertIn("retry_after=140", await self.evaluate(False))
        with patch.dict(os.environ, BR_TOTAL_DAY="2"):
            self.assertIn("stage=admission", await self.evaluate(False, backend="groq"))
        self.assertEqual(self.post.await_count, 2)

    async def test_daily_free_exhaustion_honors_utc_reset(self):
        self.post.return_value = httpx.Response(429, json={
            "error": {"code": "free_token_quota_exceeded", "message": "private-output"}})
        with patch.object(provider.time, "time", return_value=86400 + 100):
            self.assertIn("retry_after=86300", await self.evaluate(False))
        self.now += 600
        self.assertIn("stage=admission", await self.evaluate(False))
        self.assertEqual(self.post.await_count, 1)

    async def test_rolling_client_limits_share_history(self):
        self.enterContext(patch.dict(os.environ, BR_LOCAL_CLIENT_DAY="18"))
        call = provider.prepare("xkiro", self.request)
        groq = provider.prepare("groq", self.request)
        for address, count in (("127.0.0.1", 18), ("192.0.2.4", 6)):
            self.now += 86401
            for index in range(count):
                if index == 6:
                    with patch.dict(os.environ, BR_LOCAL_DEV="0"), self.assertRaises(provider.RateLimited):
                        with self.ledger.admit(address):
                            self.fail("Public mode must retain prior usage")
                with self.ledger.admit(address) as ticket:
                    if index == 12:
                        with self.assertRaises(provider.RateLimited):
                            self.ledger.reserve(ticket, call)
                    self.ledger.reserve(ticket, call if index < 12 else groq)
                self.now += 301
            with self.assertRaises(provider.RateLimited):
                with self.ledger.admit(address):
                    self.fail("Daily limit was skipped")
            self.now += 86400 - count * 301
            with self.ledger.admit(address):
                pass
        self.post.assert_not_awaited()

    async def test_public_daily_cap_in_development_and_public_modes(self):
        for dev, address in (("1", "192.0.2.5"), ("0", "127.0.0.1"), ("0", "::1")):
            with self.subTest(dev=dev, address=address), patch.dict(
                os.environ, BR_LOCAL_DEV=dev, BR_CLIENT_DAY="99", BR_LOCAL_CLIENT_DAY="99"
            ):
                self.check_client_cap(address, 6)

    async def test_loopback_hard_cap_and_lower_configured_limit(self):
        for address, setting, expected in (("127.0.0.1", "99", 18), ("::1", "18", 18),
                                            ("127.0.0.1", "10", 10)):
            with self.subTest(address=address, setting=setting), patch.dict(
                os.environ, BR_LOCAL_CLIENT_DAY=setting
            ):
                self.check_client_cap(address, expected)

    def check_client_cap(self, address, expected):
        self.now += limits.DAY + 1
        call = provider.prepare("groq", self.request)
        for index in range(expected):
            with self.ledger.admit(address) as ticket:
                self.ledger.reserve(ticket, call)
                if index == expected - 1:
                    self.assertEqual(self.ledger.retry_delay(ticket, call), limits.DAY - index * 301)
            self.now += 301
        with self.assertRaises(provider.RateLimited) as blocked:
            with self.ledger.admit(address):
                self.fail("Expected the rolling client limit to block admission")
        self.assertEqual(blocked.exception.seconds, limits.DAY - expected * 301)
        self.post.assert_not_awaited()

    async def test_same_comparison_cases_pass_both_mock_transports(self):
        for name in runner.COMPARISON:
            if name in HOLDOUT:
                obs = rules.extract_website(HOLDOUT[name].text)
                style = (("unclear", None, ["sleek"]) if name == "archive" else
                         ("confirmed", "#223344 headings", ["Use #223344 for headings"]))
                candidate = _candidate("website", [
                    _cand_finding(k, *style) if k == "design" else _cand_finding(k, "missing", None, [])
                    for k in runner.hybrid.requested_ids(obs)])
            else:
                candidate = _model_candidates_for_fixture(name)
            for backend, model in (("groq", provider.MODEL), ("xkiro", provider.XKIRO_MODEL)):
                self.now += 301
                self.post.return_value = reply(candidate.model_dump_json(), model)
                with self.subTest(name=name, backend=backend):
                    await self.evaluate(True, name, backend)
        self.assertEqual(self.post.await_count, 12)

    async def test_xkiro_local_day_override_is_opt_in_and_loopback_only(self):
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_XKIRO_DAY="99", BR_LOCAL_XKIRO_DAY="16"):
            self.assertEqual(limits.caps("xkiro"), (12, 4000, 40000))
            self.assertEqual(limits.caps("groq", local=True), (40, 4000, 80000))
            self.assertEqual(limits.caps("groq"), (40, 4000, 80000))
        with patch.dict(os.environ, BR_LOCAL_DEV="0", BR_XKIRO_DAY="99", BR_LOCAL_XKIRO_DAY="99"):
            self.assertEqual(limits.caps("xkiro", local=True), (12, 4000, 40000))
            self.assertFalse(provider.xkiro_enabled())
            self.check_client_cap("127.0.0.1", 6)
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_XKIRO_ENABLED="0"):
            self.assertFalse(provider.xkiro_enabled())
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_LOCAL_CLIENT_DAY="18"):
            os.environ.pop("BR_LOCAL_XKIRO_DAY", None)
            self.assertEqual(limits.caps("xkiro", local=True), (12, 4000, 40000))
            self.now += limits.DAY + 1
            call = provider.prepare("xkiro", self.request)
            for _ in range(12):
                with self.ledger.admit("127.0.0.1") as ticket:
                    row = self.ledger.reserve(ticket, call)
                    call.used = 650
                    self.ledger.finish(row, call, None)
                self.now += 301
            with self.ledger.admit("127.0.0.1") as ticket, self.assertRaises(provider.RateLimited):
                self.ledger.reserve(ticket, call)
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_LOCAL_CLIENT_DAY="18", BR_LOCAL_XKIRO_DAY="16"):
            call = provider.prepare("xkiro", self.request)
            with self.ledger.admit("192.0.2.5") as ticket, self.assertRaises(provider.RateLimited):
                self.ledger.reserve(ticket, call)
            with self.ledger.admit("127.0.0.1") as ticket:
                row = self.ledger.reserve(ticket, call)
                call.used = 650
                self.ledger.finish(row, call, None)
            self.check_client_cap("192.0.2.5", 6)
        self.post.assert_not_awaited()

    async def test_xkiro_local_day_hard_cap_lower_setting_and_tighter_public_cap(self):
        cases = (
            ("127.0.0.1", "12", "16", 16),
            ("::1", "99", "99", 16),
            ("127.0.0.1", "12", "14", 14),
            ("127.0.0.1", "10", "16", 10),
        )
        for address, public_day, local_day, expected in cases:
            with self.subTest(address=address, public_day=public_day, local_day=local_day), patch.dict(
                os.environ, BR_LOCAL_DEV="1", BR_XKIRO_DAY=public_day,
                BR_LOCAL_XKIRO_DAY=local_day, BR_LOCAL_CLIENT_DAY="18",
            ):
                self.assertEqual(limits.caps("xkiro", local=True), (expected, 4000, 40000))
                self.now += limits.DAY + 1
                call = provider.prepare("xkiro", self.request)
                for index in range(expected):
                    with self.ledger.admit(address) as ticket:
                        row = self.ledger.reserve(ticket, call)
                        call.used = 650
                        self.ledger.finish(row, call, None)
                        if index == expected - 1:
                            self.assertEqual(self.ledger.retry_delay(ticket, call), limits.DAY - index * 301)
                    self.now += 301
                with self.ledger.admit(address) as ticket, self.assertRaises(provider.RateLimited) as blocked:
                    self.ledger.reserve(ticket, call)
                self.assertEqual(blocked.exception.seconds, limits.DAY - expected * 301)
        for bad in ("", "-1", "abc"):
            with self.subTest(invalid=bad), patch.dict(
                os.environ, BR_LOCAL_DEV="1", BR_LOCAL_XKIRO_DAY=bad
            ):
                with self.assertRaises(provider.AnalysisUnavailable):
                    limits.caps("xkiro", local=True)
                with self.ledger.admit("127.0.0.1") as ticket, self.assertRaises(provider.AnalysisUnavailable):
                    self.ledger.reserve(ticket, provider.prepare("xkiro", self.request))
        self.post.assert_not_awaited()

    async def test_xkiro_local_override_preserves_existing_ledger_accounting(self):
        xkiro_call = provider.prepare("xkiro", self.request)
        groq_call = provider.prepare("groq", self.request)
        for _ in range(3):
            with self.ledger.admit("127.0.0.1") as ticket:
                row = self.ledger.reserve(ticket, groq_call)
                groq_call.used = 650
                self.ledger.finish(row, groq_call, None)
            self.now += 301
        for _ in range(9):
            with self.ledger.admit("127.0.0.1") as ticket:
                row = self.ledger.reserve(ticket, xkiro_call)
                xkiro_call.used = 650
                self.ledger.finish(row, xkiro_call, None)
            self.now += 301
        reopened = limits.Ledger(self.ledger.path, clock=lambda: self.now)
        with patch.dict(os.environ, BR_LOCAL_DEV="1", BR_LOCAL_CLIENT_DAY="18", BR_LOCAL_XKIRO_DAY="16"):
            for _ in range(6):
                with reopened.admit("127.0.0.1") as ticket:
                    row = reopened.reserve(ticket, xkiro_call)
                    xkiro_call.used = 650
                    reopened.finish(row, xkiro_call, None)
                self.now += 301
            with self.assertRaises(provider.RateLimited):
                with reopened.admit("127.0.0.1"):
                    self.fail("Expected loopback client cap of 18 to block 19th admission")
            reopened_again = limits.Ledger(self.ledger.path, clock=lambda: self.now)
            with reopened_again.admit("::1") as ticket:
                row = reopened_again.reserve(ticket, xkiro_call)
                xkiro_call.used = 650
                reopened_again.finish(row, xkiro_call, None)
            self.now += 301
            with reopened_again.admit("::1") as ticket, self.assertRaises(provider.RateLimited):
                reopened_again.reserve(ticket, xkiro_call)
        os.environ.pop("BR_LOCAL_XKIRO_DAY", None)
        reverted = limits.Ledger(self.ledger.path, clock=lambda: self.now)
        with reverted.admit("::1") as ticket, self.assertRaises(provider.RateLimited):
            reverted.reserve(ticket, xkiro_call)
        self.post.assert_not_awaited()

    async def test_exact_observed_case1_sample_payload_passes_run_case(self):
        payload = runner.hybrid.HybridCandidate.model_validate({
            "detected_type": "website",
            "findings": [
                _cand_finding("page_names", "missing", None, []),
                _cand_finding("design", "confirmed", "modern", ["Make a modern five-page website"]),
                _cand_finding("first_draft", "unclear", None, [
                    "Make a modern five-page website by January 20.", "by January 20",
                ]),
                _cand_finding("approval", "missing", None, []),
            ],
            "counterevidence": [],
        }).model_dump_json()
        self.post.return_value = reply(payload)
        line = await self.evaluate(True, "sample", "xkiro")
        self.assertIn("status=PASS", line)
        self.assertIn("score=2/6", line)
        self.assertEqual(self.post.await_count, 1)

    async def test_simple_cafe_typography_normalized_quotes_pass_run_case(self):
        payload = runner.hybrid.HybridCandidate.model_validate({
            "detected_type": "website",
            "findings": [
                _cand_finding("design", "unclear", None, ["modern"]),
                _cand_finding("first_draft", "unclear", None, ["by January 20"]),
                _cand_finding("approval", "missing", None, []),
            ],
            "counterevidence": [
                {"id": "logo_provider", "quotes": ["I'll provide the logo"], "reason": "Typography echo"},
            ],
        }).model_dump_json()
        self.post.return_value = reply(payload)
        line = await self.evaluate(True, "simple", "xkiro")
        self.assertIn("status=PASS", line)
        self.assertIn("score=3/6", line)
        self.assertEqual(self.post.await_count, 1)
