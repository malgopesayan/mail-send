# The web service only serves the website + API and keeps the run queue. It never opens a browser:
# Naukri applying runs in Chrome on the user's own PC (see agent/).
FROM python:3.11-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Kolkata
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tzdata fonts-liberation2 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser
# --proxy-headers: Render terminates HTTPS in front of the container, so links built from the request must be https.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
