# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml README.md ./
COPY src ./src

RUN uv sync --no-dev --no-editable


FROM python:3.12-slim AS runtime

RUN groupadd --system pocketdesk && useradd --system --gid pocketdesk --create-home pocketdesk

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SNAPSHOT_DIR=/app/snapshots

COPY --from=builder --chown=pocketdesk:pocketdesk /app/.venv /app/.venv
COPY --chown=pocketdesk:pocketdesk src ./src
RUN mkdir -p /app/snapshots && chown -R pocketdesk:pocketdesk /app/snapshots

USER pocketdesk
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "pocket_desk.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
