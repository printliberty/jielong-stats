FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JIELONG_DB=/data/app.db

WORKDIR /app

COPY requirements.txt requirements-prod.txt ./
RUN pip install --no-cache-dir -r requirements-prod.txt

COPY app.py ai_parser.py parser.py ./
COPY templates ./templates
COPY static ./static

RUN mkdir -p /data
EXPOSE 8000

# SQLite 适合单进程多线程；几十个支局规模不需要多 worker。
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "--timeout", "240", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
