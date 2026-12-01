FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hub ./hub
COPY migrations ./migrations
COPY scripts ./scripts
# Zips de la galería de variantes: el volumen nombrado hereda este propietario al crearse.
RUN mkdir -p /data/galeria && chown 10001:10001 /data/galeria
USER 10001:10001
CMD ["uvicorn", "hub.app:app", "--host", "0.0.0.0", "--port", "8080"]
