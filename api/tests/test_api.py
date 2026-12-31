import json
import os
import socket
import threading
import tempfile
from pathlib import Path
from app import limits
import time
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

import httpx
import uvicorn

from app.main import app
from app.schemas import AnalysisRequest, ModelAnalysis
from tests.test_analysis import SAMPLE, website


def sample_result():
    return {
        "detected_type": "general",
        "effective_type": "general",
        "findings": [{
            "id": "deliverable",
            "label": "Deliverable",
            "status": "confirmed",
            "value": "Logo",
            "reason": "The client requests a logo.",
            "evidence": [{"quote": "logo", "start": 4, "end": 8}],
        }],
        "questions": [],
        "readiness": None,
        "draft": {"brief": "Design a logo.", "checklist": [
            {"id": "logo", "text": "Design a logo", "checked": False}
        ]},
    }


class ApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.enterContext(patch.dict(os.environ, BR_PRIMARY_PROVIDER="groq", BR_GEMINI_VERIFIED="0"))
        self.enterContext(patch.object(limits, "ledger", limits.Ledger(self.directory / "tests.db")))

    @classmethod
    def setUpClass(cls):
        # Use an ephemeral loopback port and the same server as local development.
        sock = socket.socket()
        cls.addClassCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 5
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Test server failed to start")
            time.sleep(0.01)

    def request(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def analyze(self, payload):
        return self.request("POST", "/api/analyze", json.dumps(payload))

    @patch("app.analysis.run")
    def test_health_is_independent(self, run):
        self.assertEqual(self.request("GET", "/api/health"), (200, {"status": "ok"}))
        run.assert_not_called()

    @patch("app.analysis.run")
    def test_valid_request_preserves_text(self, run):
        run.return_value = sample_result()
        text = "  A logo.\r\n"
        self.assertEqual(self.analyze({"text": text}), (200, sample_result()))
        run.assert_awaited_once_with(AnalysisRequest(text=text, mode="auto"), "127.0.0.1")

    @patch("app.analysis.run")
    def test_character_limit(self, run):
        run.return_value = sample_result()
        text = "  A logo." + "x" * 9991
        self.assertEqual(len(text), 10_000)
        self.assertEqual(self.analyze({"text": text})[0], 200)
        run.assert_awaited_once_with(AnalysisRequest(text=text), "127.0.0.1")

    @patch("app.analysis.run")
    def test_manual_type_overrides_detection(self, run):
        run.return_value = {**sample_result(), "detected_type": "website"}
        text = "  A logo for a website."
        self.assertEqual(self.analyze({"text": text, "mode": "general"})[0], 200)
        run.assert_awaited_with(AnalysisRequest(text=text, mode="general"), "127.0.0.1")
        self.assertEqual(self.analyze({"text": text, "mode": "website"})[0], 502)
        self.assertEqual(self.analyze({"text": text, "mode": "auto"})[0], 502)

    def test_openapi_contract(self):
        status, spec = self.request("GET", "/openapi.json")
        self.assertEqual(status, 200)
        responses = spec["paths"]["/api/analyze"]["post"]["responses"]
        self.assertEqual(set(responses), {"200", "422", "429", "502", "503", "504"})
        self.assertIn("get", spec["paths"]["/api/health"])

    @patch("app.analysis.run")
    def test_invalid_requests_stop_before_analysis(self, run):
        cases = [
            {}, {"text": ""}, {"text": " \t\n"}, {"text": "x" * 10_001},
            {"text": 123}, {"text": None}, {"text": "abc", "mode": "unknown"},
            {"text": "abc", "extra": "private-data"}, [],
        ]
        for index, payload in enumerate(cases):
            with self.subTest(case=index):
                status, body = self.analyze(payload)
                self.assertEqual(status, 422)
                self.assertEqual(body["code"], "invalid_request")
                self.assertNotIn("private-data", str(body))
        self.assertEqual(self.request("POST", "/api/analyze", "{")[0], 422)
        run.assert_not_called()

    @patch("app.analysis.run")
    def test_rejects_invalid_provider_data(self, run):
        def malformed(_request, _address):
            return ModelAnalysis.model_validate_json('{"detected_type":"private-data"}')

        run.side_effect = malformed
        status, body = self.analyze({"text": "A logo"})
        self.assertEqual(status, 502)
        self.assertEqual(body["code"], "invalid_analysis")
        self.assertNotIn("private-data", str(body))
        self.assertNotIn("findings", body)

    @patch("app.analysis.run")
    def test_rejects_invalid_response(self, run):
        result = sample_result()
        result["findings"][0]["evidence"][0]["end"] = 2
        run.return_value = result
        self.assertEqual(self.analyze({"text": "A logo"})[0], 502)
        result = sample_result()
        result["readiness"] = {"confirmed": 2, "total": 6, "percent": 33.3}
        run.return_value = result
        self.assertEqual(self.analyze({"text": "A logo"})[0], 502)

    @patch.dict(os.environ, GROQ_API_KEY="")
    def test_unconfigured_service(self):
        status, body = self.analyze({"text": "A logo"})
        self.assertEqual(status, 503)
        self.assertEqual(body["code"], "analysis_unavailable")
        self.assertNotIn("findings", body)

    @patch.dict(os.environ, GROQ_API_KEY="private-test-key")
    @patch("httpx.AsyncClient.post")
    def test_full_pipeline_with_correction(self, post):
        # Isolate correction logic from the production 61-second pacing rule.
        original = limits.wait
        self.enterContext(patch.object(limits, "wait", lambda *a: 0 if a[4] == 61 else original(*a)))
        def response(data):
            return httpx.Response(200, json={"usage": {"total_tokens": 600},
                                             "choices": [{"finish_reason": "stop", "message": {"content": data}}]})

        data = json.dumps({
            "detected_type": "website",
            "findings": [f.model_dump() for f in website().findings],
            "counterevidence": [],
        })
        bad = response(data.replace("five-page", "invented"))
        post.side_effect = [bad, response(data)]
        status, result = self.analyze({"text": SAMPLE})
        self.assertEqual(status, 200)
        self.assertEqual(result["readiness"]["percent"], 33.3)
        self.assertEqual(post.await_count, 2)
        payload = post.await_args.kwargs["json"]
        self.assertEqual(payload["max_completion_tokens"], 768)
        self.assertTrue(payload["response_format"]["json_schema"]["strict"])
        self.assertEqual(payload["messages"][1]["content"], SAMPLE)
        self.assertNotIn("private-test-key", str(payload))
        self.assertIn("Correct this", payload["messages"][0]["content"])
        post.reset_mock()
        limits.ledger = limits.Ledger(self.directory / "second.db")
        post.side_effect = [bad, bad]
        status, error = self.analyze({"text": SAMPLE})
        self.assertEqual(status, 502)
        self.assertNotIn("readiness", error)
        self.assertEqual(post.await_count, 2)

    @patch.dict(os.environ, GROQ_API_KEY="private-test-key")
    @patch("httpx.AsyncClient.post")
    def test_provider_failures(self, post):
        for failure, expected in [(401, 503), (503, 503), (429, 429), (504, 504)]:
            limits.ledger = limits.Ledger(self.directory / str(failure), clock=lambda: 1000)
            post.return_value = httpx.Response(
                failure, text="private-test-key", headers={"Retry-After": "12"}
            )
            status, result = self.analyze({"text": SAMPLE})
            self.assertEqual(status, expected)
            self.assertNotIn("private-test-key", str(result))
            if failure == 429:
                self.assertEqual(result["retry_after_seconds"], 61)
        limits.ledger = limits.Ledger(self.directory / "timeout")
        post.side_effect = httpx.ReadTimeout("private-test-key")
        self.assertEqual(self.analyze({"text": SAMPLE})[0], 504)
        self.assertEqual(post.await_count, 5)
