FROM python:3.12-slim
# Runs as a non-root user (uid 1000): safer, and required by Hugging Face Spaces.
RUN useradd -m -u 1000 user
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=user . .
RUN chown user /app
USER user
RUN python sandbox/collections_service/seed.py
ENV RESOLVER_DATA_DIR=/app/data PORT=8000 HOME=/home/user
EXPOSE 8000
CMD ["sh", "-c", "uvicorn resolver.main:app --host 0.0.0.0 --port ${PORT}"]
