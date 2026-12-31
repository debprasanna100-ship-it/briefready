"""Single-host, multi-worker demo ledger. No client text, IPs or provider secrets."""
import hashlib
import hmac
import math
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import provider as p

DAY = 86400
DEFAULT = Path(__file__).resolve().parents[2] / ".briefready.sqlite3"


def limit(key, default):
    value = os.getenv("BR_" + key, str(default))
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise p.AnalysisUnavailable
    return int(value)


def loopback(digest, salt):
    return any(
        hmac.compare_digest(digest, hmac.digest(salt, host, hashlib.sha256))
        for host in (b"127.0.0.1", b"::1")
    )


def caps(name, *, local=False):
    if name == "xkiro":
        # Application ceilings, independent of the account's shared free pool.
        daily = min(12, limit("XKIRO_DAY", 12))
        if os.getenv("BR_LOCAL_DEV") == "1" and local and daily >= 12:
            daily = min(16, limit("LOCAL_XKIRO_DAY", daily))
        return (daily, min(4000, limit("XKIRO_TPM", 4000)),
                min(40000, limit("XKIRO_TPD", 40000)))
    if name == "groq":
        return (min(40, limit("GROQ_DAY", 40)), min(4000, limit("GROQ_TPM", 4000)),
                min(80000, limit("GROQ_TPD", 80000)))
    if name != "gemini":
        raise p.AnalysisUnavailable
    # Verified account quotas only. Missing configuration disables the fallback.
    return (min(10, limit("GEMINI_RPD", 0) // 2) if limit("GEMINI_RPM", 0) >= 2 else 0,
            limit("GEMINI_TPM", 0) // 2, limit("GEMINI_TPD", 0) // 2)


def gemini_enabled():
    # Retain the adapter for offline simulations only. No deployment setting
    # authorizes a fallback to an unverified provider.
    return False


def client_day(digest, salt, *, public_request=False):
    public = min(6, limit("CLIENT_DAY", 6))
    if not public_request and os.getenv("BR_LOCAL_DEV") == "1" and public >= 6 and loopback(digest, salt):
        return min(18, limit("LOCAL_CLIENT_DAY", 18))
    return public


def wait(rows, column, maximum, need, seconds, now):
    active = [r for r in rows if r["ts"] > now - seconds]
    excess = sum(r[column] if column else 1 for r in active) + need - maximum
    if excess <= 0:
        return 0
    for row in active:
        excess -= row[column] if column else 1
        if excess <= 0:
            return math.ceil(row["ts"] + seconds - now)
    raise p.AnalysisUnavailable


class Ledger:
    def __init__(self, path=DEFAULT, clock=time.time, *, existing_only=False):
        self.path = path
        self.clock = clock
        self.existing_only = existing_only

    def connect(self):
        if self.existing_only:
            # Never let a missing volume or deleted database start a new quota window.
            return sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=0.2)
        return sqlite3.connect(self.path, timeout=0.2)

    @staticmethod
    def validate(db):
        salts = db.execute("SELECT length(salt) FROM settings").fetchall()
        if len(salts) != 1 or salts[0][0] != 32:
            raise p.AnalysisUnavailable
        db.execute("SELECT id, digest, ts, active FROM clients LIMIT 0")
        db.execute("SELECT name, ts, tokens, cost FROM calls LIMIT 0")
        db.execute("SELECT name, failures, until, upstream FROM holds LIMIT 0")

    def check_storage(self):
        # Check write locking and schema without expiring or reserving anything.
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self.validate(db)
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise p.AnalysisUnavailable
            db.rollback()

    @contextmanager
    def transaction(self):
        try:
            db = self.connect()
            db.row_factory = sqlite3.Row
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if self.existing_only:
                        self.validate(db)
                    else:
                        db.execute("CREATE TABLE IF NOT EXISTS settings (salt BLOB)")
                        db.execute("CREATE TABLE IF NOT EXISTS clients (id TEXT, digest BLOB, ts REAL, active INTEGER)")
                        db.execute("CREATE TABLE IF NOT EXISTS calls (name TEXT, ts REAL, tokens INTEGER, cost INTEGER)")
                        db.execute("CREATE TABLE IF NOT EXISTS holds (name TEXT PRIMARY KEY, failures INTEGER, until REAL, upstream REAL)")
                    now = self.clock()
                    for table in ("clients", "calls"):
                        db.execute(f"DELETE FROM {table} WHERE ts <= ?", (now - DAY,))
                    db.execute("UPDATE clients SET active=0 WHERE ts <= ? AND active>0", (now - 30,))
                    yield db, now
            finally:
                db.close()
        except sqlite3.Error:
            raise p.AnalysisUnavailable from None

    @contextmanager
    def admit(self, address, *, public=False):
        ticket = secrets.token_hex(12)
        with self.transaction() as (db, now):
            salt = db.execute("SELECT salt FROM settings").fetchone()
            if not salt:
                db.execute("INSERT INTO settings VALUES (?)", (secrets.token_bytes(32),))
                salt = db.execute("SELECT salt FROM settings").fetchone()
            digest = hmac.digest(salt[0], address.encode(), hashlib.sha256)
            rows = db.execute("SELECT * FROM clients WHERE digest=? ORDER BY ts", (digest,)).fetchall()
            delay = max(wait(rows, None, min(3, limit("CLIENT_5M", 3)), 1, 300, now),
                        wait(rows, None, client_day(digest, salt[0], public_request=public), 1, DAY, now))
            if delay:
                raise p.RateLimited(delay)
            slots = 2 if limit("TWO_SLOTS_VERIFIED", 0) == 1 else 1
            if any(r["active"] for r in rows) or db.execute(
                "SELECT COUNT(*) FROM clients WHERE active>0"
            ).fetchone()[0] >= slots:
                raise p.RateLimited()
            db.execute("INSERT INTO clients VALUES (?,?,?,1)", (ticket, digest, now))
        try:
            yield ticket
        finally:
            with self.transaction() as (db, _):
                # An admission rejected before dispatch consumes no client allowance.
                db.execute("DELETE FROM clients WHERE id=? AND active=1", (ticket,))
                db.execute("UPDATE clients SET active=0 WHERE id=?", (ticket,))

    def route(self, primary):
        if primary != "groq" or not gemini_enabled():
            return primary
        with self.transaction() as (db, now):
            hold = db.execute("SELECT * FROM holds WHERE name='groq'").fetchone()
            if hold and hold["upstream"] > now:
                return "gemini"
            return "groq"

    def retry_delay(self, ticket, call, *, public=False):
        """Check a manual retry against the same windows, without reserving another call."""
        with self.transaction() as (db, now):
            digest = db.execute("SELECT digest FROM clients WHERE id=?", (ticket,)).fetchone()[0]
            salt = db.execute("SELECT salt FROM settings").fetchone()[0]
            rows = db.execute("SELECT ts FROM clients WHERE digest=? ORDER BY ts", (digest,)).fetchall()
            return max(
                wait(rows, None, min(3, limit("CLIENT_5M", 3)), 1, 300, now),
                wait(rows, None, client_day(digest, salt, public_request=public), 1, DAY, now),
                self._dispatch_delay(db, now, call, local=not public and loopback(digest, salt)),
            )

    def _dispatch_delay(self, db, now, call, *, local=False):
        name = call.name
        if name == "xkiro" and not p.xkiro_enabled():
            raise p.AnalysisUnavailable
        if not p.key(name) or (name == "gemini" and not gemini_enabled()):
            raise p.AnalysisUnavailable
        daily, minute_tokens, day_tokens = caps(name, local=local)
        tokens = call.reservation
        global_tokens = min(100000, limit("TOTAL_TPD", 100000))
        if tokens > min(minute_tokens, day_tokens, global_tokens, 131072):
            raise p.TooLarge
        # Optional spend guard in micro-USD. Reserve a conservative per-call ceiling.
        budget = limit("BUDGET_MICRO_USD", 0)
        cost = limit(name.upper() + "_MAX_MICRO_USD", 0)
        if budget and not cost:
            raise p.AnalysisUnavailable
        all_rows = db.execute("SELECT * FROM calls ORDER BY ts").fetchall()
        rows = [r for r in all_rows if r["name"] == name]
        hold = db.execute("SELECT until FROM holds WHERE name=?", (name,)).fetchone()
        return max(
            math.ceil(hold[0] - now) if hold else 0,
            wait(all_rows, None, min(50, limit("TOTAL_DAY", 50)), 1, DAY, now),
            wait(all_rows, "tokens", global_tokens, tokens, DAY, now),
            wait(all_rows, "cost", budget, cost, DAY, now) if budget else 0,
            wait(rows, None, daily, 1, DAY, now),
            wait(rows, None, 1, 1, max(61, limit("SPACING", 61)), now),
            wait(rows, "tokens", minute_tokens, tokens, 60, now),
            wait(rows, "tokens", day_tokens, tokens, DAY, now),
        )

    def reserve(self, ticket, call, *, public=False):
        with self.transaction() as (db, now):
            client = db.execute("SELECT digest FROM clients WHERE id=? AND active>0", (ticket,)).fetchone()
            salt = db.execute("SELECT salt FROM settings").fetchone()
            local = bool(not public and client and salt and loopback(client[0], salt[0]))
            delay = self._dispatch_delay(db, now, call, local=local)
            if delay:
                raise p.RateLimited(delay)
            name, tokens = call.name, call.reservation
            cost = limit(name.upper() + "_MAX_MICRO_USD", 0)
            if not db.execute("UPDATE clients SET active=2 WHERE id=? AND active>0", (ticket,)).rowcount:
                raise p.AnalysisUnavailable
            return db.execute("INSERT INTO calls VALUES (?,?,?,?)", (name, now, tokens, cost)).lastrowid

    def finish(self, row, call, failure):
        with self.transaction() as (db, now):
            if type(call.used) is int and call.used > 0:
                db.execute("UPDATE calls SET tokens=? WHERE rowid=?", (call.used, row))
            if isinstance(failure, (p.Throttled, p.Temporary, TimeoutError)):
                prev = db.execute("SELECT failures FROM holds WHERE name=?", (call.name,)).fetchone()
                n = min(3, prev[0]+1) if prev else 1
                upstream = now + (failure.seconds or 0) if isinstance(failure, p.Throttled) else 0
                until = max(upstream, now + 15 * 2**(n-1))
                db.execute("INSERT OR REPLACE INTO holds VALUES (?,?,?,?)", (call.name, n, until, upstream))
                if isinstance(failure, p.Throttled):
                    failure.seconds = math.ceil(max(until, db.execute(
                        "SELECT ts FROM calls WHERE rowid=?", (row,)).fetchone()[0] + max(61, limit("SPACING",61))) - now)
            elif failure is None:
                db.execute("DELETE FROM holds WHERE name=?", (call.name,))


def configured_ledger():
    path = os.getenv("BR_LEDGER_PATH")
    if path is None:
        return Ledger()
    if not Path(path).is_absolute():
        raise RuntimeError("BR_LEDGER_PATH must be absolute")
    return Ledger(Path(path), existing_only=True)


ledger = configured_ledger()
