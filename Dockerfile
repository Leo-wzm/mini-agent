FROM python:3.11-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -c "import onnxruntime,tokenizers,jieba,sqlite3; print(sqlite3.sqlite_version)"
RUN useradd --uid 10001 --create-home agent && mkdir -p /data /models /docs && chown agent:agent /data /models
FROM base AS test
COPY requirements-test.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements-test.txt
COPY backend backend
COPY sample_docs /docs
COPY tests tests
USER agent
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
FROM node:24-alpine AS ui_deps
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
FROM ui_deps AS ui
COPY frontend/ .
RUN npm run build
FROM base AS app
COPY backend backend
COPY sample_docs /docs
COPY --from=ui /ui/dist web
USER agent
EXPOSE 8787
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8787"]
