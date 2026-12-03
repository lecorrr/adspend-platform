ARG PYTHON_IMAGE=python:3.13-slim-trixie

FROM ghcr.io/astral-sh/uv:0.13.10 AS uv

FROM ${PYTHON_IMAGE} AS build
# The extras to install, separated by spaces; EXTRAS= leaves them all out. The fake platforms are
# for local stacks and demos. The Cloud Run image adds the Google Cloud adapters and dbt:
#   docker build --build-arg EXTRAS="fakeads gcp transform-bigquery" .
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

FROM ${PYTHON_IMAGE}
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown 10001:10001 /data
COPY --from=build /app/.venv /app/.venv
COPY config/accounts.synthetic.toml config/budgets.synthetic.csv /app/config/
# The dbt project for `adspend daily`. It stays read-only: dbt writes its artifacts under /tmp.
COPY transform /app/transform
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ADSPEND_ACCOUNTS_FILE=/app/config/accounts.synthetic.toml \
    ADSPEND_BUDGETS_FILE=/app/config/budgets.synthetic.csv \
    ADSPEND_DATA_DIR=/data \
    ADSPEND_TRANSFORM_DIR=/app/transform \
    DBT_TARGET_PATH=/tmp/dbt/target \
    DBT_LOG_PATH=/tmp/dbt/logs \
    DBT_USE_COLORS=false
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["adspend"]
CMD ["--help"]
