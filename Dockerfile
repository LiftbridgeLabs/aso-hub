# Pinned to an exact image, like requirements.txt; Dependabot proposes updates.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ARG VERSION=dev
LABEL org.opencontainers.image.title="ASO Hub" \
      org.opencontainers.image.description="App Store and Google Play numbers, keyword rankings and to-dos in one place" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HUB_BUILD_VERSION="${VERSION}" \
    DATABASE_PATH=/data/aso-hub.db \
    HOST=0.0.0.0 \
    PORT=8690

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY config.toml ./
COPY aso_hub ./aso_hub

# Runs without root. The database folder belongs to that user, so a fresh volume is writable.
RUN mkdir -p /data && chown 1001:1001 /data
USER 1001:1001
VOLUME ["/data"]
EXPOSE 8690
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8690/healthz', timeout=4)"

# One process: the pages and the hub's own schedule.
CMD ["python", "-m", "aso_hub", "serve"]
