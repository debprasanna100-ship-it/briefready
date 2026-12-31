# BriefReady

The React workspace sends the current editor text to FastAPI, which analyzes requests with the configured provider, verifies source quotes and calculates website readiness. **Try Sample** only fills the editor. **Analyze Request** submits the current text. General mode hides website scoring. Results and edits stay in memory until you reload or start a new brief.

## Local setup

Use Node.js 24 with npm, Python 3.14 and uv. Run these PowerShell commands from the repository root on a fresh checkout.

```powershell
npm.cmd --prefix web ci
uv venv api/.venv --python 3.14
uv pip sync api/requirements.txt --python api/.venv/Scripts/python.exe
```

### Server configuration and manual rollback

Set the primary explicitly in the FastAPI environment. Use the ignored root `.env` for local work and a server secret store for production. The blank assignments in [.env.example](.env.example) are placeholders. Keep keys out of Git, logs, the frontend, `VITE_*` variables and build artifacts.

| Setting | Approved primary | Manual rollback |
| --- | --- | --- |
| `BR_PRIMARY_PROVIDER` | `xkiro` | `groq` |
| `BR_XKIRO_ENABLED` | `1` | `0` recommended |
| Server secret | `XKIRO_API_KEY` | `GROQ_API_KEY` |
| Model | Set `XKIRO_MODEL=qwen/qwen3.8-max:free` | Pinned to `qwen/qwen3.8-27b` |
| `BR_GEMINI_VERIFIED` | `0` | `0` |

Keep `BR_LOCAL_DEV=0` and `BR_TWO_SLOTS_VERIFIED=0` in production. To roll back, provision the Groq secret, select the rollback column and restart all API workers together. Reverse the change to restore xKiro. Keep the same ledger across changes. Neither path requires the other provider's secret. Missing or unsupported selection, a missing selected credential, an invalid model or an enabled Gemini flag blocks analysis with a sanitized 503. Health checks only verify process availability.

The real `POST /api/analyze` route uses the selected primary for both modes. It never changes providers on quota exhaustion, cooldown, timeout, invalid output or other errors. No browser override, paid substitute or automatic Gemini route is available. The xKiro adapter uses the OpenAI-compatible `https://api.xkiro.com/v1/chat/completions` endpoint and requires the exact free model ID in the response. Only the local evaluation CLI allows explicit comparison requests.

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

Vite proxies `/api` to FastAPI on port 8000 in development and preview. To verify the real browser flow, leave FastAPI running, stop any existing Vite preview and run the following. This uses the configured provider’s quota for the fictional five-page and seven-page examples, spaced one minute apart for the current account limit. On a 429 response with a retry delay of 1–60 seconds the test waits before clicking Retry once. The app never retries a rate limit automatically.

```powershell
$env:BRIEFREADY_LIVE = '1'
try { npm.cmd --prefix web test } finally { Remove-Item Env:BRIEFREADY_LIVE }
```

## Backend checks

Run the HTTP tests from the repository root with both development servers stopped or running. The suite uses a temporary local port and makes no live provider calls.

```powershell
api/.venv/Scripts/python.exe -m unittest discover -s api/tests -t api -v
```

- `GET /api/health` returns HTTP 200 with `{"status":"ok"}`. It checks the app only.
- `POST /api/analyze` accepts a JSON object such as `{"text":"Design a logo.","mode":"auto"}`. Mode defaults to `auto` and also accepts `website` or `general`. The text must contain a non-whitespace character and fit within 10,000 characters.
- Invalid input returns 422. The server returns 429 for rate limits, 502 for unverifiable analysis after at most one permitted correction, 503 for unavailable service or missing credentials, and 504 for timeouts. The two attempts share a 30-second budget.

## Live sample

Set the server key as described above and restart the API after editing the environment file. The following separate check runs the API in-process and sends only the fictional website sample to the configured routing path. It consumes provider quota.

```powershell
Push-Location api
try { .venv/Scripts/python.exe -m tests.live_sample } finally { Pop-Location }
```

Expect page count and logo provider confirmed, design and first draft unclear, and page names and approval missing. The server calculates 2/6 (33.3%). General mode has no score. Evidence uses UTF-16 start and exclusive end offsets. Exact matches establish where words occur. Review the interpretation before relying on the draft.

## Reliability checkpoint · local only

