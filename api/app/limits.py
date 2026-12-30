"""Single-host, multi-worker demo ledger. No client text, IPs or provider secrets."""
import hashlib
import hmac
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import provider as p

DAY = 86400
DEFAULT = Path(__file__).resolve().parents[2] / ".briefready.sqlite3"


def limit(key, default):
    value = os.getenv("BR_" + key, str(default))
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise p.AnalysisUnavailable
    return int(value)


def caps(name):
    if name == "groq":
        return (min(40, limit("GROQ_DAY", 40)), min(4000, limit("GROQ_TPM", 4000)),
                min(80000, limit("GROQ_TPD", 80000)))
    # Verified account quotas only. Missing configuration disables the fallback.
    return (min(10, limit("GEMINI_RPD", 0) // 2) if limit("GEMINI_RPM", 0) >= 2 else 0,
            limit("GEMINI_TPM", 0) // 2, limit("GEMINI_TPD", 0) // 2)


def enabled():
    return bool(p.key("gemini") and limit("GEMINI_VERIFIED", 0) == 1 and all(caps("gemini")))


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
    def __init__(self, path=DEFAULT, clock=time.time):
        self.path = path
        self.clock = clock

    @contextmanager
    def transaction(self):
        try:
            db = sqlite3.connect(self.path, timeout=0.2)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE IF NOT EXISTS settings (salt BLOB)")
                    db.execute("CREATE TABLE IF NOT EXISTS clients (id TEXT, digest BLOB, ts REAL, active INTEGER)")
                    db.execute("CREATE TABLE IF NOT EXISTS calls (name TEXT, ts REAL, tokens INTEGER, cost INTEGER)")
                    db.execute("CREATE TABLE IF NOT EXISTS holds (name TEXT PRIMARY KEY, failures INTEGER, until REAL, upstream REAL)")
                    now = self.clock()
                    for table in ("clients", "calls"):
                        db.execute(f"DELETE FROM {table} WHERE ts <= ?", (now - DAY,))
                    db.execute("UPDATE clients SET active=0 WHERE ts <= ? AND active=1", (now - 30,))
                    yield db, now
            finally:
                db.close()
        except sqlite3.Error:
            raise p.AnalysisUnavailable from None

    @contextmanager
    def admit(self, address):
        ticket = secrets.token_hex(12)
        with self.transaction() as (db, now):
            salt = db.execute("SELECT salt FROM settings").fetchone()
            if not salt:
                db.execute("INSERT INTO settings VALUES (?)", (secrets.token_bytes(32),))
                salt = db.execute("SELECT salt FROM settings").fetchone()
            digest = hmac.digest(salt[0], address.encode(), hashlib.sha256)
            rows = db.execute("SELECT * FROM clients WHERE digest=? ORDER BY ts", (digest,)).fetchall()
            delay = max(wait(rows, None, limit("CLIENT_5M", 3), 1, 300, now),
                        wait(rows, None, limit("CLIENT_DAY", 6), 1, DAY, now))
            if delay:
                raise p.RateLimited(delay)
            slots = 2 if limit("TWO_SLOTS_VERIFIED", 0) == 1 else 1
            if any(r["active"] for r in rows) or db.execute(
                "SELECT COUNT(*) FROM clients WHERE active=1"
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

    def route(self):
        with self.transaction() as (db, now):
            hold = db.execute("SELECT * FROM holds WHERE name='groq'").fetchone()
            if hold and hold["upstream"] > now and enabled():
                return "gemini"
            return "groq"

    def reserve(self, ticket, call):
        name = call.name
        if not p.key(name) or (name == "gemini" and not enabled()):
            raise p.AnalysisUnavailable
        daily, minute_tokens, day_tokens = caps(name)
        tokens = call.reservation
        global_tokens = min(100000, limit("TOTAL_TPD", 100000))
        if tokens > min(minute_tokens, day_tokens, global_tokens, 131072):
            raise p.TooLarge
        # Optional spend guard in micro-USD. Reserve a conservative per-call ceiling.
        budget = limit("BUDGET_MICRO_USD", 0)
        cost = limit(name.upper() + "_MAX_MICRO_USD", 0)
        if budget and not cost:
            raise p.AnalysisUnavailable
        with self.transaction() as (db, now):
            all_rows = db.execute("SELECT * FROM calls ORDER BY ts").fetchall()
            rows = [r for r in all_rows if r["name"] == name]
            hold = db.execute("SELECT until FROM holds WHERE name=?", (name,)).fetchone()
            delay = max(
                math.ceil(hold[0] - now) if hold else 0,
                wait(all_rows, None, min(50, limit("TOTAL_DAY", 50)), 1, DAY, now),
                wait(all_rows, "tokens", global_tokens, tokens, DAY, now),
                wait(all_rows, "cost", budget, cost, DAY, now) if budget else 0,
                wait(rows, None, daily, 1, DAY, now),
                wait(rows, None, 1, 1, max(61, limit("SPACING", 61)), now),
                wait(rows, "tokens", minute_tokens, tokens, 60, now),
                wait(rows, "tokens", day_tokens, tokens, DAY, now),
            )
            if delay:
                raise p.RateLimited(delay)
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


ledger = Ledger()
