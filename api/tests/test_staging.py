"""Offline checks for the private Railway entry point. No real credentials or ledger."""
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
