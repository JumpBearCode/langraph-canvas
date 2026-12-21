# One platform image for everything: the web app, the batch job and the graph API
# differ only in the command they start with.
#   web   : uvicorn lgc.web:app   --host 0.0.0.0 --port 8000   (default)
#   job   : python -m lgc.runner
#   api   : uvicorn lgc.serve:app --host 0.0.0.0 --port 8000
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.7.19 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# Dependencies first so this layer is reused until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY samples ./samples
RUN uv sync --frozen --no-dev

# An empty index so the job and API start cleanly before the first Deploy.
RUN useradd --create-home app && mkdir -p /app/graphs && echo "[]" > /app/graphs/index.json && chown -R app /app
USER app
EXPOSE 8000
CMD ["uvicorn", "lgc.web:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
