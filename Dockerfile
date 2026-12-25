# ---- 1. Build the web app (React + TypeScript + Tailwind) into static files -------------------
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Type checking runs in CI and locally (`npm run build`); the image only needs the bundle.
RUN npm run build:bundle

# ---- 2. Python API + agent, serving the built web app ------------------------------------------
FROM python:3.12-slim
# Runs as a non-root user (uid 1000): safer, and required by Hugging Face Spaces.
RUN useradd -m -u 1000 user
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=user . .
COPY --from=web --chown=user /web/dist /app/frontend/dist
RUN chown user /app
USER user
RUN python sandbox/collections_service/seed.py
ENV RESOLVER_DATA_DIR=/app/data RESOLVER_WEB_DIST=/app/frontend/dist PORT=8000 HOME=/home/user
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health', timeout=4)"
# Behind a hosting proxy (Render, Fly...) trust its X-Forwarded-* headers; the container is not exposed directly.
CMD ["sh", "-c", "uvicorn resolver.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
