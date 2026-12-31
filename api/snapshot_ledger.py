"""One-way snapshot after all writers have stopped. Never opens a provider."""
import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def snapshot(source: Path, target: Path):
    target = target.resolve()
    if target.is_relative_to(ROOT) or target.suffix != ".sqlite3":
        raise ValueError("Use a new .sqlite3 path outside the repository")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT count(*) FROM clients WHERE active != 0").fetchone()[0]:
            raise ValueError("Active admissions remain. Stop and investigate.")
        if db.execute("SELECT length(salt) FROM settings").fetchall() != [(32,)]:
            raise ValueError("Unexpected ledger identity")
        target.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(target)) as copy:
            db.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Unusable snapshot")
            for table in ("settings", "calls", "clients", "holds"):
                query = f"SELECT * FROM {table} ORDER BY rowid"
                if db.execute(query).fetchall() != copy.execute(query).fetchall():
                    raise ValueError("Snapshot mismatch")
    if any(target.parent.glob(target.name + "-*")):
        raise ValueError("Unexpected snapshot sidecars")
    return hashlib.sha256(target.read_bytes()).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Supply a fresh path in a private encrypted directory")
    print(snapshot(ROOT / ".briefready.sqlite3", Path(sys.argv[1])))
