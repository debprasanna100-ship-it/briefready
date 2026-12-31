"""Bounded live hybrid evaluation harness (never auto-discovered by unittest).

Usage (from api/):
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --status
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --round A
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --round B

Never prints API keys, raw client text, raw quotes, or provider error bodies.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import time

from pydantic import ValidationError

from app import analysis, hybrid, limits, provider, rules
from app.main import app  # loads .env for server-side key only
from app.schemas import AnalysisRequest
from tests.fixtures import FIXTURES, HOLDOUT, ROUND_A, ROUND_B, verify_fixture

COMPARISON = (*ROUND_A, *HOLDOUT)


def print_quota_status() -> int:
    db_path = limits.ledger.path
    now = time.time()
    print(f"ledger_exists={db_path.exists()} gemini_verified={limits.limit('GEMINI_VERIFIED', 0)} two_slots={limits.limit('TWO_SLOTS_VERIFIED', 0)}")
    print(f"groq_caps={limits.caps('groq')} total_day_cap={min(50, limits.limit('TOTAL_DAY', 50))} total_tpd_cap={min(100000, limits.limit('TOTAL_TPD', 100000))}")
    print(f"groq_key_set={bool(provider.key('groq'))} spacing_s={max(61, limits.limit('SPACING', 61))}")
    print(f"xkiro_enabled={provider.xkiro_enabled()} xkiro_caps={limits.caps('xkiro')} xkiro_local_caps={limits.caps('xkiro', local=True)}")
    if not db_path.exists():
        print("calls_24h=none holds=none")
        return 0
    conn = sqlite3.connect(db_path, timeout=1.0)
    try:
        rows = conn.execute(
            "SELECT name, COUNT(*), COALESCE(SUM(tokens), 0), MAX(ts) FROM calls WHERE ts > ? GROUP BY name",
            (now - 86400,),
        ).fetchall()
        holds = conn.execute("SELECT name, failures, until, upstream FROM holds").fetchall()
        clients_5m = conn.execute("SELECT COUNT(*) FROM clients WHERE ts > ?", (now - 300,)).fetchone()[0]
        clients_24h = conn.execute("SELECT COUNT(*) FROM clients WHERE ts > ?", (now - 86400,)).fetchone()[0]
    finally:
        conn.close()
    print(f"clients_5m={clients_5m} clients_24h={clients_24h}")
    if not rows:
        print("calls_24h=none")
    for name, count, tokens, last_ts in rows:
        ago = round(now - last_ts, 1)
        print(f"calls_24h provider={name} count={count} tokens={tokens} last_call_ago_s={ago}")
    if not holds:
        print("holds=none")
    for name, failures, until, upstream in holds:
        rem = max(0, round(until - now, 1))
        up_rem = max(0, round(upstream - now, 1))
        print(f"hold provider={name} failures={failures} remaining_s={rem} upstream_remaining_s={up_rem}")
    return 0


async def run_case(name: str, client_id: str, backend: str = "groq") -> bool:
    if backend not in ("groq", "xkiro") or not __debug__:
        raise SystemExit("Use a supported comparison provider and enable fixture assertions.")
    if backend == "xkiro" and (os.getenv("BR_LOCAL_DEV") != "1" or not provider.xkiro_enabled()
                               or client_id != "127.0.0.1"):
        print("provider=xkiro status=STOP stage=configuration")
        return False
    spec = HOLDOUT[name] if name in HOLDOUT else FIXTURES[name]
    request = AnalysisRequest(text=spec.text, mode=spec.mode)
    obs = rules.extract_website(spec.text) if spec.mode != "general" else None
    call = provider.prepare(backend, request, observations=obs)
    db = limits.ledger
    started = time.monotonic()
    stage = "admission"
    failure = None
    try:
        async with asyncio.timeout(30):
            with db.admit(client_id) as ticket:
                row = db.reserve(ticket, call)
                stage = "provider"
                try:
                    candidate = await provider.fetch(call)
                    stage = "reconcile"
                    result = hybrid.reconcile(request, obs, candidate)
                    stage = "fixture"
                    verify_fixture(name, result)
                except BaseException as exc:
                    failure = exc
                    if isinstance(exc, (ValueError, provider.Incomplete)):
                        call.category = analysis.rejection_category(exc, stage)
                    raise
                finally:
                    db.finish(row, call, failure)
        ms = round((time.monotonic() - started) * 1000)
        score = f"{result.readiness.confirmed}/6" if result.readiness else "unscored"
        print(
            f"provider={backend} case={name} status=PASS type={result.effective_type} score={score} "
            f"questions={len(result.questions)} ms={ms} http={call.status} finish={call.finish} "
            f"bytes={call.response_bytes} total_tokens={call.used} output_tokens={call.completion}",
            flush=True,
        )
        return True
    except ValidationError as exc:
        code = exc.errors(include_input=False)[0]["type"]
        ms = round((time.monotonic() - started) * 1000)
        print(f"provider={backend} case={name} status=STOP stage={stage} error=ValidationError:{code} ms={ms} http={call.status}", flush=True)
        return False
    except (ValueError, AssertionError, provider.AnalysisUnavailable, provider.Incomplete,
            provider.RateLimited, provider.TooLarge, provider.Temporary, TimeoutError) as exc:
        ms = round((time.monotonic() - started) * 1000)
        detail = f" retry_after={exc.seconds}" if isinstance(exc, provider.RateLimited) and exc.seconds is not None else ""
        print(
            f"provider={backend} case={name} status=STOP stage={stage} error={type(exc).__name__}{detail} "
            f"ms={ms} http={call.status} finish={call.finish} category={call.category}",
            flush=True,
        )
        return False


async def run_round(round_id: str) -> int:
    if round_id not in ("A", "B"):
        raise SystemExit("Specify --round A or --round B")
    cases = ROUND_A if round_id == "A" else ROUND_B
    try:
        backend = provider.primary()
    except provider.AnalysisUnavailable:
        raise SystemExit("Invalid primary configuration.") from None
    model = provider.XKIRO_MODEL if backend == "xkiro" else provider.MODEL
    print(f"starting_live_round={round_id} model={model} cases={','.join(cases)}", flush=True)
    spacing = max(62, limits.limit("SPACING", 61) + 1)
    for idx, name in enumerate(cases):
        if idx > 0:
            # Respect 61s spacing and 3-per-5-minute client limit.
            delay = 301 if idx == 3 else spacing
            print(f"waiting_s={delay} before={name}", flush=True)
            await asyncio.sleep(delay)
        ok = await run_case(name, "127.0.0.1", backend)
        if not ok:
            print(f"round={round_id} stopped_on={name}", flush=True)
            return 1
    print(f"round={round_id} status=PASS count={len(cases)}", flush=True)
    return 0


def main(argv: list[str]) -> int:
    if (len(argv) == 3 and argv[0] == "--live-case" and argv[1] in ("groq", "xkiro")
            and argv[2] in COMPARISON):
        return int(not asyncio.run(run_case(argv[2], "127.0.0.1", argv[1])))
    if argv == ["--status"]:
        return print_quota_status()
    if len(argv) == 2 and argv[0] == "--round":
        return asyncio.run(run_round(argv[1]))
    raise SystemExit("Usage: python -m tests.evaluate_hybrid --status | --round A | --round B "
                     "| --live-case {groq,xkiro} {" + ",".join(COMPARISON) + "}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
