"""Explicit live check. Excluded from automatic test discovery."""
import asyncio

import httpx

from app import provider
from app.main import app
from tests.test_analysis import SAMPLE


async def main():
    try:
        provider.primary()
    except provider.AnalysisUnavailable:
        raise SystemExit("Live check blocked by invalid primary configuration.") from None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.post("/api/analyze", json={"text": SAMPLE})
    result = response.json()
    if response.status_code != 200:
        raise SystemExit(f"Live check failed: {response.status_code} {result['code']}")
    statuses = {item["id"]: item["status"] for item in result["findings"]}
    expected = {
        "page_count": "confirmed", "logo_provider": "confirmed",
        "design": "unclear", "first_draft": "unclear",
        "page_names": "missing", "approval": "missing",
    }
    for key, state in expected.items():
        if statuses.get(key) != state:
            raise SystemExit(f"Unexpected sample decision for {key}: expected {state}.")
    for item in result["findings"]:
        if bool(item["evidence"]) != (item["status"] != "missing"):
            raise SystemExit("Evidence does not match the finding status.")
        for span in item["evidence"]:
            # This fixed sample is ASCII, so Python and UTF-16 indices coincide.
            if SAMPLE[span["start"]:span["end"]] != span["quote"]:
                raise SystemExit("Evidence offsets do not match the original sample.")
    if result["readiness"] != {"confirmed": 2, "total": 6, "percent": 33.3}:
        raise SystemExit("Unexpected sample readiness.")
    print("Live sample passed: 2/6 (33.3%).")


if __name__ == "__main__":
    asyncio.run(main())
