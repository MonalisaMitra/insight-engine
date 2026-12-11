# Insight Engine: self-contained image. Runs anywhere Docker runs (Render, Railway, Fly.io, a VM...).
#   docker build -t insight-engine .
#   docker run -p 8000:8000 --env-file .env -v ie-data:/app/data insight-engine
# Secrets (OLLAMA_API_KEY, database passwords...) are passed at run time, never baked into the image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PORT=8000 IE_DATA_DIR=/app/data \
    AI_BASE_URL=https://ollama.com/v1 AI_MODEL=deepseek-v4.1-flash

WORKDIR /app
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app ./app
COPY static ./static
COPY run.py .
RUN mkdir -p /app/data && useradd --create-home ie && chown -R ie /app/data
USER ie

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health')"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
