# XandPedia: the image holds ONLY the app. Data (dumps + indexes) is mounted at /data (read-only for serving).
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 XP_DATA=/data XP_CACHE_MB=128
WORKDIR /srv
# 7-Zip: the Stack Exchange data dumps are .7z (only used by the updater, not by the reader)
RUN apt-get update && apt-get install -y --no-install-recommends p7zip-full && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/xandpedia /srv/xandpedia
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=2)" || exit 1
# Runs as root on purpose: exFAT mounts have no real Unix permissions and the mount is read-only anyway.
CMD ["python", "-m", "uvicorn", "xandpedia.server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]
