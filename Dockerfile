FROM node:24.20.0-bookworm-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src/*.ts web/src/*.tsx web/src/*.css ./src/
COPY web/public/logo.svg web/public/favicon.svg ./public/
RUN npm run build

FROM python:3.14.10-slim-bookworm
WORKDIR /srv/api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    BR_PRIMARY_PROVIDER=xkiro BR_XKIRO_ENABLED=1 XKIRO_MODEL=qwen/qwen3.8-max:free \
    BR_GEMINI_VERIFIED=0 BR_LOCAL_DEV=0 BR_TWO_SLOTS_VERIFIED=0 \
    BR_LEDGER_PATH=/data/briefready/usage.sqlite3 BR_STAGE_MODE=maintenance
COPY api/requirements.txt ./
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-deps --only-binary=:all: -r requirements.txt && python -m pip check
COPY api/app/*.py ./app/
COPY --from=web /web/dist /srv/web/dist
CMD ["python", "-m", "app.staging"]
