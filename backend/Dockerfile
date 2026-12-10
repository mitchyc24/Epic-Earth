FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY epic_earth ./epic_earth
RUN pip install --no-cache-dir ".[s3,postgres]"

RUN useradd --create-home --uid 1000 app && mkdir -p /data && chown app /data
USER app

ENV DATA_DIR=/data \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000

CMD ["python", "-m", "epic_earth", "serve", "--host", "0.0.0.0", "--port", "8000"]