Each dispatch has 14 seconds within the 30-second server deadline. The browser timeout remains 35 seconds. The xKiro path attempts one call. Groq corrections remain subject to the same quotas and at least 61 seconds of spacing, which precludes an immediate correction within this deadline. Invalid and incomplete output is discarded. Reservations include the full UTF-8 payload, framing and 768 output tokens. Input is never truncated. A valid request of up to 10,000 characters can still exceed a provider budget.

| Rolling limit | Calls per day | Tokens per minute | Tokens per day |
| --- | ---: | ---: | ---: |
| xKiro HTTP | 12 | 4,000 | 40,000 |
| Groq | 40 | 4,000 | 80,000 |
| Global across all providers | 50 | — | 100,000 |

These are application ceilings. Upstream capacity may be lower. Reserve before dispatch and retain usage for failures. Honor provider holds and Retry-After. If using the optional spending guard, configure a positive verified maximum cost in micro-USD per dispatch for each selected provider or the server will refuse dispatch.

### Private Railway staging

See [RAILWAY.md](RAILWAY.md) for the one-service build, cost checks, restricted access and ledger handoff. [PHASE6.md](PHASE6.md) tracks release gates. The container defaults to health-only maintenance.

### Production prerequisites

- Use one HTTPS host with a persistent writable volume for the configured ledger and its SQLite sidecars. Local development defaults to the ignored root `.briefready.sqlite3`. Share it across workers on that host. Do not run independent replicas or clear usage during rollback.
- Restrict direct ingress to the trusted proxy. Strip user-supplied forwarding headers at the edge, set the actual client address and restrict Uvicorn's forwarded IP trust to the proxy. Verify distinct visitors and spoofed headers before public use. Unresolved visitors behind one proxy may share a quota.
- Every HTTP client, including a loopback proxy, gets at most three analyses per rolling five minutes, six per rolling day and one active request. Service concurrency remains one. Development-only overrides apply to local command-line checks using the same ledger.
- Check remaining account and ledger capacity, verify the selected provider notice and secrets, then obtain approval for a live route check. Verify size limits, persistence, signed-out desktop and mobile workflows and overlapping traffic before release.

## Hybrid analysis checkpoint

The Dec 31 handoff recorded four passing canonical xKiro CLI cases with exact evidence, zero retries or fallbacks and 8.037 s median latency. That evidence predates the routing change. The new HTTP route has been checked offline only. Phase 6 remains on hold.

### What changed
- Added deterministic server-side website extraction in [api/app/rules.py](api/app/rules.py) for explicit page counts/names, logo supply ownership, explicitly linked first-draft dates, competing counts, optional extra page scope, negation, hypothetical language, explicit supersession and partial/example lists. Rules never infer absence from a failed match, never verify `design` or `approval`, and abstain when uncertain. All spans preserve exact UTF-16 code unit offsets.
- Added hybrid orchestration and reconciliation in [api/app/hybrid.py](api/app/hybrid.py): a strict `HybridCandidate` wire contract (`detected_type`, `findings`, `counterevidence`, duplicate JSON key rejection) for Groq and Gemini adapters. Model candidates cannot override verified rule facts without genuine contrary literal source evidence; unsupported claims of absence cannot erase verified partial evidence; omitted required IDs and fabricated quotes fail closed. Website and General clarification questions are generated deterministically for all and only unresolved items.
- Strengthened shared semantic checks in [api/app/evidence.py](api/app/evidence.py) to reuse active non-superseded page counts and reject vague/pending design confirmations, launch-only or bare first-draft dates, negated/conditional/possession-only logo confirmations, and unconditioned two-quote approvals.
- Wired the hybrid pipeline into [api/app/provider.py](api/app/provider.py) and [api/app/analysis.py](api/app/analysis.py) while preserving the public `AnalysisResponse` schema, exact six website decision IDs, unscored General mode, two-call maximum, 14-second per-call and 30-second total deadlines, `768`-token output cap, persistent SQLite quotas, sanitized logging, disabled Gemini (`BR_GEMINI_VERIFIED=0`), single active slot (`BR_TWO_SLOTS_VERIFIED=0`), and unchanged `web/` UI.
- Added frozen offline/unseen expectations in [api/tests/fixtures.py](api/tests/fixtures.py), comprehensive hybrid tests in [api/tests/test_hybrid.py](api/tests/test_hybrid.py), and the bounded live verification harness [api/tests/evaluate_hybrid.py](api/tests/evaluate_hybrid.py).

