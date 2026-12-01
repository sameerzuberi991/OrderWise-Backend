# OrderWise API and Celery worker: one image, two commands (see docker-compose.yml).
#   docker build -t orderwise-backend .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/opt/hf-cache

# Tesseract reads invoice photos (reconciliation), with Urdu for Urdu invoices.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-urd \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only PyTorch first, or sentence-transformers pulls the CUDA build (several GB).
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu

COPY pyproject.toml ./
COPY app ./app
RUN pip install .

# The product-matching model (decision G10), baked in: nothing downloads at run time
# and the first WhatsApp message isn't slow.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('intfloat/multilingual-e5-small')"
ENV HF_HUB_OFFLINE=1

COPY scripts ./scripts
COPY schema.sql ./

RUN useradd --create-home orderwise \
 && mkdir -p /app/uploads \
 && chown -R orderwise /app /opt/hf-cache
USER orderwise

EXPOSE 8000
# --proxy-headers: behind Caddy or a tunnel, so request URLs keep https.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
