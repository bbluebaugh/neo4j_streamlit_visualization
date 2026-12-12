# syntax=docker/dockerfile:1
# Neo4j Graph Visualizer - the same image runs in Compose, Kubernetes, and `docker run`.
#
#   docker build -f docker/Dockerfile -t neo4j-visualizer:0.1.0 .
#
# Build-time notes:
#   * The build context is the repository root (see docker-compose.yml).
#   * .env and .streamlit/secrets.toml are excluded by .dockerignore: credentials are
#     injected at run time by the environment, never baked into a layer.
#   * assets/vis-network/vis-network.min.js is only in the context after
#     `python scripts/fetch_vis_assets.py`; without it the app loads vis-network from the CDN.

FROM python:3.12-slim

LABEL org.opencontainers.image.title="Neo4j Graph Visualizer" \
      org.opencontainers.image.description="Streamlit viewer for a Neo4j graph database" \
      org.opencontainers.image.version="0.1.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_HOME=/app \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_PORT=8501 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    NEO4J_VIS_JS_PATH=/app/assets/vis-network/vis-network.min.js \
    NEO4J_THEME_PATH=/data/theme.json

# uid/gid 10001 is pinned so Kubernetes `runAsUser`/`runAsGroup` match the image exactly.
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

# Dependencies first, so the code layer rebuilds without reinstalling Streamlit.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY scripts/ ./scripts/
COPY docker/entrypoint.sh ./docker/entrypoint.sh
# assets/ always exists (its README.md is docker-ignored); the .js arrives with the vendor step.
COPY assets/ ./assets/

# Writable paths are deliberately tiny: /tmp for Streamlit's temp files,
# ~/.streamlit for the runtime config the server writes on first start, and /data for
# the saved colour theme (NEO4J_THEME_PATH). /data is a mount point: compose mounts a
# named volume there and Kubernetes mounts an emptyDir or a claim, which inherit the
# 10001:10001 ownership the image sets on the directory.
RUN chmod 0755 ./docker/entrypoint.sh \
    && mkdir -p /tmp/nv-cache /home/appuser/.streamlit /data \
    && chown -R 10001:10001 /app /home/appuser /data \
    && chown 10001:10001 /tmp

USER 10001:10001

EXPOSE 8501

# The healthcheck follows the base path, because the production overlay serves the app
# under /neo4j: STREAMLIT_SERVER_BASE_URL_PATH is part of the URL, not an extra header.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,sys,urllib.request as u;b=os.environ.get('STREAMLIT_SERVER_BASE_URL_PATH','').strip('/');p=os.environ.get('STREAMLIT_SERVER_PORT','8501');path=('/'+b+'/_stcore/health') if b else '/_stcore/health';sys.exit(0 if u.urlopen('http://127.0.0.1:'+p+path,timeout=4).read()==b'ok' else 1)"]

ENTRYPOINT ["./docker/entrypoint.sh"]
