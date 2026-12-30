# BriefReady

The React workspace sends the current editor text to FastAPI, which analyzes requests with Groq, verifies source quotes and calculates website readiness. **Try Sample** only fills the editor. **Analyze Request** submits the current text. General mode hides website scoring. Results and edits stay in memory until you reload or start a new brief.

## Local setup

Use Node.js 24 with npm, Python 3.14 and uv. Run these PowerShell commands from the repository root on a fresh checkout.

```powershell
npm.cmd --prefix web ci
uv venv api/.venv --python 3.14
uv pip sync api/requirements.txt --python api/.venv/Scripts/python.exe
```

Both servers start without a Groq key. For live analysis, set `GROQ_API_KEY` in the server environment or a local root `.env` based on [.env.example](.env.example). Keep the key out of the web folder and all `VITE_` variables.

## Run locally

Start FastAPI in one terminal.

```powershell
api/.venv/Scripts/python.exe -m uvicorn app.main:app --app-dir api --reload
```

Start Vite in a second terminal.

```powershell
npm.cmd --prefix web run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open the [React page](http://127.0.0.1:5173/) and [API docs](http://127.0.0.1:8000/docs). Stop each server with Ctrl+C.

Run `npm.cmd --prefix web run build` to type-check and build the frontend.

Run `npm.cmd --prefix web test` to build and test the sample flow at 1280, 768, 390 and 320 px. The Playwright suite uses installed Edge on Windows or Playwright Chromium elsewhere. It serves the production build on loopback port 4176 and saves screenshots in `web/test-results/`.

Vite proxies `/api` to FastAPI on port 8000 in development and preview. To verify the real browser flow, leave FastAPI running, stop any existing Vite preview and run the following. This uses Groq quota for the fictional five-page and seven-page examples, spaced one minute apart for the current account limit. On a 429 response with a retry delay of 1–60 seconds the test waits before clicking Retry once. The app never retries a rate limit automatically.

```powershell
$env:BRIEFREADY_LIVE = '1'
try { npm.cmd --prefix web test } finally { Remove-Item Env:BRIEFREADY_LIVE }
```

## Backend checks

Run the HTTP tests from the repository root with both development servers stopped or running. The suite uses a temporary local port and makes no Groq calls.

```powershell
api/.venv/Scripts/python.exe -m unittest discover -s api/tests -t api -v
```

- `GET /api/health` returns HTTP 200 with `{"status":"ok"}`. It checks the app only.
- `POST /api/analyze` accepts a JSON object such as `{"text":"Design a logo.","mode":"auto"}`. Mode defaults to `auto` and also accepts `website` or `general`. The text must contain a non-whitespace character and fit within 10,000 characters.
- Invalid input returns 422. The server returns 429 for rate limits, 502 for unverifiable analysis after at most one permitted correction, 503 for unavailable service or missing credentials, and 504 for timeouts. The two attempts share a 30-second budget.

## Live sample

Set the server key as described above and restart the API after editing the environment file. With a key present, analysis sends client text to Groq using `qwen/qwen3.8-27b`. The following separate check runs the API in-process and sends only the fictional website sample to the configured routing path. It consumes provider quota.

```powershell
Push-Location api
try { .venv/Scripts/python.exe -m tests.live_sample } finally { Pop-Location }
```

Expect page count and logo provider confirmed, design and first draft unclear, and page names and approval missing. The server calculates 2/6 (33.3%). General mode has no score. Evidence uses UTF-16 start and exclusive end offsets. Exact matches establish where words occur. Review the interpretation before relying on the draft.

## Reliability checkpoint · local only

The server uses Groq first. A transient 429, 500, 502, 503, 504 or network timeout can route to Google Gemini Helium once. A known active Groq 429 Retry-After permits a direct Gemini attempt. Local limits, unsafe or refused content, missing credentials, size and validation failures never authorize fallback. Each call has at most 14 seconds within 30 seconds total. A correction needs an available slot, so the default 61-second pacing normally prevents it. Incomplete or unverified output is discarded.

Keep BR_GEMINI_VERIFIED and BR_TWO_SLOTS_VERIFIED at zero until their separate checks pass. For Gemini, verify structured responses and enter the project's actual request and token quotas in [.env.example](.env.example)'s corresponding server settings before enabling. The router uses at most half those values and 10 calls per rolling day. Set tighter Groq limits where required. Input reservations include the full UTF-8 payload, framing and 768 output tokens. The API accepts 10,000 characters but a provider budget may require a shorter request. No text is clipped.

The ignored root SQLite file holds keyed client digests and anonymous usage records for rolling windows. Use one host with a persistent writable volume shared by all workers. Do not use independent replicas. Only trust forwarding headers from the actual reverse proxy. Clients sharing an address share the 3-per-5-minute and 6-per-day allowances. One analysis at a time by default. Outbound attempts including failures count against the daily 50-call and 100,000-token ceilings. Optional spending guard uses micro-USD per rolling day and manually verified worst-case per-call costs. Set all three cost values before paid use. Without a monetary budget, only usage limits apply.

Run the offline suite first. From api, run `.venv/Scripts/python.exe -m tests.judges` for the three fictional requests against the in-process API. It respects the ledger and simulates one manual retry after a short cooldown. For isolated model qualification, `.venv/Scripts/python.exe -m tests.checkpoint gemini sample` directly probes one adapter with fictional data outside public routing. These probes consume provider quota separately. Do not use client text. Never enable a second slot solely on simulated results.
