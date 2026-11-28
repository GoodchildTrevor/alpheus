# Images of Alpheus. Build from the repository root:
#   docker compose build
# Targets:
#   app - Python backend; runs as the API (uvicorn) and as the collector (alpheus.cli collect).
#   web - Caddy with the built frontend; serves the static files, sends /api to the API,
#         holds the HTTPS certificate and the site password.

# --- Frontend build: static files only, no Node process at run time ----------------------
FROM node:22-slim AS frontend
WORKDIR /src
# The sources come before the install: its "nuxt prepare" step needs them.
COPY frontend/ ./
RUN npm ci && npx nuxt generate

# --- Web: Caddy + frontend ---------------------------------------------------------------
FROM caddy:2-alpine AS web
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=frontend /src/.output/public /srv

# --- App: backend ------------------------------------------------------------------------
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY backend/requirements.lock ./
RUN pip install -r requirements.lock && pip check
COPY backend/alpheus ./alpheus
# All state lives in /data (a Docker volume): the database, media and the Telegram session.
# The folder is created here with its owner, so a new volume gets the same owner.
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin alpheus \
    && mkdir -p /data/media \
    && chown -R alpheus:alpheus /data
ENV ALPHEUS_DATABASE_URL=sqlite:////data/alpheus.db \
    ALPHEUS_TELEGRAM_SESSION=/data/telegram.session \
    ALPHEUS_MEDIA_DIR=/data/media
USER alpheus
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "alpheus.api.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000"]
