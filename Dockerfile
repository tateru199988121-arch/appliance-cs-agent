FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app ./app
COPY core ./core
COPY data ./data
COPY llm ./llm
COPY retrieval ./retrieval

RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/logs/trace \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=3)" || exit 1

CMD ["python", "-m", "app.ac_server", "--host", "0.0.0.0", "--port", "8001", "--llm", "offline"]
