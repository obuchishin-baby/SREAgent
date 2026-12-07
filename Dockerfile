ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE} AS snapshots
WORKDIR /app
COPY scripts/build_dev_snapshots.py scripts/
COPY data/dev/manifest.json data/dev/
RUN python scripts/build_dev_snapshots.py --output /tmp/dev-snapshots

FROM ${PYTHON_IMAGE} AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM ${PYTHON_IMAGE}
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
COPY --from=builder /app/.venv/ /app/.venv/
COPY --from=snapshots /tmp/dev-snapshots/observations/ /app/observations/
# RunStore locates migrations relative to the source tree.
COPY src/sre_agent/ /app/src/sre_agent/
COPY migrations/*.sql /app/migrations/
COPY knowledge/ /app/knowledge/
COPY evaluation/public/run_manifest.json evaluation/public/ablation_manifest.json /app/frozen/
COPY evaluation/public/run_manifest_v2.json evaluation/public/ablation_manifest_v2.json /app/frozen/
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "sre_agent.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
