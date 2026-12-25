#!/usr/bin/env bash
# Automated installer for gemini_live_bridge.py (TCP :9090, HTTP API :9091, HTTPS PWA :8443)
# on a Linux server, Proxmox LXC container, or Raspberry Pi.
#
# Usage:
#   sudo bash scripts/setup_bridge.sh [INSTALL_DIR]
#
# Environment overrides:
#   INSTALL_DIR=/opt/stacks/gemini-live
#   BRIDGE_IP=<server-ip>
#   STATION_IP=<station-ip>
#   WITH_SATELLITE=0   # set to 1 to also generate gemini-live-satellite.service

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR="${1:-${INSTALL_DIR:-/opt/stacks/gemini-live}}"
WITH_SATELLITE="${WITH_SATELLITE:-0}"
SERVICE_USER="${SUDO_USER:-$(id -un)}"

echo "[1/6] Installing files into ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}" "${INSTALL_DIR}/tls"
cp -f "${REPO_DIR}/gemini_live_proto/gemini_live_bridge.py" "${INSTALL_DIR}/"
cp -f "${REPO_DIR}/gemini_live_proto/gemini_live_satellite.py" "${INSTALL_DIR}/"
cp -f "${REPO_DIR}/gemini_live_proto/whisper_detect.py" "${INSTALL_DIR}/"
cp -f "${REPO_DIR}/gemini_live_proto/requirements.txt" "${INSTALL_DIR}/"

if [[ ! -f "${INSTALL_DIR}/.env.local" ]]; then
  if [[ -f "${REPO_DIR}/.env.local" ]]; then
    cp -f "${REPO_DIR}/.env.local" "${INSTALL_DIR}/.env.local"
    chmod 600 "${INSTALL_DIR}/.env.local"
    echo "      Copied .env.local from repository."
  else
    cp -f "${REPO_DIR}/.env.example" "${INSTALL_DIR}/.env.local"
    chmod 600 "${INSTALL_DIR}/.env.local"
    echo "      Created ${INSTALL_DIR}/.env.local from .env.example (PLEASE EDIT IT)."
  fi
else
  echo "      Keeping existing ${INSTALL_DIR}/.env.local."
fi

# Read BRIDGE_IP / STATION_IP from .env.local if not passed in env
get_env_val() {
  local key="$1"
  grep -E "^${key}=" "${INSTALL_DIR}/.env.local" 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"\r' || true
}
BRIDGE_IP="${BRIDGE_IP:-$(get_env_val BRIDGE_IP)}"
STATION_IP="${STATION_IP:-$(get_env_val STATION_IP)}"
if [[ -z "${BRIDGE_IP}" || "${BRIDGE_IP}" == *"<"* ]]; then
  BRIDGE_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")"
fi
if [[ -z "${STATION_IP}" || "${STATION_IP}" == *"<"* ]]; then
  STATION_IP="127.0.0.1"
fi

echo "[2/6] Setting up Python virtualenv..."
if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required." >&2
  exit 1
fi
python3 -m venv "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --upgrade pip >/dev/null
"${INSTALL_DIR}/venv/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

echo "[3/6] Generating local CA and TLS certificate (SAN: ${BRIDGE_IP}, ${STATION_IP})..."
TLS_DIR="${INSTALL_DIR}/tls"
if [[ ! -f "${TLS_DIR}/ca.crt" || ! -f "${TLS_DIR}/ca.key" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -keyout "${TLS_DIR}/ca.key" \
    -out "${TLS_DIR}/ca.crt" \
    -subj "/CN=Station Max Local CA"
  chmod 600 "${TLS_DIR}/ca.key"
else
  echo "      Keeping existing local CA."
fi

if [[ ! -f "${TLS_DIR}/server.crt" || ! -f "${TLS_DIR}/server.key" ]]; then
  SAN="IP:${BRIDGE_IP},IP:${STATION_IP},IP:127.0.0.1,DNS:localhost,DNS:station-max.local"
  cat > "${TLS_DIR}/server.ext" <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${SAN}
EOF
  openssl req -newkey rsa:2048 -nodes \
    -keyout "${TLS_DIR}/server.key" \
    -out "${TLS_DIR}/server.csr" \
    -subj "/CN=${BRIDGE_IP}"
  openssl x509 -req -days 825 \
    -in "${TLS_DIR}/server.csr" \
    -CA "${TLS_DIR}/ca.crt" \
    -CAkey "${TLS_DIR}/ca.key" \
    -CAcreateserial \
    -extfile "${TLS_DIR}/server.ext" \
    -out "${TLS_DIR}/server.crt"
  chmod 600 "${TLS_DIR}/server.key"
  rm -f "${TLS_DIR}/server.csr" "${TLS_DIR}/server.ext"
  echo "      Generated server.crt with SAN: ${SAN}"
else
  echo "      Keeping existing server.crt."
fi

echo "[4/6] Writing systemd unit gemini-live-bridge.service..."
cat > /etc/systemd/system/gemini-live-bridge.service <<EOF
[Unit]
Description=Gemini Live Bridge & HTTPS PWA Proxy for Yandex Station Max
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
Environment=TLS_DIR=${INSTALL_DIR}/tls
EnvironmentFile=-${INSTALL_DIR}/.env.local
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/gemini_live_bridge.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

if [[ "${WITH_SATELLITE}" == "1" ]]; then
  echo "[5/6] Writing optional gemini-live-satellite.service..."
  cat > /etc/systemd/system/gemini-live-satellite.service <<EOF
[Unit]
Description=Gemini Live USB Satellite (eMeet M220 / openWakeWord)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=-${INSTALL_DIR}/.env.local
ExecStart=${INSTALL_DIR}/venv/bin/python ${INSTALL_DIR}/gemini_live_satellite.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
else
  echo "[5/6] Skipping gemini-live-satellite.service (set WITH_SATELLITE=1 to enable)."
fi

echo "[6/6] Enabling and starting gemini-live-bridge.service..."
systemctl daemon-reload
systemctl enable gemini-live-bridge.service
systemctl restart gemini-live-bridge.service

if [[ "${WITH_SATELLITE}" == "1" ]]; then
  systemctl enable gemini-live-satellite.service
  systemctl restart gemini-live-satellite.service
fi

echo ""
echo "Done! Check status and smoke-test:"
echo "  systemctl status gemini-live-bridge.service --no-pager"
echo "  curl -sf http://${BRIDGE_IP}:9091/api/state"
echo "  HTTPS PWA: https://${BRIDGE_IP}:8443/  (download CA: https://${BRIDGE_IP}:8443/ca.crt)"
