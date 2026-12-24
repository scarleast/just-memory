FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    DATA_DIR="/app/data" \
    TOKENS_FILE="/app/config/tokens.yaml" \
    API_HOST="0.0.0.0" \
    API_PORT="8000"

WORKDIR /app

# Create non-root runtime user (UID/GID 1000 matches standard LXC host user)
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin appuser

# Install dependencies first for better Docker layer caching
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application source and example config, then install the project
COPY src ./src
COPY config/tokens.example.yaml ./config/tokens.example.yaml
RUN uv sync --frozen --no-dev

# Prepare persistent data and config mount directories
RUN mkdir -p /app/data /app/config \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["uvicorn", "personal_memory.api:app", "--host", "0.0.0.0", "--port", "8000"]
