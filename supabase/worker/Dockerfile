FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MUJOCO_GL=egl PYTHONPATH=/opt/brickshift/workcell OPENBLAS_NUM_THREADS=1
WORKDIR /opt/brickshift
RUN apt-get update && apt-get install -y --no-install-recommends libegl1 libegl-mesa0 libgl1 libgomp1 && rm -rf /var/lib/apt/lists/*
COPY workcell/requirements.txt workcell/requirements.txt
COPY supabase/worker/requirements.txt supabase/worker/requirements.txt
RUN pip install --no-cache-dir -r workcell/requirements.txt -r supabase/worker/requirements.txt
COPY workcell/sim workcell/sim
COPY workcell/scripts workcell/scripts
COPY supabase/worker supabase/worker
RUN python workcell/scripts/fetch_assets.py && useradd --create-home worker
USER worker
CMD ["python", "supabase/worker/recordings.py", "serve"]
