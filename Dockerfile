FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN python sandbox/collections_service/seed.py
ENV RESOLVER_DATA_DIR=/app/data PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "uvicorn resolver.main:app --host 0.0.0.0 --port ${PORT}"]
