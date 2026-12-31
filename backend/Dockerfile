# syntax=docker/dockerfile:1.7
ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------- build
FROM python:${PYTHON_VERSION}-slim-bookworm AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
# Optional extra CA (corporate / egress proxies): docker build --secret id=extra_ca,src=ca.crt
RUN --mount=type=secret,id=extra_ca,required=false --mount=type=cache,target=/root/.cache/pip \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    pip install "uv==0.11.32"
WORKDIR /src
COPY pyproject.toml uv.lock ./
# Without the dev group. The lab group (numpy, scipy, pyarrow) stays in, for the lab-worker service and
# the API's /research routes: one image for both, at the price of about 400 MB on disk (130 MB to pull).
RUN --mount=type=secret,id=extra_ca,required=false --mount=type=cache,target=/root/.cache/uv \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --no-install-project
COPY argus ./argus
# --no-cache: uv keys local-project wheels on pyproject metadata, not sources, so a cached
# build would ship stale code.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --no-editable --no-cache

# ---------------------------------------------------------------- runtime
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime
LABEL org.opencontainers.image.title="argus-council-api" \
      org.opencontainers.image.source="https://github.com/lordprime/Argus-Council" \
      org.opencontainers.image.licenses="MIT"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ARGUS_ENV=production \
    ARGUS_LOG_JSON=true \
    FORWARDED_ALLOW_IPS=127.0.0.1

# Upstream rebuilds the slim base for CVEs, but often days after Debian ships the fix, so pull in
# pending security updates here (the web image does the same with `apk upgrade`). Nothing new is
# installed. PID 1 init comes from the runtime (`init: true` in compose).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 argus \
 && useradd --system --uid 10001 --gid argus --home-dir /app --shell /usr/sbin/nologin argus

WORKDIR /app
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root alembic.ini uv.lock ./
COPY --chown=root:root alembic ./alembic
COPY --chown=root:root --chmod=0755 docker/entrypoint.sh /usr/local/bin/argus-entrypoint
# /run/argus-sandbox seeds the shared volume for the sandbox Unix socket. Root-owned 0755: the
# sandbox server (root) creates the socket, the API (argus) connects, sandboxed uids cannot replace it.
# /run/argus-runner (CLI agents) is shared with the runner image's own user: sticky and writable so
# whichever container seeds the volume first, the runner can create its token-protected socket.
# /run/argus-browser (live browser) likewise, for the browser image's own user.
RUN mkdir -p /data /run/argus-sandbox /run/argus-runner /run/argus-browser && chown argus:argus /data \
 && chmod 0755 /run/argus-sandbox && chmod 1777 /run/argus-runner /run/argus-browser

# What the Lab records with every result (argus.research.provenance): the commit, and the lock above.
# scripts/build.sh and the release workflow pass it. By hand:
# docker build --build-arg ARGUS_COMMIT="$(git describe --always --abbrev=40 --match= --dirty)"
ARG ARGUS_COMMIT=""
RUN printf '%s' "$ARGUS_COMMIT" > /app/COMMIT

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["argus-entrypoint"]
CMD ["uvicorn", "argus.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header", "--timeout-graceful-shutdown", "10"]
