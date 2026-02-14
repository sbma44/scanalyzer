# ── Build stage ────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS builder

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /build

COPY pyproject.toml .
COPY src/ src/

# Install into a local venv so we can copy it cleanly into the runtime image
RUN uv venv /build/.venv && \
    uv pip install --python /build/.venv/bin/python --no-cache -e .

# ── Runtime stage ──────────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

# Fonts needed by PyMuPDF for certain PDFs
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Copy the pre-built venv
COPY --from=builder /build/.venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Data volumes — mount these from the host
VOLUME ["/data/input", "/data/output", "/data/errors"]

# Environment defaults (override at runtime with -e or --env-file)
ENV INPUT_FOLDER=/data/input \
    OUTPUT_FOLDER=/data/output \
    ERROR_FOLDER=/data/errors \
    DB_PATH=/data/scanalyzer.db \
    LOG_LEVEL=INFO \
    POLL_INTERVAL_SECONDS=60 \
    MAX_RETRIES=3 \
    RETRY_BACKOFF_SECONDS=60 \
    LLM_PROVIDER=anthropic \
    ANTHROPIC_MODEL=claude-haiku-4-5-20250929 \
    OPENAI_MODEL=gpt-4o-mini \
    GOOGLE_MODEL=gemini-1.5-flash \
    LLM_MAX_IMAGE_PAGES=3 \
    FILE_HANDLING_MODE=copy \
    DELETE_AFTER_DAYS=30

WORKDIR /app
COPY src/ src/
COPY pyproject.toml .

CMD ["python", "-m", "scanalyzer.main"]
