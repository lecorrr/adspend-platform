# Base images by digest, so a release builds on what was tested; Dependabot proposes newer ones
# weekly (.github/dependabot.yml).
FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
# The extras to install, separated by spaces; EXTRAS= leaves them all out. The fake platforms are
# for local stacks and demos. The Cloud Run job adds the Google Cloud adapters and dbt, the app
# its own extra:
#   docker build --build-arg EXTRAS="fakeads gcp transform-bigquery" .
#   docker build --target web --build-arg EXTRAS=web .
ARG EXTRAS=fakeads
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEFAULT_GROUPS=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so a source change does not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    set -- && for extra in $EXTRAS; do set -- "$@" --extra "$extra"; done \
    && uv sync --locked --no-install-project "$@"
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    set -- && for extra in $EXTRAS; do set -- "$@" --extra "$extra"; done \
    && uv sync --locked --no-editable "$@"

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

# The app, served by gunicorn on $PORT; Cloud Run sets it, and gunicorn binds 0.0.0.0 to it.
FROM runtime AS web
COPY --from=build /app/.venv /app/.venv
# For `adspend-web seed_demo`: the clients and budgets the fake platforms know.
COPY config/accounts.synthetic.toml config/budgets.synthetic.csv /app/config/
ENV DJANGO_SETTINGS_MODULE=adspend.web.settings \
    ADSPEND_WEB_STATIC_ROOT=/app/static \
    PORT=8080
# The static files with hashed names, collected once here; the settings need values to load,
# and none of these is used again.
RUN ADSPEND_WEB_SECRET_KEY=collectstatic-only-collectstatic-only-collectstatic-only \
    ADSPEND_WEB_DATABASE_URL=postgresql://build@localhost/unused \
    adspend-web collectstatic --no-input --verbosity 0
USER 10001:10001
EXPOSE 8080
# Cloud Run's front end is the only peer, so its X-Forwarded-Proto is trusted. No control socket:
# nothing manages gunicorn from inside the container, and its home directory is read-only.
CMD ["gunicorn", "adspend.web.wsgi", "--workers", "2", "--threads", "4", "--timeout", "55", \
     "--access-logfile", "-", "--forwarded-allow-ips", "*", "--no-control-socket"]

# The daily job, and the fake platforms for local stacks. Last, so a plain build makes it.
FROM runtime AS job
RUN mkdir /data && chown 10001:10001 /data
COPY --from=build /app/.venv /app/.venv
COPY config/accounts.synthetic.toml config/budgets.synthetic.csv /app/config/
# The dbt project for `adspend daily`. It stays read-only: dbt writes its artifacts under /tmp.
COPY transform /app/transform
ENV ADSPEND_ACCOUNTS_FILE=/app/config/accounts.synthetic.toml \
    ADSPEND_BUDGETS_FILE=/app/config/budgets.synthetic.csv \
    ADSPEND_DATA_DIR=/data \
    ADSPEND_TRANSFORM_DIR=/app/transform \
    DBT_TARGET_PATH=/tmp/dbt/target \
    DBT_LOG_PATH=/tmp/dbt/logs \
    DBT_USE_COLORS=false
USER 10001:10001
ENTRYPOINT ["adspend"]
CMD ["--help"]
