FROM python:3.12-slim

WORKDIR /app

# Optional: openssh-client is used by /api/screen/upload and /api/alert/upload
# to push custom animations/melodies directly to the Station Max.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client openssl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY gemini_live_proto/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir \
    aiohttp>=3.9 \
    aiohttp-socks>=0.8 \
    numpy>=1.26

COPY gemini_live_proto/gemini_live_bridge.py \
     gemini_live_proto/gemini_live_satellite.py \
     gemini_live_proto/whisper_detect.py \
     /app/

ENV PYTHONUNBUFFERED=1 \
    TLS_DIR=/tls \
    BRIDGE_HOST=0.0.0.0 \
    BRIDGE_PORT=9090 \
    BRIDGE_HTTP_PORT=9091 \
    BRIDGE_HTTPS_PORT=8443

EXPOSE 9090 9091 8443

CMD ["python", "/app/gemini_live_bridge.py"]
