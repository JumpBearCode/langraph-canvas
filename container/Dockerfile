# Container Apps image: the runtime. It contains no graphs; they are loaded
# from Postgres + Blob Storage when they are run.
#   docker build -f container/Dockerfile -t lgc-runtime .     (from the repository root)
#
#   API (Container App, default)  : uvicorn container.api:app --host 0.0.0.0 --port 8000
#   batch (Container Apps job)    : python -m container.batch
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.7.19 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# Dependencies first so this layer is reused until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY shared ./shared
COPY graph ./graph
COPY container ./container

RUN useradd --create-home app && chown -R app /app
USER app
EXPOSE 8000
CMD ["uvicorn", "container.api:app", "--host", "0.0.0.0", "--port", "8000"]
