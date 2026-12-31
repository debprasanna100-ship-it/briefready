"""Offline checks for the Railway entry point. No real credentials or ledger."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from app import limits, provider, staging
from tests.test_api import sample_result


class StagingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "usage.sqlite3"
        self.dist = Path(folder) / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("test bundle")
        self.enterContext(patch.dict(os.environ, {
            "BR_STAGE_MODE": "preview", "BR_LEDGER_PATH": str(self.path),
            "BR_PRIMARY_PROVIDER": "xkiro", "XKIRO_MODEL": provider.XKIRO_MODEL,
            "BR_XKIRO_ENABLED": "1", "XKIRO_API_KEY": "test-only",
            "BR_LOCAL_DEV": "0", "BR_GEMINI_VERIFIED": "0", "BR_TWO_SLOTS_VERIFIED": "0",
        }, clear=True))
        self.enterContext(patch.object(limits, "ledger", limits.configured_ledger()))
        self.run_analysis = self.enterContext(patch("app.analysis.run"))

    def seed(self):
        with limits.Ledger(self.path).transaction() as (db, now):
            db.execute("INSERT INTO settings VALUES (randomblob(32))")
            db.execute("INSERT INTO calls VALUES ('xkiro', ?, 1200, 0)", (now,))
            db.execute("INSERT INTO holds VALUES ('xkiro', 1, ?, ?)", (now+60, now+60))

    def client(self, peer="127.0.0.1", dist=None):
        transport = httpx.ASGITransport(app=staging.staging_app(dist or self.dist), client=(peer, 1000))
        return httpx.AsyncClient(transport=transport, base_url="https://localhost:8443",
                                 headers={"Origin": "https://localhost:8443"})

    def public_client(self, peer="100.64.0.2", dist=None):
        domain = "briefready-test.up.railway.app"
        os.environ.update(BR_STAGE_MODE="public", RAILWAY_PUBLIC_DOMAIN=domain)
        transport = httpx.ASGITransport(app=staging.staging_app(dist or self.dist), client=(peer, 8000))
        return httpx.AsyncClient(transport=transport, base_url="https://" + domain,
                                 headers={"Origin": "https://" + domain, "X-Forwarded-Proto": "https"})

    async def test_public_normalizes_only_the_edge_address(self):
        self.seed()
        self.run_analysis.return_value = sample_result()
        async with self.public_client() as client:
            for address, expected in [("::ffff:8.8.8.8", "8.8.8.8"),
                                      ("2606:4700:4700:0:0:0:0:1111", "2606:4700:4700::1111")]:
                response = await client.post("/api/analyze", json={"text": "New logo"},
                                             headers={"X-Real-IP": address, "Forwarded": "for=127.0.0.1",
                                                      "X-Forwarded-For": "1.1.1.1, 8.8.4.4",
                                                      "CF-Connecting-IP": "9.9.9.9"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.run_analysis.await_args.args[1], expected)
                self.assertNotIn("test-only", response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_public_fails_closed_on_untrusted_or_ambiguous_requests(self):
        self.seed()
        body = {"text": "New logo"}
        ip = ("X-Real-IP", "1.1.1.1")
        async with self.public_client() as client:
            cases = [[], [("X-Forwarded-For", "8.8.8.8")], [ip, ip],
                     [ip, ("Host", "localhost")], [ip, ("Origin", "https://foreign.example")],
                     [ip, ("X-Forwarded-Proto", "http")], [ip, ("Origin", "null")]]
            cases += [[("X-Real-IP", bad)] for bad in
                      ("8.8.8.8, 1.1.1.1", "127.0.0.1", "::ffff:127.0.0.1", "fe80::1%eth0",
                       "10.0.0.1", "bad", "8.8.8.8:123", "::1", "224.0.0.1")]
            for headers in cases:
                response = await client.post("/api/analyze", json=body, headers=headers)
                self.assertEqual(response.status_code, 403, headers)
            del client.headers["origin"]
            self.assertEqual((await client.post("/api/analyze", json=body, headers=[ip])).status_code, 403)
        async with self.public_client("127.0.0.1") as client:
            self.assertEqual((await client.post("/api/analyze", json=body, headers=[ip])).status_code, 403)
        self.run_analysis.assert_not_called()

    async def test_public_body_budget_and_error_redaction(self):
        self.seed()
        async with self.public_client() as client:
            client.headers["X-Real-IP"] = "8.8.4.4"
            self.assertEqual((await client.post("/api/analyze", content="plain")).status_code, 415)
            client.headers["content-type"] = "application/json"
            for size, status in ((131073, 413), (10001, 422)):
                response = await client.post("/api/analyze", json={"text": "x" * size})
                self.assertEqual(response.status_code, status)
            self.run_analysis.assert_not_called()
            self.run_analysis.side_effect = provider.RateLimited(61)
            raw = json.dumps({"text": "\U0001f600" * 10000})
            response = await client.post("/api/analyze", content=raw)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "61")
            self.assertNotIn("test-only", response.text)
            self.run_analysis.assert_awaited_once()

    async def test_public_distinct_ledger_buckets_and_spoof_resistance(self):
        now = [limits.ledger.clock()]
        self.seed()
        limits.ledger.clock = lambda: now[0]

        async def offline(request, address):
            with limits.ledger.admit(address, public=True) as ticket:
                call = provider.prepare("xkiro", request)
                limits.ledger.reserve(ticket, call, public=True)
            return sample_result()

        self.run_analysis.side_effect = offline
        async with self.public_client() as client:
            for i, status in enumerate([200, 200, 200, 429, 200]):
                now[0] += 62
                visitor = "1.1.1.1" if i == 4 else "8.8.8.8"
                # Simulate Railway replacing all supplied X-Real-IP fields.
                supplied = [("X-Real-IP", f"8.8.4.{i}"), ("X-Forwarded-For", f"9.9.9.{i}")]
                headers = [(k, v) for k, v in supplied if k.lower() != "x-real-ip"]
                headers.append(("X-Real-IP", visitor))
                response = await client.post("/api/analyze", headers=headers,
                                             json={"text": "New logo", "mode": "general"})
                self.assertEqual(response.status_code, status)
            with closing(limits.ledger.connect()) as db:
                self.assertEqual(db.execute("SELECT count(DISTINCT digest) FROM clients").fetchone(), (2,))

    @unittest.skipUnless((staging.DIST / "index.html").exists(), "Run web build first")
    async def test_public_bundle_and_sensitive_paths(self):
        self.seed()
        async with self.public_client(dist=staging.DIST) as client:
            import re
            response = await client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual((await client.get("/api/health")).json(), {"status": "ok"})
            for path in re.findall(r'(?:src|href)="(/[^"]+)"', response.text) + ["/logo.svg"]:
                self.assertEqual((await client.get(path)).status_code, 200)
            for path in ("/docs", "/redoc", "/openapi.json", "/.env", "/.git/config",
                         "/usage.sqlite3", "/data/briefready/usage.sqlite3", "/assets/test.js.map"):
                self.assertEqual((await client.get(path)).status_code, 404)
            self.assertEqual((await client.post("/other")).status_code, 405)
        self.run_analysis.assert_not_called()

    def test_public_requires_domain_and_configured_primary(self):
        self.seed()
        os.environ["BR_STAGE_MODE"] = "public"
        for domain in ("", "localhost", "example.org", "foo.up.railway.app:8080"):
            with patch.dict(os.environ, RAILWAY_PUBLIC_DOMAIN=domain), self.assertRaises(RuntimeError):
                staging.staging_app(self.dist)
        with patch.dict(os.environ, RAILWAY_PUBLIC_DOMAIN="example.up.railway.app",
                        XKIRO_API_KEY=""), self.assertRaises(provider.AnalysisUnavailable):
            staging.staging_app(self.dist)

    async def test_maintenance_only_exposes_health(self):
        os.environ["BR_STAGE_MODE"] = "maintenance"
        async with self.client("192.0.2.1") as client:
            self.assertEqual((await client.get("/api/health")).json(), {"status": "ok"})
            self.assertEqual((await client.get("/")).status_code, 403)
        async with self.client() as client:
            self.assertEqual((await client.get("/")).status_code, 503)
            self.assertEqual((await client.post("/api/analyze")).status_code, 503)
        self.assertFalse(self.path.exists())
        self.run_analysis.assert_not_called()

    async def test_preview_and_restart_preserve_usage(self):
        self.seed()
        for _ in range(2):
            async with self.client() as client:
                self.assertEqual((await client.get("/")).text, "test bundle")
                self.assertEqual((await client.post("/api/analyze")).status_code, 503)
                for url in ("/.env", "/usage.sqlite3", "/api/unknown", "/openapi.json", "/docs"):
                    self.assertEqual((await client.get(url)).status_code, 404)
        self.run_analysis.assert_not_called()
        with closing(limits.ledger.connect()) as db:
            self.assertEqual(db.execute("SELECT tokens FROM calls").fetchall(), [(1200,)])
            self.assertEqual(db.execute("SELECT failures FROM holds").fetchall(), [(1,)])

    async def test_active_ignores_forwarded_headers_and_rejects_remote_peers(self):
        self.seed()
        os.environ["BR_STAGE_MODE"] = "active"
        self.run_analysis.return_value = sample_result()
        headers = {"X-Real-IP": "127.0.0.1", "X-Forwarded-For": "203.0.113.1",
                   "Forwarded": "for=127.0.0.1"}
        data = {"text": "Design a logo.", "mode": "general"}
        async with self.client("192.0.2.3") as client:
            self.assertEqual((await client.post("/api/analyze", headers=headers, json=data)).status_code, 403)
        async with self.client() as client:
            for bad in ({"Host": "example.org"}, {"Origin": "https://example.org"}):
                self.assertEqual((await client.post("/api/analyze", json=data, headers=bad)).status_code, 403)
            response = await client.post("/api/analyze", headers=headers, json=data)
            self.assertEqual(response.json(), sample_result())
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.run_analysis.assert_awaited_once()
        self.assertEqual(self.run_analysis.await_args.args[1], "127.0.0.1")

    @unittest.skipUnless((staging.DIST / "index.html").exists(), "Run web build first")
    async def test_real_bundle(self):
        import re
        self.seed()
        async with self.client(dist=staging.DIST) as client:
            html = (await client.get("/")).text
            assets = re.findall(r'(?:src|href)="(/[^"]+)"', html)
            self.assertTrue(any(asset.endswith(".js") for asset in assets))
            for asset in assets + ["/logo.svg", "/favicon.svg"]:
                self.assertEqual((await client.get(asset)).status_code, 200)

    def test_missing_or_empty_storage_never_initializes(self):
        with self.assertRaises(sqlite3.Error):
            staging.staging_app(self.dist)
        with self.assertRaises(provider.AnalysisUnavailable):
            with limits.ledger.transaction():
                self.fail()
        self.assertFalse(self.path.exists())
        self.path.touch()
        with self.assertRaises(sqlite3.Error):
            staging.staging_app(self.dist)
        self.assertEqual(self.path.stat().st_size, 0)

    def test_refuse_unsafe_settings(self):
        self.seed()
        for flag in ("BR_LOCAL_DEV", "BR_GEMINI_VERIFIED", "BR_TWO_SLOTS_VERIFIED"):
            with patch.dict(os.environ, {flag: "1"}), self.assertRaises(RuntimeError):
                staging.staging_app(self.dist)
        with self.assertRaises(RuntimeError):
            staging.main()

class MigrationTests(unittest.TestCase):
    def test_snapshot_preserves_rows_and_refuses_overwrite(self):
        from snapshot_ledger import snapshot
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, target = folder / "source.sqlite3", folder / "copy.sqlite3"
        with limits.Ledger(source).transaction() as (db, now):
            db.execute("INSERT INTO settings VALUES (randomblob(32))")
            db.execute("INSERT INTO calls VALUES ('xkiro', ?, 1200, 0)", (now,))
            db.execute("INSERT INTO holds VALUES ('xkiro', 1, ?, ?)", (now+60, now+60))
            db.execute("INSERT INTO clients VALUES ('test',randomblob(32),?,1)", (now,))
        with self.assertRaises(ValueError):
            snapshot(source, target)
        self.assertFalse(target.exists())
        with limits.Ledger(source).transaction() as (db, _):
            db.execute("UPDATE clients SET active=0")
        self.assertEqual(len(snapshot(source, target)), 64)
        limits.Ledger(target, existing_only=True).check_storage()
        with self.assertRaises(FileExistsError):
            snapshot(source, target)
