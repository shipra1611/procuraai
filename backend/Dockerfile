FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*   # OCR for scanned POs
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY scripts ./scripts
COPY migrations ./migrations
RUN useradd -m app && mkdir -p /srv/blobs && chown app /srv/blobs
USER app
EXPOSE 8000
# API by default; the worker uses the same image with `python -m app.worker`
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
