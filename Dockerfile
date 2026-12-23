FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EARTHWATCH_HOST=0.0.0.0 \
    EARTHWATCH_DATA=/data \
    EARTHWATCH_MODE=local \
    EARTHWATCH_CATALOG_BACKEND=local

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY earthwatch ./earthwatch
COPY pyproject.toml .

RUN groupadd --system earthwatch && \
    useradd --system --gid earthwatch --create-home earthwatch && \
    mkdir -p /data && \
    chown -R earthwatch:earthwatch /app /data

USER earthwatch

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/capabilities', timeout=3)" || exit 1

CMD ["sh", "-c", "if [ \"$EARTHWATCH_MODE\" = \"production\" ]; then exec python -m earthwatch.production --data \"$EARTHWATCH_DATA\" serve --port 8000 --catalog-backend \"$EARTHWATCH_CATALOG_BACKEND\"; else exec python -m earthwatch --port 8000; fi"]