### Offline verification (Dec 30, 2026)
- Baseline Git checkpoint created on `main` (`0a56dc8`) excluding `.env`, `.briefready.sqlite3*`, and `.gravitas/`.
- Backend unit tests: **63 passed** (47 existing/updated + 16 new hybrid tests covering extraction, negation, optional scope, parenthesized lists, supersession, AI/rule conflicts, counterevidence, UTF-16 offsets, strict schemas, mocked pipeline runs, and offline `evaluate_hybrid.run_case()`).
- Frontend type-check & production build (`npm.cmd --prefix web run build`): **passed** (`dist/assets/index-CAH5rLBg.js`, `233.69 kB`).
- Offline Playwright browser regression (`BR_TEST_PORT=4179 npm.cmd --prefix web test`, `BRIEFREADY_LIVE` unset): **7 passed, 1 skipped** (`live.spec.ts` skipped; port 4176 was occupied on this host).
- Secret scan across 46 build/source/test files: **0 leaks**.
- Local quota check (`evaluate_hybrid.py --status`, rolling 24h at time of check): Groq 10/40 calls (5,545/80,000 tokens), Gemini 2/10 calls (6,646 reservations, disabled), total 12/50 calls (12,191/100,000 tokens), no active holds.

### Remaining before Phase 6
Run the bounded live verification rounds only after explicit approval, respecting 61-second spacing and client limits (never exceed 10 total outbound calls across Round A + Round B; stop on first failure):

```powershell
Push-Location api
try {
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --status
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --round A
  # In a separate quota window after Round A passes:
  .venv/Scripts/python.exe -m tests.evaluate_hybrid --round B
} finally { Pop-Location }
```

Round A tests `sample` (2/6), `simple` (3/6), `conflict` (3/6) and `logo` (General). Round B repeats those four and adds two unseen briefs (`studio_4of6` 4/6 and `clinic_negation_1of6` 1/6). Do not deploy or claim Phase 6 complete until both live rounds and all remaining release gates (signed-out desktop/mobile runs, input-size matrix, hosting persistence, proxy trust, secret checks) pass.

### Local evaluation limits

The [free model listing](https://xkiro.com/models/qwen/qwen3.8-max%3Afree) lists on/off reasoning, so the adapter omits effort. [Qwen JSON mode](https://docs.xkiro.com/guides/structured-output/) is advisory. The prompt includes the schema and the server validates the entire reply before reconciliation. The [free plan](https://docs.xkiro.com/models/pricing/) shares 500,000 free-model tokens per day, [resetting at midnight UTC](https://docs.xkiro.com/api/rate-limits/), with [two concurrent free Qwen calls per account](https://docs.xkiro.com/api/concurrency-limits/). Recheck current account access, remaining allowance and effective rate limits before live use.

For approved local CLI checks only, `BR_LOCAL_DEV=1` permits `BR_LOCAL_CLIENT_DAY=18` and an optional `BR_LOCAL_XKIRO_DAY=16` for loopback. Default xKiro capacity stays at 12. The CLI shares the IPv4 loopback history with the local app. These overrides never raise HTTP limits.

#### Controlled comparison after explicit approval

From `api`, `.venv/Scripts/python.exe -m tests.evaluate_hybrid --status` inspects local usage without contacting providers. The round commands use the configured primary. Explicit `--live-case xkiro sample` or `--live-case groq sample` selects one adapter for a synthetic case. xKiro evaluation needs both local development and xKiro enabled. Every live command consumes capacity and requires prior approval.

Pair the same four canonical cases from Round A with the held-out cases `archive` (2/6, May deadline) and `orchard` (2/6, page range and concrete color). Alternate provider order by case. Stop on failure or quota refusal, with no retries or identity changes. Split across windows as necessary. A full comparison needs up to 12 dispatches across both providers.

Report each provider's passed fixtures divided by dispatched cases, coverage out of six and median elapsed milliseconds for jointly passing pairs. Count provider and validation failures separately, exclude denied admissions and mark unrun cases pending. Compare exact evidence offsets, expected decisions, values, question coverage and readiness using the frozen checks. General stays unscored. Keep only sanitized result lines. Mock results do not establish live accuracy or latency.
