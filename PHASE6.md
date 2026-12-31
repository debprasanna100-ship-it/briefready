# Phase 6 deployment checklist

**Pending review.** No release or live verification is authorized by this checklist. Record the reviewer, build identifier, host, test time and outcomes without secrets or client content.

For private Railway staging, follow [the single-service runbook](RAILWAY.md). The SSH tunnel deliberately shares one loopback quota. Public proxy trust and separate visitor verification remain open gates.

## Before releasing a build

- [ ] Review the complete worktree, including untracked backend modules. Run the offline backend suite and the mocked Playwright workspace suite with live mode disabled. Type-check, build and scan source and dist for secrets. Keep the prior application build available for rollback.
- [ ] Confirm actual upstream availability, remaining free allowance, rolling ledger headroom, cooldowns and estimated token reservations before requesting approval for any provider call. Follow the existing README gates for bounded local evaluation rounds A and B. Stop if the remaining capacity cannot cover a round within public limits. Wait for capacity and explicit approval. Never reset usage, increase allowances, switch to paid models or enable development overrides to complete verification.
- [ ] Obtain explicit deployment approval separately. Keep ingress restricted during host checks until the final release decision.

## One HTTPS origin

- [ ] Configure DNS, certificate renewal and HTTP redirection. Serve only the contents of web/dist as static assets. Route /api/ to FastAPI on loopback or a private socket before applying SPA fallback. Deny public access to the backend port, repository, dotfiles, database, logs and backups.
- [ ] Discard incoming Forwarded and X-Forwarded-* headers at the edge. Set X-Forwarded-For from the verified client address and X-Forwarded-Proto to https. Restrict Uvicorn forwarded-allow-ips to the actual proxy address. Never trust a wildcard. Confirm that two visitors stay distinct and a forged header cannot change the recorded visitor. Use synthetic traffic with the provider mocked.
- [ ] Disable caching and automatic retries of analysis requests. Preserve 429 and Retry-After. Allow a full 10,000-character JSON request including multibyte input and escapes. Allow the 30-second server deadline to complete within the existing 35-second browser timeout. Disable request and response body logging.

## Persistence and secrets

- [ ] Provision a durable local filesystem with SQLite locking and a writable directory for the service user. Confirm the resolved path in api/app/limits.py uses BR_LEDGER_PATH on the mounted volume (/data/briefready/usage.sqlite3 on Railway) with room for journal or WAL sidecars. Keep it outside the web root and shared by all workers on this single host. Avoid ephemeral release directories, single-file mounts and independent replicas.
- [ ] Use SQLite-consistent backups with restricted access. Test recovery on an isolated copy. Verify usage, holds and reservations survive a restart and code rollback using a mock transport. Keep the current ledger through rollback. Halt dispatch on storage failure or unexpected loss of history.
- [ ] Inject credentials only into the server runtime secret store. Exclude local .env, VITE_* secrets, credentials in build args, source maps, telemetry and logs. Confirm the reviewed xKiro primary, enabled flag and free model in .env.example. Keep Gemini and two-slot verification disabled and BR_LOCAL_DEV=0. No automatic provider failover. Retain existing spending guards.

## Public limits and release decision

- [ ] Check rolling limits against the reviewed server configuration. Each visitor gets at most 3 analyses per 5 minutes, 6 per day and one active request. Keep one service-wide active request. Preserve provider spacing, holds, reservation accounting and lower configured or upstream limits.

| Scope | Calls/day | Tokens/minute | Tokens/day |
| --- | ---: | ---: | ---: |
| xKiro HTTP | 12 | 4,000 | 40,000 |
| Groq (inactive) | 40 | 4,000 | 80,000 |
| Global | 50 | — | 100,000 |

- [ ] Verify HTTPS, static assets and GET /api/health. With mocked providers, check signed-out desktop, tablet and mobile flows, size boundaries, overlapping traffic, redacted error responses, 429 behavior, deadline handling and persistence. Health alone does not establish provider availability.
- [ ] **Hosted live verification remains blocked** until actual provider and ledger capacity are confirmed again and the owner explicitly approves the host, synthetic cases and call budget. Respect all limits and stop on failure or exhausted capacity. Never retry automatically. Record sanitized outcomes, review them and obtain approval before opening public access.
- [ ] If a gate fails, close ingress, retain usage history and roll back the application build. Recheck health, proxy trust, storage and limits before seeking a new release decision.
