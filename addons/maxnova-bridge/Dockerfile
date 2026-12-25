ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

ARG MAXNOVA_REF=main
ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    TLS_DIR=/data/tls \
    BRIDGE_HOST=0.0.0.0 \
    BRIDGE_PORT=9090 \
    BRIDGE_HTTP_PORT=9091 \
    BRIDGE_HTTPS_PORT=8443

RUN apk add --no-cache \
      ca-certificates \
      curl \
      jq \
      openssl \
      openssh-client \
      py3-numpy \
    && pip3 install --no-cache-dir --break-system-packages \
      "aiohttp>=3.9" \
      "aiohttp-socks>=0.8"

WORKDIR /app

# Pull matching bridge sources directly from the repository so the monorepo stays DRY.
RUN set -eux; \
    BASE="https://raw.githubusercontent.com/Alex-Fl777/max-nova/${MAXNOVA_REF}/gemini_live_proto"; \
    for f in gemini_live_bridge.py gemini_live_satellite.py whisper_detect.py todo_providers.py sound_detector.py; do \
      curl -fsSL "${BASE}/${f}" -o "/app/${f}"; \
    done

COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
