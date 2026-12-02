FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=America/Mexico_City

RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-server.txt .
RUN pip install -r requirements-server.txt

COPY config ./config
COPY core ./core
COPY services ./services
COPY assets ./assets
COPY server.py .

# Datos persistentes (lista, historial de noticias, reportes) van en volúmenes.
RUN mkdir -p data reports

CMD ["python", "server.py"]
