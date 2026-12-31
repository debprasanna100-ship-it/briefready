<p align="center">
  <img src="web/public/logo.svg" width="90" alt="BriefReady fragmented B logo">
</p>
<h1 align="center">BriefReady</h1>
<p align="center"><strong>Less guessing. More building.</strong></p>
<p align="center">
  <img alt="CodeOfDuty Round 2" src="https://img.shields.io/badge/CodeOfDuty-Round%202-4f46e5">
  <img alt="React and TypeScript" src="https://img.shields.io/badge/React-TypeScript-2563eb">
  <img alt="FastAPI and SQLite" src="https://img.shields.io/badge/FastAPI-SQLite-0f766e">
  <img alt="Hosted verification pending" src="https://img.shields.io/badge/Hosted%20verification-pending-805500">
</p>

**BriefReady turns a scattered client message into a project brief you can check against the original words.** It shows what the client confirmed, where the request contradicts itself and which questions to ask before quoting the work.

[See the workspace](#workspace) · [Review the café example](#example) · [Explore the architecture](#architecture) · [Check test results](#verification) · [Run locally](#local-development)

## Why BriefReady

A café asks for a five-page website, then mentions online ordering. A freelancer who quotes five pages may absorb extra work. A designer who assumes six may price a feature the client never approved.

BriefReady helps freelancers, designers, developers and small agencies catch that uncertainty before kickoff. Each supported finding links back to the client's wording. When the wording leaves room for two answers, the brief keeps the choice open and gives the team a question to send.

## Workspace

**Stitch v9 · Offline preview with mock output.** These screenshots show the implemented React workspace at 1280 px and 390 px. The [Playwright fixture](web/tests/workspace.spec.ts) supplies a fictional five-page request, a simplified question and a sample draft. Select either image for full resolution.

<table>
  <tr>
    <th>Desktop · Source and findings</th>
    <th>Mobile · Review</th>
  </tr>
  <tr>
    <td valign="top" width="85%"><a href="docs/images/stitch-v9-desktop.webp"><img src="docs/images/stitch-v9-desktop.webp" alt="Desktop mock output with underlined client wording beside two confirmed, two unclear and two missing decisions"></a></td>
    <td valign="top" width="15%"><a href="docs/images/stitch-v9-mobile.webp"><img src="docs/images/stitch-v9-mobile.webp" alt="Mobile mock output with stacked evidence cards, questions, draft and checklist"></a></td>
  </tr>
</table>

**Try the review yourself.** Choose **Try Sample** to fill the editor without sending anything. In a configured app, **Analyze Request** submits the current text to the selected provider and consumes quota. The sample label describes the input. Only the offline tests mock the response.

Select **modern** to see why the visual direction is unclear. Then select **Exact page names** to see what the client left out. The sample confirms the page count and logo provider, giving **2/6 (33.3%)**.

## From request to brief

```mermaid
flowchart TD
    A["Paste the client request"] --> B["Auto-detect or choose Website or General"]
    B --> C["Analyze Request"]
    C --> D["Verify quotes against the source"]
    D --> E["Review confirmed, unclear and missing decisions"]
    E --> F["Copy questions and clarify with the client"]
    F --> G["Edit the brief and check off tasks"]
    G --> H["Copy the brief or export both as Markdown"]
```

| Feature | What you can do |
| --- | --- |
| Source review | Select a phrase or a finding to highlight the matching evidence. Missing decisions have no invented quote. |
| Project types | Use the six website decisions or switch to General for project-specific findings and questions. |
| Clarification | Copy one prioritized question or the entire list. Collect answers outside the app and edit the draft yourself. |
| Handoff | Switch project types without losing edits, tick checklist items, copy the brief or download `briefready.md` with the checklist. |

## Example

### Would you quote five pages or six?

The fictional café request comes from the [contradiction test case](api/tests/checkpoint.py).

> Hey, we need a five-page website for our new café: Home, Menu, About, Gallery and Contact. Actually, we might also need an online ordering page, so maybe six pages. Please follow the style of the reference websites we'll send you. Our designer will supply the logo. We need the first draft by February 10, and our marketing manager will approve it once the mobile layout and menu links work correctly.

| Website decision | Status | What the message supports |
| --- | --- | --- |
| Logo provider | Confirmed | The café's designer will supply the logo. |
| First draft | Confirmed | February 10 applies specifically to the first draft. |
| Approval | Confirmed | The marketing manager approves once the mobile layout and menu links work. |
| Page count | Unclear | Five pages are requested, but six remain possible. |
| Exact page names | Unclear | The five named pages are known. Online ordering could change the final list. |
| Visual expectations | Unclear | The client promises references but has yet to supply them. |

**Website readiness is 3/6 (50%).** It measures decision completion. It says nothing about AI confidence or how much work is finished. Only confirmed decisions count. **General projects have no website score.**

A useful first question would be *“Should we include Online Ordering as a sixth page in this quote, or keep the five listed pages and price ordering separately?”* That answer can settle both the count and the page list. The team still needs the design references.

## Architecture

```mermaid
flowchart TD
    UI["React + TypeScript workspace"] -->|POST /api/analyze| API["FastAPI validation and routing"]
    API --> L["SQLite admission, quotas and holds"]
    L --> R["Deterministic website rules"]
    R -->|Observations| P["Selected provider"]
    L -->|General override| P
    P --> X["xKiro · Qwen 3.8 Max Free"]
    P -.->|Manual rollback only| G["Groq"]
    R --> V["Reconcile evidence and validate UTF-16 spans"]
    X --> V
    G --> V
    V --> S["Website score when applicable, questions and draft"]
    S --> W["React review and export"]
    P -.- N["Gemini disabled · No automatic fallback"]
```

The server owns the decision rules, score and questions. The model proposes findings and counterevidence. Only one provider is selected for a request.

1. [Website rules](api/app/rules.py) look for explicit counts, names, logo ownership and first-draft dates. They account for negation, revisions, optional pages and partial lists. They leave design and approval to contextual review. A failed match alone cannot establish that something is missing.
2. [Hybrid reconciliation](api/app/hybrid.py) checks the structured response, including required IDs and counterevidence. The server rejects duplicate JSON keys and fabricated quotes. A model cannot erase a verified fact by claiming it is absent. Contradictory source text can reopen a decision.
3. [Evidence validation](api/app/evidence.py) checks exact quotes and their UTF-16 offsets, with an inclusive start and exclusive end. A launch date cannot stand in for a first draft. Approval requires both an approver and acceptance criteria. A matching quote establishes where words occur. The reader still needs to check their meaning.
4. [Scoring](api/app/scoring.py) counts the six fixed Website decisions. The server generates questions for unresolved items and assembles the [draft and checklist](api/app/drafts.py). Invalid or incomplete output is discarded.

| Layer | Technology |
| --- | --- |
| Workspace | React, TypeScript, Vite, CSS, locally bundled Inter and Plus Jakarta Sans |
| API | Python, FastAPI, Pydantic, Uvicorn |
| Analysis | Deterministic rules, [provider adapters](api/app/provider.py), [analysis pipeline](api/app/analysis.py) |
| Usage controls | [SQLite ledger](api/app/limits.py) with rolling quotas, reservations and cooldowns |
| Verification and packaging | Python unittest, Playwright, Docker, private Railway staging configuration |

## Privacy and responsible AI

- **Remove sensitive details before analysis.** The configured provider receives the submitted text. Replace names, contact details and confidential terms with placeholders. Review the provider's data policy before using client material.
- **Save the handoff deliberately.** Results and edits stay in browser memory until reload or **New Brief**. Changing project type after analysis can send another request if the result is uncached. Clipboard copies and downloads remain under your control.
- **Separate usage from content.** The SQLite ledger records keyed client digests, timestamps, reservations, costs and holds. It stores no briefs or quotes. Keep request bodies, replies, drafts and credentials out of logging and telemetry.
- **Keep a person in the review.** Check the highlighted text and resolve ambiguous scope with the client before sharing a quote. A readiness score cannot authorize work.

## Verification

These are recorded project checks. Hosted live verification remains **pending**.

| Check | Recorded result | Scope |
| --- | --- | --- |
| Backend | 131 tests passed | Offline API, evidence, routing, limits and staging checks |
| Browser | 11 tests passed | Offline Playwright workspace suite with mocked analysis |
| Responsive layout | Passed | 1440, 1280, 768, 390 and 320 px, including horizontal overflow checks |
| Production build | Passed | TypeScript checks and Vite bundle |
| Docker | Passed with mocks | Local container verification with persistent test storage |
| Earlier live xKiro CLI regression | 4/4 canonical cases passed | Exact evidence, zero retries or fallbacks, **8.037 s median** across those four cases |

The CLI cases covered the sample, simple café, contradictory café and General logo request. They predate the HTTP routing change. The median describes that run alone. The current HTTP route has offline coverage, and the Docker check used test storage. Neither establishes hosted provider availability or end-to-end latency.

## Local development

Use Node.js 24 with npm, Python 3.14 and uv. Run these PowerShell commands from the repository root on a fresh checkout.

```powershell
npm.cmd --prefix web ci
uv venv api/.venv --python 3.14
uv pip sync api/requirements.txt --python api/.venv/Scripts/python.exe
```

### Offline checks

Leave `BRIEFREADY_LIVE` unset. These checks require no provider credentials. The browser suite builds its own preview and intercepts analysis requests.

```powershell
api/.venv/Scripts/python.exe -m unittest discover -s api/tests -t api -v
npm.cmd --prefix web run build
npm.cmd --prefix web test
```

The backend tests use a temporary local port. Playwright uses installed Edge on Windows or Playwright Chromium elsewhere. It serves the production build on loopback port 4176 and saves screenshots in `web/test-results/`. Set `BR_TEST_PORT` to another free port if needed.

### Server configuration

For local analysis, start with [the complete environment template](.env.example). Create an ignored root `.env` only if one does not already exist. Leave keys blank for offline checks. Restart FastAPI after configuration changes.

```dotenv
BR_PRIMARY_PROVIDER=xkiro
BR_XKIRO_ENABLED=1
XKIRO_MODEL=qwen/qwen3.8-max:free
XKIRO_API_KEY=
GROQ_API_KEY=
GEMINI_API_KEY=
BR_GEMINI_VERIFIED=0
BR_LOCAL_DEV=0
BR_TWO_SLOTS_VERIFIED=0
```

Use only the selected provider's server secret. Keep real keys out of Git, logs, frontend code, `VITE_*` variables, Docker build arguments and build artifacts. Use runtime secret storage on a host.

### Run locally

Start FastAPI in one terminal.

```powershell
api/.venv/Scripts/python.exe -m uvicorn app.main:app --app-dir api --reload
```

Start Vite in a second terminal.

```powershell
npm.cmd --prefix web run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open the [React page](http://127.0.0.1:5173/) and [API docs](http://127.0.0.1:8000/docs). Stop each server with Ctrl+C.

Vite proxies `/api` to FastAPI on port 8000 in development and preview. Health checks and the editor work without a provider call. Obtain approval and check capacity before submitting an analysis.

<details>
<summary><strong>API contract, timeouts and errors</strong></summary>

- `GET /api/health` returns HTTP 200 with `{"status":"ok"}`. It checks the app only.
- `POST /api/analyze` accepts a JSON object such as `{"text":"Design a logo.","mode":"auto"}`. Mode defaults to `auto` and also accepts `website` or `general`. The text must contain a non-whitespace character and fit within 10,000 characters.
- Invalid input returns 422. The server returns 429 for rate limits, 502 for unverifiable analysis after at most one permitted correction, 503 for unavailable service or missing credentials, and 504 for timeouts. Any permitted attempts share a 30-second budget.

The pipeline allows at most two sequential calls, each capped at 14 seconds within the 30-second server deadline. The browser timeout is 35 seconds. The xKiro path attempts one call. Groq corrections remain subject to the same quotas and at least 61 seconds of spacing, which precludes an immediate correction within this deadline. Invalid and incomplete output is discarded. Reservations include the full UTF-8 payload, framing and 768 output tokens. Input is never truncated. A valid request of up to 10,000 characters can still exceed a provider budget.

</details>

<details>
<summary><strong>Provider selection and manual rollback</strong></summary>

| Setting | Approved primary | Manual rollback |
| --- | --- | --- |
| `BR_PRIMARY_PROVIDER` | `xkiro` | `groq` |
| `BR_XKIRO_ENABLED` | `1` | `0` recommended |
| Server secret | `XKIRO_API_KEY` | `GROQ_API_KEY` |
| Model | Set `XKIRO_MODEL=qwen/qwen3.8-max:free` | Pinned to `qwen/qwen3.8-27b` |
| `BR_GEMINI_VERIFIED` | `0` | `0` |

Keep `BR_LOCAL_DEV=0` and `BR_TWO_SLOTS_VERIFIED=0` in production. To roll back, provision the Groq secret, select the rollback column and restart all API workers together. Reverse the change to restore xKiro. Keep the same ledger across changes. Neither path requires the other provider's secret. Missing or unsupported selection, a missing selected credential, an invalid model or an enabled Gemini flag blocks analysis with a sanitized 503. Health checks only verify process availability.

The real `POST /api/analyze` route uses the selected primary for both modes. It never changes providers on quota exhaustion, cooldown, timeout, invalid output or other errors. No browser override, paid substitute or automatic Gemini route is available. The xKiro adapter uses the OpenAI-compatible `https://api.xkiro.com/v1/chat/completions` endpoint and requires the exact free model ID in the response. Only the local evaluation CLI allows explicit comparison requests.

</details>

## Usage safeguards

Every HTTP client, including a loopback proxy, gets at most **three analyses per rolling five minutes, six per rolling day and one active request**. The service allows one active request across all visitors. Local CLI overrides never increase HTTP limits.

| Rolling limit | Calls per day | Tokens per minute | Tokens per day |
| --- | ---: | ---: | ---: |
| xKiro HTTP | 12 | 4,000 | 40,000 |
| Groq | 40 | 4,000 | 80,000 |
| Global across all providers | 50 | — | 100,000 |

These are application ceilings. Upstream capacity may be lower. Reserve before dispatch and retain usage for failures. Honor provider holds and Retry-After. If using the optional spending guard, configure a positive verified maximum cost in micro-USD per dispatch for each selected provider or the server will refuse dispatch.

The [environment template](.env.example) includes `BR_BUDGET_MICRO_USD` and the per-provider maximums. A zero budget disables monetary accounting only. Never clear the ledger or raise limits to finish a test.

## Docker and private Railway preparation

The [Dockerfile](Dockerfile) builds the web bundle with Node.js and copies it into the Python runtime. The [Docker build allowlist](.dockerignore) excludes local secrets and databases. With registry access approved, build from the repository root.

```powershell
docker build --pull -t briefready:staging .
```

**Deployment requires separate approval.** Follow the [Railway runbook](RAILWAY.md) for cost checks, image verification, SSH access, ledger transfer and recovery. Keep the [Phase 6 checklist](PHASE6.md) open.

1. Confirm plan eligibility, credit, storage and network access before provisioning. Stop if costs are unclear. Keep automatic deployments and public domains off. Connecting a source can trigger a build.
2. Use the root [Railway configuration](railway.toml), one service, one replica, one Uvicorn worker and a persistent volume at `/data`. The container defaults to `BR_STAGE_MODE=maintenance` with health checks only.
3. Transfer the authoritative ledger once, after a freeze and explicit approval. Verify integrity, permissions and `BR_LEDGER_PATH=/data/briefready/usage.sqlite3`. Preserve sidecars and history. Never copy a running database.
4. In `preview`, use the private SSH tunnel and [local HTTPS proxy](Caddyfile.staging). Visitors share one loopback quota. Analysis stays blocked. Maintenance and preview require no provider key.
5. Keep `active` gated on fresh capacity checks and explicit approval for one hosted synthetic smoke test. Follow the runbook's no-retry procedure and return to preview. Public access requires a separate decision.

<details>
<summary><strong>Production prerequisites and recovery</strong></summary>

- Use one HTTPS host with a persistent writable volume for the configured ledger and its SQLite sidecars. Local development defaults to the ignored root `.briefready.sqlite3`. Share it across workers on that host. Do not run independent replicas or clear usage during rollback.
- Restrict direct ingress to the trusted proxy. Strip user-supplied forwarding headers at the edge, set the actual client address and restrict Uvicorn's forwarded IP trust to the proxy. Verify distinct visitors and spoofed headers before public use. Unresolved visitors behind one proxy may share a quota.

- Check remaining account and ledger capacity, verify the selected provider notice and secrets, then obtain approval for a live route check. Verify size limits, persistence, signed-out desktop and mobile workflows and overlapping traffic before release.
- Preserve `429` and `Retry-After`. Disable proxy retries, caching and body logging. Test multibyte requests, forwarded headers and storage recovery with mocks.
- On failure, close ingress and roll back the application build while preserving usage. Stop dispatch if storage fails or history disappears. Verify recovery on an isolated copy before reopening.

</details>

<details>
<summary><strong>Local live verification procedures · explicit approval required</strong></summary>

These optional checks consume quota. Check remaining upstream allowance, model access, ledger headroom, cooldowns and estimated reservations before each approved run. Stop if capacity is insufficient. Never run these procedures against a ledger already handed off to staging.

### Browser flow

To verify the real browser flow, leave FastAPI running, stop any existing Vite preview and run the following. This uses the configured provider’s quota for the fictional five-page and seven-page examples, spaced one minute apart for the current account limit. On a 429 response with a retry delay of 1–60 seconds the test waits before clicking Retry once. The app never retries a rate limit automatically.

```powershell
$env:BRIEFREADY_LIVE = '1'
try { npm.cmd --prefix web test } finally { Remove-Item Env:BRIEFREADY_LIVE }
```

### In-process live sample

Set the server key as described above and restart the API after editing the environment file. The following separate check runs the API in-process and sends only the fictional website sample to the configured routing path. It consumes provider quota.

```powershell
Push-Location api
try { .venv/Scripts/python.exe -m tests.live_sample } finally { Pop-Location }
```

Expect page count and logo provider confirmed, design and first draft unclear, and page names and approval missing. The server calculates 2/6 (33.3%). General mode has no score. Evidence uses UTF-16 start and exclusive end offsets. Exact matches establish where words occur. Review the interpretation before relying on the draft.

### Bounded regression rounds

Run the bounded live verification rounds only after explicit approval. Respect 61-second spacing and client limits. Never exceed 10 total outbound calls across both rounds. Stop on the first failure.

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

See the [frozen expectations](api/tests/fixtures.py), [hybrid tests](api/tests/test_hybrid.py) and [evaluation harness](api/tests/evaluate_hybrid.py).

### Local evaluation limits

The adapter omits reasoning effort for the [free model](https://xkiro.com/models/qwen/qwen3.8-max%3Afree). [JSON mode](https://docs.xkiro.com/guides/structured-output/) is advisory. The prompt supplies the schema and the server validates the entire reply before reconciliation. The original evaluation assumed [500,000 shared free tokens per day](https://docs.xkiro.com/models/pricing/), a [midnight UTC reset](https://docs.xkiro.com/api/rate-limits/) and [two concurrent free Qwen calls per account](https://docs.xkiro.com/api/concurrency-limits/). Recheck actual access and limits before use. The application keeps its own stricter ceilings.

For approved local CLI checks only, `BR_LOCAL_DEV=1` permits `BR_LOCAL_CLIENT_DAY=18` and an optional `BR_LOCAL_XKIRO_DAY=16` for loopback. Default xKiro capacity stays at 12. The CLI shares the IPv4 loopback history with the local app. These overrides never raise HTTP limits.

### Controlled comparison after explicit approval

From `api`, `.venv/Scripts/python.exe -m tests.evaluate_hybrid --status` inspects local usage without contacting providers. The round commands use the configured primary. Explicit `--live-case xkiro sample` or `--live-case groq sample` selects one adapter for a synthetic case. xKiro evaluation needs both local development and xKiro enabled. Every live command consumes capacity and requires prior approval.

Pair the same four canonical cases from Round A with the held-out cases `archive` (2/6, May deadline) and `orchard` (2/6, page range and concrete color). Alternate provider order by case. Stop on failure or quota refusal, with no retries or identity changes. Split across windows as necessary. A full comparison needs up to 12 dispatches across both providers.

Report each provider's passed fixtures divided by dispatched cases, coverage out of six and median elapsed milliseconds for jointly passing pairs. Count provider and validation failures separately, exclude denied admissions and mark unrun cases pending. Compare exact evidence offsets, expected decisions, values, question coverage and readiness using the frozen checks. General stays unscored. Keep only sanitized result lines. Mock results do not establish live accuracy or latency.

</details>

## Planned for Round 3

These features are planned and are outside the Round 2 implementation.

| Feature | Intended behavior |
| --- | --- |
| Smart clarification loop | Apply a client's reply to the relevant open decision and show what changed. |
| Scope-risk radar | Flag additions such as online ordering that could change cost or delivery time. |
| Responsibility map | Show who supplies each asset, completes each task and approves the result. |

## Team and AI assistance

**Team Lone Sentinel** · **Debprasanna Bag**, solo developer · **CodeOfDuty Round 2**

Stitch informed the workspace design. AI coding assistance supported implementation and documentation. At runtime, the selected model proposes findings. FastAPI checks the evidence and calculates readiness, and the person preparing the brief decides what to share.
