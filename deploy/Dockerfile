# syntax=docker/dockerfile:1.7
# The planning poker, one process (its page, its WebSocket RPC and topics), served behind a reverse proxy under
# PUBLIC_PATH (default /planningpoker, the proxy removing it). Its MongoDB is its own (docker-compose.yml).
#   docker build -f deploy/Dockerfile --secret id=gh_token,env=GH_TOKEN -t planningpoker .
# The framework's wheels come from its private GitHub releases (deploy/releases.lock, a read-only GH_TOKEN); when
# deploy/wheels/*.whl exist (git-ignored: wheels built locally) they are used instead.
FROM python:3.14.7-slim AS base

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=0 UV_PYTHON_INSTALL_DIR=/opt/pythons
# CPython 3.13 beside the server's: only the build's assembly uses it, to compile the browser's wheels (.pyc) for the
# Pyodide the client loads (ycappuccino.build pyc.py: 0.28 embeds 3.13); the server itself runs the image's Python
RUN pip install --no-cache-dir uv && useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
 && uv python install 3.13 && chmod -R a+rX /opt/pythons

# the build stage: the wheels, the venv and, for the build's learn page only, a headless Chromium
FROM base AS builder

WORKDIR /src
COPY . .
RUN --mount=type=secret,id=gh_token \
    if ls deploy/wheels/*.whl >/dev/null 2>&1; then mkdir -p /opt/wheels && cp deploy/wheels/*.whl /opt/wheels/; \
    else GH_TOKEN="$(cat /run/secrets/gh_token)" python3 deploy/fetch_wheels.py deploy/releases.lock /opt/wheels; fi \
 && uv build --wheel --quiet --out-dir /opt/wheels

# every framework wheel given by its file (never looked up on a package index), their third-party requirements from PyPI
RUN uv venv --python "$(command -v python3)" /opt/venv && uv pip install --python /opt/venv/bin/python --no-cache /opt/wheels/*.whl

# a headless Chromium for the build's learn page (ycappuccino-build[learn], conf `client_imports: learn`), in this stage
# only: the image keeps its result in /opt/cache, keyed by what it depends on, so a start reads it
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && uv pip install --python /opt/venv/bin/python --no-cache playwright \
 && /opt/venv/bin/playwright install --with-deps --only-shell chromium

# the process' root: its configuration; a first assembly checks the composition (--strict) and fills the cache at build time
RUN mkdir -p /srv/app/data && cp -r deploy/conf /srv/app/conf \
 && cd /srv/app && /opt/venv/bin/python -m ycappuccino.build assemble --source wheels --wheels /opt/wheels --strict --no-sources \
      --host conf/application.yml --cache /opt/cache \
 && rm -rf /src /srv/app/build && chown -R app:app /srv/app \
 && uv pip uninstall --python /opt/venv/bin/python playwright greenlet

# the image: the base, the venv (no browser), the wheels, the filled cache and the process' root
FROM base
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/wheels /opt/wheels
COPY --from=builder /opt/cache /opt/cache
COPY --from=builder --chown=app:app /srv/app /srv/app
USER app
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /srv/app
EXPOSE 8080
CMD ["python", "-m", "ycappuccino.build", "run", "--source", "wheels", "--wheels", "/opt/wheels", \
     "--no-sources", "--host", "conf/application.yml", "--cache", "/opt/cache"]
