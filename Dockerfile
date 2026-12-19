# batchdl with its web interface, for Unraid and other Docker hosts.
#   docker run -d -p 8977:8977 -v /path/appdata:/config -v /path/downloads:/downloads ghcr.io/acecjm/batchdl
FROM python:3.13-slim

LABEL org.opencontainers.image.title="batchdl" \
      org.opencontainers.image.description="Background batch downloader for HTTP directory listings, with a web interface" \
      org.opencontainers.image.source="https://github.com/AceCJM/batchdl" \
      org.opencontainers.image.licenses="GPL-3.0-only"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8 \
    HOME=/config \
    BATCHDL_CONFIG_DIR=/config \
    BATCHDL_DATA_DIR=/config \
    BATCHDL_RUN_DIR=/run/batchdl \
    BATCHDL_OUTPUT_DIR=/downloads \
    BATCHDL_WEB=8977 \
    BATCHDL_CONTAINER=1 \
    PUID=99 \
    PGID=100 \
    UMASK=000

WORKDIR /app
COPY LICENSE batchdl.py ./
COPY batchdl ./batchdl
COPY docker/entrypoint.py ./docker/entrypoint.py
COPY docker/batchdl /usr/local/bin/batchdl
RUN chmod 755 /usr/local/bin/batchdl \
 && python -m compileall -q /app/batchdl \
 && mkdir -p /config /downloads /run/batchdl

VOLUME ["/config", "/downloads"]
EXPOSE 8977
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('BATCHDL_WEB', '8977').rsplit(':', 1)[-1], timeout=4)"
STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
CMD ["daemon"]
