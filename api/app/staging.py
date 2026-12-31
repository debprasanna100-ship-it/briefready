"""Single Railway service. Private access through an authenticated SSH tunnel."""
import logging
import os
from pathlib import Path

import uvicorn
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import limits, provider
from .main import create_app

DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
VOLUME = Path("/data")
DATABASE = VOLUME / "briefready" / "usage.sqlite3"


def staging_app(dist=DIST):
    mode = os.environ.get("BR_STAGE_MODE", "maintenance")
    if mode not in {"maintenance", "preview", "active"} or any(
        os.getenv(name, "0") != "0"
        for name in ("BR_LOCAL_DEV", "BR_GEMINI_VERIFIED", "BR_TWO_SLOTS_VERIFIED")
    ):
        raise RuntimeError("Unsafe staging settings")
    if not (dist / "index.html").is_file():
        raise RuntimeError("Production bundle missing")
    if mode != "maintenance":
        if not limits.ledger.existing_only:
            raise RuntimeError("An existing ledger is required")
        limits.ledger.check_storage()
    if mode == "active":
        provider.primary()

    api = create_app(staging=True)

    @api.middleware("http")
    async def private_access(request: Request, call_next):
        # Health is deliberately process-only. SSH -L connects from container loopback.
        if request.url.path == "/api/health" and request.method == "GET":
            return await call_next(request)
        if (not request.client or request.client.host != "127.0.0.1"
                or request.url.hostname not in {"127.0.0.1", "localhost"}):
            return JSONResponse({"detail": "Private staging"}, status_code=403)
        if mode == "maintenance" or (request.method == "POST" and mode != "active"):
            return JSONResponse({"detail": "Analysis disabled"}, status_code=503)
        if request.method == "POST" and request.headers.get("origin") not in {
            "https://localhost:8443", "https://127.0.0.1:8443"
        }:
            return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    # Only the Vite output is web-readable. Existing API routes take precedence.
    api.mount("/", StaticFiles(directory=dist, html=True))
    return api


def main():
    if (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") != str(VOLUME)
            or not VOLUME.is_mount() or limits.ledger.path != DATABASE
            or DATABASE.resolve() != DATABASE):
        raise RuntimeError("Expected the dedicated Railway ledger volume")
    os.umask(0o077)
    # Railway mounts volumes as root. Only the private data directory needs a new owner.
    DATABASE.parent.mkdir(mode=0o700, exist_ok=True)
    if os.getuid() == 0:
        os.chown(DATABASE.parent, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    # Existing sanitized dispatch summaries include provider, model, latency and outcome.
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("briefready").setLevel(logging.INFO)
    uvicorn.run(staging_app(), host="0.0.0.0", port=int(os.environ["PORT"]),
                workers=1, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
