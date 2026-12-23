FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIDRA_HOST=0.0.0.0 \
    VIDRA_DATA=/data \
    VIDRA_MODE=local \
    VIDRA_CATALOG_BACKEND=local

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY vidra ./vidra
COPY pyproject.toml .

RUN groupadd --system vidra && \
    useradd --system --gid vidra --create-home vidra && \
    mkdir -p /data && \
    chown -R vidra:vidra /app /data

USER vidra

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/capabilities', timeout=3)" || exit 1

CMD ["sh", "-c", "if [ \"$VIDRA_MODE\" = \"production\" ]; then exec python -m vidra.production --data \"$VIDRA_DATA\" serve --port 8000 --catalog-backend \"$VIDRA_CATALOG_BACKEND\"; else exec python -m vidra --port 8000; fi"]
