FROM docker.io/library/python:3.13-slim

RUN python -m pip install --no-cache-dir uv==0.12.19

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    APP_HOST=0.0.0.0

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache

COPY config.example.yaml ./config.yaml
COPY deploy/gunicorn.conf.py deploy/run_gunicorn.sh ./deploy/
COPY src ./src

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin redstinger \
    && mkdir -p /app/runtime \
    && chown redstinger:redstinger /app/runtime
USER redstinger

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-m", "health_check.probe"]

CMD ["sh", "/app/deploy/run_gunicorn.sh"]
