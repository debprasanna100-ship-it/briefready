# BriefReady on Railway — private staging

Prepared for review only. No live test or deployment is authorized. Keep the [Phase 6 checklist](PHASE6.md) open. This path uses one Railway container, one Uvicorn worker and one volume. An operator's browser connects to an HTTPS origin on their own computer through a Railway SSH tunnel. There is no internet-facing Railway domain or second hosted service.

## 1. Check eligibility before provisioning

1. Sign in to [Railway](https://railway.com/dashboard). Open the intended workspace's Plans, Usage and billing pages. Record the actual plan, remaining included credit, reset date, estimated total including existing workloads, and unused project, service and volume slots. Check permission to use SSH, SFTP, port forwarding and outbound HTTPS to the selected provider. A limited trial can restrict outbound networking. Stop if anything is unclear or chargeable. Do not upgrade or enter payment details.
2. [Railway pricing](https://docs.railway.com/pricing) and the [Free plan](https://docs.railway.com/pricing/free-plan) describe a $0 plan with $5 monthly resource credit, one project, up to three services, 512 MB class memory and one 0.5 GB volume. Trial credit is a separate one-time grant. Confirm the dashboard terms. [Volume storage](https://docs.railway.com/volumes) at $0.15/GB-month would cost $0.075 for 0.5 GB used for a full month before credits. CPU, RAM and egress also draw credit. Free services can sleep or stop when credit runs out. Verify private SSH wake-up before relying on it. Hobby starts at $5/month and can incur overages. No paid plan is assumed.
3. Obtain separate permission for a private Git push and staging deployment. This checkout had no Git remote. Review all intended changes, including new backend modules and the favicon. Exclude secrets, local databases, artifacts and backups from the entire repository history. Create a private GitHub repository only after approval and grant the Railway GitHub app access to that repository alone. Use an isolated staging branch with a reviewed commit. No source upload from a dirty directory.

## 2. Build and provision after approval

1. From a clean checkout, run the offline checks in README with BRIEFREADY_LIVE unset. With Docker running and registry access approved, run `docker build --pull -t briefready:staging .` at repository root. Check that the exact Node and Python tags resolve, package locks install, pip check passes and the final filesystem contains only the application, runtime dependencies and compiled assets. Record the resolved base image digests and final image ID. Patch tags are version pins, not immutable digests. Stop on registry or dependency failure. Never pass credentials as build arguments.
2. In an isolated, private Railway project, create an empty service in a staging environment. Use one region and one replica. Leave public domains, TCP proxies, PR environments and automatic deployments off. Do not attach any other service. Add a volume from the canvas, select this service and mount at **/data**. Confirm the mount path variable Railway supplies. Never initialize storage during build or pre-deploy.
3. Set the non-secret runtime settings below in Service → Variables or verify the Docker defaults. Leave PORT to Railway. No provider secret is needed in maintenance or preview.

```dotenv
BR_STAGE_MODE=maintenance
BR_LEDGER_PATH=/data/briefready/usage.sqlite3
BR_PRIMARY_PROVIDER=xkiro
BR_XKIRO_ENABLED=1
XKIRO_MODEL=qwen/qwen3.8-max:free
BR_GEMINI_VERIFIED=0
BR_LOCAL_DEV=0
BR_TWO_SLOTS_VERIFIED=0
```

4. Connect the private branch as source last. Use repository root, Dockerfile and railway.toml with no custom start command. Check [automatic deployment settings](https://docs.railway.com/deployments/github-autodeploys) before connecting because this can trigger a build. Deploy only maintenance. Inspect deployment details for one replica, one volume, one worker and [GET /api/health](https://docs.railway.com/deployments/healthchecks) returning 200. This is a process probe. The service starts as root to prepare the dedicated directory and drops to UID/GID 10001 before listening. Verify permissions and the actual mount. If detection fails, stop and investigate.
5. Register an operator SSH public key with Railway. Verify the SSH host key against a trusted source. Copy **Service Instance ID** from the command palette, distinct from Service ID. Use a recent OpenSSH client with SFTP support. See [Railway SSH and forwarding](https://docs.railway.com/cli/ssh). Check the port with `ssh INSTANCE_ID@ssh.railway.com 'printenv PORT'`. Never dump all environment variables.

## 3. Transfer ownership once

1. Schedule downtime. Freeze deployments. Stop and disable every local API process, scheduled runner and provider CLI using this ledger. Wait for in-flight work to finish. Secure the old credentials against local use. Keep the original ledger and its sidecars intact, offline and protected. Ensure there is only one authoritative writer throughout. Do not copy a running database or reset it.
2. Choose a new file in a private encrypted folder outside Git, with owner-only permissions. From the repository root run the following PowerShell commands only after transfer approval. The helper opens the source read-only, refuses active admissions or an existing destination, uses SQLite backup and compares all four tables including salt and hold timestamps. Stop if any check fails. Keep the printed SHA-256 privately.

```powershell
$copy = 'D:\PrivateTransfer\usage.sqlite3'  # replace with a fresh, protected path
api/.venv/Scripts/python.exe -B api/snapshot_ledger.py $copy
```

3. Inspect the mounted directory in the maintenance container with SSH. It must be empty. Stop if an existing ledger, journal, partial transfer or unexpected permissions are present. Reserve a new transfer directory with `mkdir -m 700 /data/incoming` in that shell. Verify the operator shell can set ownership. From the local machine run `scp "$copy" INSTANCE_ID@ssh.railway.com:/data/incoming/usage.sqlite3`. Use neither Git nor environment variables for database contents.
4. In the maintenance SSH shell run the checks below one at a time. Compare the digest with the local value before continuing. Stop on any mismatch. The hard link publishes the file atomically without overwriting another ledger. Both paths are on the same volume and reference the same inode. The unlink removes only the temporary name after successful linking.

```sh
cd /data/incoming
sha256sum usage.sqlite3
python -c 'import sqlite3; db=sqlite3.connect("file:usage.sqlite3?mode=ro", uri=True); print(db.execute("PRAGMA integrity_check").fetchall())'
# Require exactly [('ok',)] and the matching digest above.
chmod 600 usage.sqlite3
chown 10001:10001 usage.sqlite3
ln usage.sqlite3 /data/briefready/usage.sqlite3 && unlink usage.sqlite3
```

5. Switch to **preview** and redeploy on the same volume. Startup checks the existing schema, salt, SQLite integrity and write lock. A missing or invalid file blocks startup. Check usage totals, holds and digest before and after a restart with dispatch still disabled. Verify the same file and sidecars are retained. Keep the original host offline. Retain encrypted backups subject to the owner's retention policy. For rollback, return to maintenance and restore code against the **current** volume. A move back to another host requires the same frozen transfer in reverse using the latest history. Never reactivate the old snapshot after new dispatches.

## 4. Private HTTPS review

1. On the operator computer, replace PORT with the numeric Railway port and INSTANCE_ID with the service instance ID. Keep the tunnel running.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:PORT INSTANCE_ID@ssh.railway.com
```

2. Use an approved local [Caddy](https://caddyserver.com/docs/quick-starts/reverse-proxy) installation and run `caddy run --config Caddyfile.staging --adapter caddyfile` from the repository root. Review and approve local CA trust separately if needed. Never bypass certificate warnings. Only loopback listeners should exist. Open **https://localhost:8443/**. TLS terminates locally and SSH encrypts the remote hop. Preview serves the real UI and refuses all POSTs. Verify a valid certificate, production assets, no public domain, and no exposure of credentials, docs or database files. Close the tunnel and Caddy when finished.
3. [Railway's edge headers](https://docs.railway.com/networking/public-networking/specs-and-limits) describe X-Real-IP and X-Forwarded-Proto. The private tunnel bypasses that edge. Uvicorn proxy parsing is off. Only the real loopback peer can reach the workspace, and forwarded headers cannot set identity. Every tunnel user shares the migrated 127.0.0.1 visitor history, including prior local use. HTTP caps remain 3/5 minutes, 6/day, one active and one global slot. xKiro stays at 12/day, 4,000 tokens/minute and 40,000/day, with at least 61 seconds spacing. Global caps remain 50 calls and 100,000 tokens/day. Preserve tighter limits and upstream holds. Distinct public visitors remain unverified. Never enable wildcard trust. A future public release needs separately reviewed ingress, authenticated proxy provenance, header replacement and spoof-resistance tests.

## 5. Stop before enabling live analysis

Keep preview until the owner approves one hosted smoke test and actual provider capacity, free model access, cooldown, global limits and shared visitor headroom have been rechecked. Only then set XKIRO_API_KEY as a sealed server-side service variable, set BR_STAGE_MODE=active and redeploy. Never put credentials in VITE_ variables, Docker ARG, source, logs or local client settings. No Gemini key. Manual rollback requires separate approval, GROQ_API_KEY, BR_PRIMARY_PROVIDER=groq and BR_XKIRO_ENABLED=0 with the same ledger. No automatic fallback.

For the approved test use Try Sample with Auto-detect, then Analyze Request exactly once. Record sanitized timing, route, verified model, one attempt, 2/6 (33.3%), all statuses, exact UTF-16 evidence, questions, draft, checklist and quota delta. No retry or comparison call. Return to preview after the test and preserve storage. Do not publish. Review all remaining Phase 6 gates separately.
