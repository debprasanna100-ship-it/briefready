"""Exercise the public ASGI endpoint. No live credentials, ledger or network."""
import io
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import limits, provider
from app.main import app
from app.schemas import AnalysisResponse
from tests import evaluate_hybrid
from tests.fixtures import FIXTURES, ROUND_A, verify_fixture
from tests.test_hybrid import _model_candidates_for_fixture
from tests.test_xkiro import reply


class PrimaryRoute(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 100000
        self.db = limits.Ledger(Path(root) / "public.db", clock=lambda: self.now)
        self.enterContext(patch.object(limits, "ledger", self.db))
        self.enterContext(patch.dict(os.environ, {
            "BR_PRIMARY_PROVIDER": "xkiro", "BR_XKIRO_ENABLED": "1",
            "XKIRO_MODEL": "qwen/qwen3.8-max:free", "XKIRO_API_KEY": "offline-x-only",
            "GROQ_API_KEY": "", "GEMINI_API_KEY": "offline-disabled", "BR_GEMINI_VERIFIED": "0",
            "BR_LOCAL_DEV": "0", "BR_LOCAL_XKIRO_DAY": "16", "BR_LOCAL_CLIENT_DAY": "18",
        }, clear=True))
        self.post = self.enterContext(patch("httpx.AsyncClient.post"))
        self.valid = _model_candidates_for_fixture("sample").model_dump_json()
        self.post.return_value = reply(self.valid)
        self.log = io.StringIO()
        handler = logging.StreamHandler(self.log)
        logger = logging.getLogger("briefready")
        self.enterContext(patch.object(logger, "level", logging.INFO))
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

    async def submit(self, case="sample", peer="192.0.2.11", headers=None, **extra):
        spec = FIXTURES[case]
        transport = httpx.ASGITransport(app=app, client=(peer, 1001))
        async with httpx.AsyncClient(transport=transport, base_url="https://briefready.test") as client:
            return await client.request("POST", "/api/analyze", headers=headers,
                                        json={"text": spec.text, "mode": spec.mode, **extra})

    async def test_four_canonical_requests_through_public_primary(self):
        for case in ROUND_A:
            self.now += 301
            self.post.return_value = reply(_model_candidates_for_fixture(case).model_dump_json())
            response = await self.submit(case, headers={"X-Provider": "groq"})
            self.assertEqual(response.status_code, 200)
            verify_fixture(case, AnalysisResponse.model_validate(response.json()))
            args, kwargs = self.post.await_args
            self.assertEqual(args[0], "https://api.xkiro.com/v1/chat/completions")
            self.assertEqual(kwargs["headers"], {"Authorization": "Bearer offline-x-only"})
            payload = kwargs["json"]
            self.assertEqual(payload["model"], "qwen/qwen3.8-max:free")
            self.assertEqual(payload["max_tokens"], 768)
            self.assertNotIn("models", payload)
            self.assertNotIn("offline-x-only", str(payload) + response.text)
        self.assertEqual(self.post.await_count, 4)
        self.assertIn("provider=xkiro model=qwen/qwen3.8-max:free", self.log.getvalue())
        with self.db.transaction() as (db, _):
            self.assertEqual(tuple(db.execute("SELECT count(*),sum(tokens) FROM calls WHERE name='xkiro'").fetchone()),
                             (4, 2600))

    async def test_explicit_manual_rollback_no_xkiro_credentials(self):
        with patch.dict(os.environ, BR_PRIMARY_PROVIDER="groq", GROQ_API_KEY="offline-g-only",
                        XKIRO_API_KEY="", BR_XKIRO_ENABLED="0"):
            self.post.return_value = reply(self.valid, provider.MODEL)
            response = await self.submit()
            self.assertEqual(response.status_code, 200)
            args, kwargs = self.post.await_args
            self.assertEqual(args[0], provider.URL)
            self.assertEqual(kwargs["headers"], {"Authorization": "Bearer offline-g-only"})
            self.assertEqual(kwargs["json"]["model"], "qwen/qwen3.8-27b")
            self.assertNotIn("offline-g-only", self.log.getvalue() + response.text)
            self.now += 61
            self.post.return_value = httpx.Response(503)
            self.assertEqual((await self.submit()).status_code, 503)
            self.assertEqual(self.post.await_count, 2)

    async def test_invalid_configuration_stops_before_reservation(self):
        for settings in (
            {"BR_PRIMARY_PROVIDER": None}, {"BR_PRIMARY_PROVIDER": "gemini"},
            {"BR_PRIMARY_PROVIDER": "automatic"}, {"BR_PRIMARY_PROVIDER": "groq"},
            {"BR_XKIRO_ENABLED": "0"}, {"XKIRO_MODEL": None}, {"XKIRO_MODEL": "qwen/qwen3.8-max"},
            {"XKIRO_API_KEY": ""}, {"XKIRO_API_KEY": "bad\nkey"}, {"BR_GEMINI_VERIFIED": "1"},
            {"BR_PRIMARY_PROVIDER": "groq", "GROQ_MODEL": "other", "GROQ_API_KEY": "mock"},
        ):
            with self.subTest(keys=list(settings)), patch.dict(os.environ):
                for key, value in settings.items():
                    if value is None:
                        os.environ.pop(key)
                    else:
                        os.environ[key] = value
                response = await self.submit()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "analysis_unavailable")
        self.assertFalse(self.db.path.exists())
        self.post.assert_not_awaited()

    async def test_client_cannot_select_provider_or_model(self):
        for extra in ({"provider": "groq"}, {"model": "qwen/qwen3.8-max"}):
            self.assertEqual((await self.submit(**extra)).status_code, 422)
        self.post.assert_not_awaited()

    async def test_evaluation_runner_stays_local_and_uses_configured_primary(self):
        self.assertFalse(await evaluate_hybrid.run_case("sample", "127.0.0.1", "xkiro"))
        with patch.object(evaluate_hybrid, "run_case", return_value=False) as run_case:
            self.assertEqual(await evaluate_hybrid.run_round("A"), 1)
            run_case.assert_awaited_once_with("sample", "127.0.0.1", "xkiro")
        self.post.assert_not_awaited()

    async def test_failures_and_model_mismatch_never_switch_or_leak(self):
        os.environ["GROQ_API_KEY"] = "offline-g-only"
        for upstream, status in [
            (httpx.Response(503, text="private upstream body offline-x-only"), 503),
            (httpx.ReadTimeout("private upstream body"), 504),
            (reply(self.valid, "qwen/qwen3.8-max"), 503),
            (reply("{"), 502), (reply(self.valid, finish="length"), 502),
        ]:
            self.now += limits.DAY + 1
            self.post.reset_mock()
            self.post.side_effect = [upstream]
            response = await self.submit()
            self.assertEqual(response.status_code, status)
            self.assertNotIn("readiness", response.json())
            self.assertEqual(self.post.await_count, 1)
            self.assertEqual(self.post.await_args.args[0], provider.XKIRO_URL)
            output = response.text + self.log.getvalue() + str(app.openapi())
            for secret in ("offline-x-only", "offline-g-only", "offline-disabled",
                           FIXTURES["sample"].text, "private upstream body"):
                self.assertNotIn(secret, output)

    async def test_cooldown_blocks_other_clients_and_never_falls_back(self):
        os.environ["GROQ_API_KEY"] = "offline-g-only"
        self.post.return_value = httpx.Response(429, headers={"Retry-After": "180"})
        first = await self.submit()
        self.assertEqual(first.status_code, 429)
        self.assertEqual(first.headers["retry-after"], "180")
        self.now += 62
        second = await self.submit(peer="192.0.2.12")
        self.assertEqual(second.status_code, 429)
        self.assertEqual(second.headers["retry-after"], "118")
        self.assertEqual(self.post.await_count, 1)

    async def test_proxy_and_direct_loopback_cannot_use_local_overrides(self):
        os.environ["BR_LOCAL_DEV"] = "1"
        for peer in ("127.0.0.1", "::1"):
            for i in range(6):
                self.now += 301
                response = await self.submit(peer=peer, headers={"X-Forwarded-For": f"192.0.2.{i}"})
                self.assertEqual(response.status_code, 200)
            self.now += 301
            # Even a proxy that strips forwarding headers must hit the public ceiling.
            self.assertEqual((await self.submit(peer=peer)).status_code, 429)
        for peer in ("192.0.2.17", "127.0.0.1"):
            # First client's allowance is exhausted. A fresh client is provider-blocked too.
            self.assertEqual((await self.submit(peer=peer)).status_code, 429)
        self.assertEqual(self.post.await_count, 12)

    async def test_loopback_provider_cap_independent_of_client_cap(self):
        os.environ["BR_LOCAL_DEV"] = "1"
        for i in range(12):
            self.now += 301
            self.assertEqual((await self.submit(peer=f"192.0.2.{i+1}")).status_code, 200)
        self.now += 301
        self.assertEqual((await self.submit(peer="127.0.0.1")).status_code, 429)
        self.assertEqual(self.post.await_count, 12)
