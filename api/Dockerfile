# ClassCoder API. Build context: the api/ folder.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    FASTEMBED_CACHE_PATH=/opt/fastembed \
    DATA_DIR=/data \
    EMBEDDER=fastembed

WORKDIR /app

# Dependencies first, so code changes do not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra embeddings

# Download the local embedding model at build time, so the server needs no internet for it.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"
# From here on the model is only read from the cache.
ENV HF_HUB_OFFLINE=1

COPY alembic.ini entrypoint.sh ./
COPY alembic ./alembic
COPY app ./app

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin classcoder \
    && mkdir -p /data \
    && chown -R classcoder:classcoder /data /opt/fastembed \
    && sed -i 's/\r$//' entrypoint.sh \
    && chmod 0755 entrypoint.sh

USER classcoder
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]
