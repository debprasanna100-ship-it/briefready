"""Single Railway service. Public ingress is opt-in and separate from private staging."""
import ipaddress
import logging
import os
import re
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


def public_ingress(request: Request, domain: str):
    # Deployment invariant: this is the only service in the environment, no
    # raw TCP proxy or CDN. Railway's HTTP edge overwrites X-Real-IP and
    # X-Forwarded-Proto. Neither header authenticates arbitrary private peers.
    headers = request.headers
    if (not request.client or ipaddress.ip_address(request.client.host).is_loopback
            or headers.getlist("host") != [domain]
            or headers.getlist("x-forwarded-proto") != ["https"]):
        return JSONResponse({"detail": "Invalid ingress"}, status_code=403)
    if request.method in {"GET", "HEAD"}:
        path = request.url.path
        if (path not in {"/", "/index.html", "/logo.svg", "/favicon.svg"}
                and not re.fullmatch(r"/assets/[\w.-]+\.(?:js|css|woff2)", path)):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return None
    if request.method != "POST" or request.url.path != "/api/analyze":
        return JSONResponse({"detail": "Method not allowed"}, status_code=405)
    if headers.getlist("origin") != ["https://" + domain]:
        return JSONResponse({"detail": "Invalid origin"}, status_code=403)
    addresses = headers.getlist("x-real-ip")
    try:
        if len(addresses) != 1 or "%" in addresses[0]:
            raise ValueError
        ip = ipaddress.ip_address(addresses[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise ValueError
    except ValueError:
        return JSONResponse({"detail": "Invalid visitor"}, status_code=403)
    types = headers.getlist("content-type")
    if (len(types) != 1 or types[0].split(";")[0].strip().lower() != "application/json"
            or "content-encoding" in headers):
        return JSONResponse({"detail": "Expected JSON"}, status_code=415)
    # 10,000 escaped surrogate pairs plus the JSON wrapper fit in 128 KiB.
    lengths = headers.getlist("content-length")
    if ("transfer-encoding" in headers or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,6}", lengths[0])):
        return JSONResponse({"detail": "Content length required"}, status_code=411)
    if int(lengths[0]) > 131072:
        return JSONResponse({"detail": "Request too large"}, status_code=413)
    request.scope["client"] = (str(ip), 0)
    return None


def staging_app(dist=DIST):
    mode = os.environ.get("BR_STAGE_MODE", "maintenance")
    if mode not in {"maintenance", "preview", "active", "public"} or any(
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
    if mode in {"active", "public"}:
        provider.primary()
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
    if mode == "public" and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.up\.railway\.app", domain):
        raise RuntimeError("Expected a Railway HTTPS service domain")

    api = create_app(staging=True)

    @api.middleware("http")
    async def access(request: Request, call_next):
        # Health is deliberately process-only. SSH -L connects from container loopback.
        if request.url.path == "/api/health" and request.method == "GET":
            return await call_next(request)
        if mode == "public":
            rejection = public_ingress(request, domain)
            if rejection is not None:
                return rejection
        elif (not request.client or request.client.host != "127.0.0.1"
                or request.url.hostname not in {"127.0.0.1", "localhost"}):
            return JSONResponse({"detail": "Private staging"}, status_code=403)
        elif mode == "maintenance" or (request.method == "POST" and mode != "active"):
            return JSONResponse({"detail": "Analysis disabled"}, status_code=503)
        elif request.method == "POST" and request.headers.get("origin") not in {
            "https://localhost:8443", "https://127.0.0.1:8443"
        }:
            return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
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
                workers=1, proxy_headers=False, access_log=False, limit_concurrency=64,
                ws="none", server_header=False)


if __name__ == "__main__":
    main()
