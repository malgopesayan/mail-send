FROM python:3.11-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CHROME_BIN=/usr/bin/chromium CHROMEDRIVER_PATH=/usr/bin/chromedriver \
    NAUKRI_WEB_RUN_ENABLED=true TZ=Asia/Kolkata
RUN apt-get update && apt-get install -y --no-install-recommends chromium chromium-driver chromium-sandbox ca-certificates fonts-liberation tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./requirements.txt
COPY naukri_bot/requirements.txt ./naukri_bot/requirements.txt
RUN pip install --no-cache-dir -r naukri_bot/requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
