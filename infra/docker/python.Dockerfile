# Targets: api, agent, worker, trainer (the worker plus PyTorch), connector. All run as an unprivileged user with a read-only root filesystem.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/packages:/app/apps/api:/app/apps/worker
RUN groupadd --gid 10001 luna && useradd --uid 10001 --gid luna --no-create-home --shell /usr/sbin/nologin luna
WORKDIR /app

FROM base AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
# Compiled bytecode matters here: the running filesystem is read-only and every stage starts a new process.
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
COPY pyproject.toml uv.lock ./

FROM build AS api-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --group api

FROM build AS connector-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --group connector

FROM build AS agent-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --group agent

FROM build AS worker-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --group worker
# The second runtime checks the portable ONNX copy. It holds only what requirements-onnx.txt pins, at the locked versions.
RUN --mount=type=cache,target=/root/.cache/uv uv venv /opt/score-venv && \
    uv pip install --python /opt/score-venv/bin/python \
      $(/opt/venv/bin/python -c "from importlib.metadata import version as v; print(*(f'{n}=={v(n)}' for n in ('numpy', 'onnxruntime')))")

# PyTorch, CPU build, goes into the trainer only: it is by far the largest package and nothing else needs it.
FROM build AS trainer-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --group worker --group deep

# The sentence model behind Luna's memory. A fixed revision, refused unless its checksums match.
FROM base AS embedder
COPY scripts/fetch_embedder.py scripts/
COPY packages/luna_models/embedder.json packages/luna_models/
RUN python scripts/fetch_embedder.py /opt/embedder
# Its license asks for a copy of the text; this package brings the same one.
COPY --from=worker-deps /opt/venv/lib/python3.12/site-packages/google_adk-2.17.1.dist-info/licenses/LICENSE /opt/embedder/LICENSE

FROM base AS api
COPY --from=api-deps /opt/venv /opt/venv
COPY packages packages
COPY apps/api apps/api
COPY db db
RUN PYTHONDONTWRITEBYTECODE= python -m compileall -q packages apps
ENV PATH=/opt/venv/bin:$PATH
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]
CMD ["uvicorn", "luna_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-server-header", "--timeout-graceful-shutdown", "5"]

FROM base AS connector
COPY --from=connector-deps /opt/venv /opt/venv
COPY packages packages
COPY apps/worker apps/worker
RUN PYTHONDONTWRITEBYTECODE= python -m compileall -q packages apps
ENV PATH=/opt/venv/bin:$PATH
USER 10001
HEALTHCHECK NONE
CMD ["python", "-m", "luna_worker.main"]

FROM base AS agent
COPY --from=agent-deps /opt/venv /opt/venv
COPY packages packages
RUN PYTHONDONTWRITEBYTECODE= python -m compileall -q packages
ENV PATH=/opt/venv/bin:$PATH
USER 10001
# Opens no port. Its heartbeat row is shown on the System page.
HEALTHCHECK NONE
CMD ["python", "-m", "luna_assistant.service"]

FROM base AS jobs
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY --from=worker-deps /opt/score-venv /opt/score-venv
COPY --from=embedder /opt/embedder /opt/embedder
COPY packages packages
COPY apps/worker apps/worker
RUN PYTHONDONTWRITEBYTECODE= python -m compileall -q packages apps
ENV PATH=/opt/venv/bin:$PATH LUNA_SCORE_PYTHON=/opt/score-venv/bin/python
# ONNX Runtime's official builds send usage reports to their maker unless this is set before they load
ENV ORT_DISABLE_TELEMETRY=1
USER 10001
# Workers open no port. Their liveness is the heartbeat row shown on the System page.
HEALTHCHECK NONE
CMD ["python", "-m", "luna_worker.main"]

FROM jobs AS trainer
COPY --from=trainer-deps /opt/venv /opt/venv

FROM jobs AS worker
COPY --from=worker-deps /opt/venv /opt/venv
