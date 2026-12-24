# Sub-Store (official image: node + /opt/app/sub-store.bundle.js + /opt/app/frontend)
# + Python 情报站, single container for Altare Always Free single app slot.
FROM xream/sub-store:latest

USER root
RUN apk add --no-cache python3 tzdata \
 && mkdir -p /app /data && chmod 755 /app
COPY app/ /app/
RUN chmod -R a+rX /app

ENV TZ=Asia/Shanghai \
    DATA_DIR=/data \
    PORT=3001 \
    INTEL_HOUR=8 \
    PYTHONUNBUFFERED=1
# SUB_STORE_FRONTEND_BACKEND_PATH must be set at deploy time (secret path, keep existing value).

EXPOSE 3001
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:${SERVER_PORT:-3001}/intel/health || exit 1
ENTRYPOINT ["python3", "/app/main.py"]
