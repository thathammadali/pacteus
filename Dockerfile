# Pacteus server image: FastAPI backend + the exported web app (same React Native UI as mobile/desktop).
# Build from the repo root:  docker build -t pacteus-server .

# --- 1. Export the shared React Native UI for the web --------------------------------------------
FROM node:22-slim AS web
WORKDIR /repo
ENV EXPO_NO_TELEMETRY=1 CI=1
COPY package.json package-lock.json ./
COPY apps/web/package.json apps/web/
COPY apps/mobile/package.json apps/mobile/
COPY apps/desktop/package.json apps/desktop/
COPY packages/app/package.json packages/app/
COPY packages/api/package.json packages/api/
RUN npm ci --no-audit --no-fund
COPY apps/web apps/web
COPY packages packages
RUN npm run build -w @pacteus/web

# --- 2. Backend + static web ----------------------------------------------------------------------
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv/backend
COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/alembic.ini ./
# Editable install keeps the JSON prompt/schema artifacts next to the code that loads them.
RUN pip install -e .
COPY --from=web /repo/apps/web/dist /srv/web
ENV PACTEUS_WEB_DIR=/srv/web
EXPOSE 18420
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:18420/api/v1/health', timeout=4).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "18420"]
