"""Local ASGI verification with real demo quotas, using fictional fixtures only."""
import asyncio
import time
import httpx
from app.main import app
from tests.checkpoint import CASES, verify
from app.schemas import AnalysisResponse


async def main():
    passed = 0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("192.0.2.7", 1234)),
                                 base_url="http://localhost") as client:
        for case in ("sample", "simple", "conflict"):
            text, mode, _ = CASES[case]
            for attempt in range(2):
                start = time.monotonic()
                r = await client.post("/api/analyze", json={"text": text, "mode": mode})
                data = r.json()
                delay = data.get("retry_after_seconds") or 0
                print(case, attempt + 1, r.status_code, round(time.monotonic()-start, 2),
                      "retry", delay, flush=True)
                if attempt == 0 and r.status_code == 429 and 0 < delay <= 62:
                    await asyncio.sleep(delay)
                    continue
                if r.status_code == 200:
                    verify(case, AnalysisResponse.model_validate(data))
                    passed += 1
                    print("verified", data["readiness"], flush=True)
                break
    return passed == 3


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
