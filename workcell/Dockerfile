FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libegl1 libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-web.txt ./
RUN pip install --no-cache-dir -r requirements-web.txt
COPY scripts/ scripts/
COPY sim/ sim/
COPY supabase/migrations/20261210120000_brickshift_pipeline.sql supabase/migrations/
COPY web/ web/
RUN python scripts/fetch_assets.py && python -m scripts.tutorial && useradd --create-home --uid 10001 player
USER player
EXPOSE 8000
CMD ["sh","-c","exec uvicorn sim.asgi:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --no-access-log --ws-max-size 4096"]
