FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Python-in-the-browser runtime for the practice area (downloaded and hash-checked at build time)
COPY scripts ./scripts
RUN python scripts/fetch_pyodide.py

COPY app ./app
COPY static ./static

EXPOSE 8000
# One worker: answer locks, rate limits and the search index live in this process.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
