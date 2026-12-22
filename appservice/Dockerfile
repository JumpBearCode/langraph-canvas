# App Service image: the canvas and the control plane.
#   docker build -f appservice/Dockerfile -t lgc-web .        (from the repository root)
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.7.19 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# Dependencies first so this layer is reused until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY shared ./shared
COPY graph ./graph
COPY appservice ./appservice

RUN useradd --create-home app && chown -R app /app
USER app
EXPOSE 8000
CMD ["uvicorn", "appservice.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
