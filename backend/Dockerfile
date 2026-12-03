FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/huggingface

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/requirements.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r /app/requirements.txt

COPY backend/ /app/

EXPOSE 8000

# Uvicorn listens on all interfaces inside the container.
# docker-compose publishes it only on 127.0.0.1 of the host.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
