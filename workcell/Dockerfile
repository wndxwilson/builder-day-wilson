FROM node:22-bookworm-slim AS node
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1
WORKDIR /app
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-web.txt && useradd --create-home --uid 10001 player
COPY sim/asgi.py sim/media.py sim/recording.py sim/storage.py sim/store.py sim/
COPY scripts/replay.mjs scripts/
COPY supabase/migrations/*_brickshift_*.sql supabase/migrations/
COPY web/ web/
USER player
EXPOSE 8000
CMD ["sh","-c","exec uvicorn sim.asgi:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --no-access-log"]
