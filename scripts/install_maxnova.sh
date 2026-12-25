#!/usr/bin/env bash
# MaxNova one-click installer for rooted Yandex Station Max (YNDX-00052 / YNDX-00053).
# Supports SSH (root@IP:2222, default) and root ADB (IP:5555 or USB serial).
# Downloads prebuilt artifacts from GitHub Releases (with SHA-256 verification)
# or uses local files from --from-dir. Always creates .bak backups before replacing.
#
# Usage:
#   bash scripts/install_maxnova.sh --ip 192.168.1.50 [--transport ssh|adb] [--port 2222]
#                                   [--from-dir ./dist] [--repo Alex-Fl777/max-nova]
#                                   [--mirror-url https://mirror.example.com] [--tag latest]

set -euo pipefail

STATION_IP=""
TRANSPORT="ssh"
PORT=""
FROM_DIR=""
REPO="${MAXNOVA_REPO:-Alex-Fl777/max-nova}"
MIRROR_URL="${UPDATE_MIRROR_URL:-}"
TAG="latest"
TMP_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ip) STATION_IP="$2"; shift 2 ;;
    --transport) TRANSPORT="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --from-dir) FROM_DIR="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --mirror-url) MIRROR_URL="$2"; shift 2 ;;
    --tag) TAG="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,10p' "$0"
      exit 0
      ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "${STATION_IP}" ]]; then
  read -r -p "Station Max IP (or ADB USB serial): " STATION_IP
fi
if [[ -z "${PORT}" ]]; then
  if [[ "${TRANSPORT}" == "adb" ]]; then PORT="5555"; else PORT="2222"; fi
fi

cleanup() { [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]] && rm -rf "${TMP_DIR}"; }
trap cleanup EXIT

run_remote() {
  local cmd="$1"
  if [[ "${TRANSPORT}" == "adb" ]]; then
    adb -s "${ADB_TARGET}" shell "${cmd}"
  else
    ssh -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -p "${PORT}" "root@${STATION_IP}" "${cmd}"
  fi
}

upload_file() {
  local local_path="$1"
  local remote_path="$2"
  if [[ "${TRANSPORT}" == "adb" ]]; then
    adb -s "${ADB_TARGET}" push "${local_path}" "${remote_path}" >/dev/null
  else
    ssh -o ConnectTimeout=10 -p "${PORT}" "root@${STATION_IP}" "cat > '${remote_path}'" < "${local_path}"
  fi
}

if [[ "${TRANSPORT}" == "adb" ]]; then
  if [[ "${STATION_IP}" == *.* || "${STATION_IP}" == *:* ]]; then
    ADB_TARGET="${STATION_IP}"
    [[ "${ADB_TARGET}" != *:* ]] && ADB_TARGET="${ADB_TARGET}:${PORT}"
    echo "[1/6] Connecting ADB to ${ADB_TARGET}..."
    adb connect "${ADB_TARGET}"
  else
    ADB_TARGET="${STATION_IP}"
    echo "[1/6] Using ADB serial ${ADB_TARGET}..."
  fi
else
  echo "[1/6] Connecting SSH to root@${STATION_IP}:${PORT}..."
fi

echo "[2/6] Running pre-flight checks..."
PLATFORM="$(run_remote "getprop ro.yndx.quasar.platform" | tr -d '\r\n')"
if [[ "${PLATFORM}" != "yandexstation_2" ]]; then
  echo "ERROR: Unexpected platform '${PLATFORM}' (expected yandexstation_2)." >&2
  exit 1
fi
UID_OUT="$(run_remote "id -u" | tr -d '\r\n')"
if [[ "${UID_OUT}" != "0" ]]; then
  echo "ERROR: Remote shell is not root (uid=${UID_OUT})." >&2
  exit 1
fi
run_remote "df -h /data"
FREE_KB="$(run_remote "df -k /data | tail -n1 | awk '{print \$4}'" | tr -d '\r\n')"
if [[ "${FREE_KB}" =~ ^[0-9]+$ ]] && (( FREE_KB < 102400 )); then
  echo "WARNING: Less than 100 MB free on /data (${FREE_KB} KB)." >&2
fi

if [[ -z "${FROM_DIR}" ]]; then
  TMP_DIR="$(mktemp -d)"
  FROM_DIR="${TMP_DIR}"
  if [[ "${TAG}" == "latest" ]]; then
    PRIMARY_BASE="https://github.com/${REPO}/releases/latest/download"
  else
    PRIMARY_BASE="https://github.com/${REPO}/releases/download/${TAG}"
  fi
  echo "[3/6] Downloading release artifacts (${TAG})..."
  ASSETS=(pulsar-max-stripped ocean.dex station-ui.tar.gz SHA256SUMS)
  for f in "${ASSETS[@]}"; do
    if ! curl -fsSL "${PRIMARY_BASE}/${f}" -o "${FROM_DIR}/${f}"; then
      if [[ -n "${MIRROR_URL}" ]]; then
        echo "      Primary failed for ${f}, trying mirror..."
        curl -fsSL "${MIRROR_URL%/}/${f}" -o "${FROM_DIR}/${f}"
      else
        echo "ERROR: Failed to download ${PRIMARY_BASE}/${f}" >&2
        echo "       Tip: build locally and pass --from-dir ./dist, or set --mirror-url." >&2
        exit 1
      fi
    fi
  done
else
  echo "[3/6] Using local artifacts from ${FROM_DIR}..."
fi

for req in pulsar-max-stripped ocean.dex station-ui.tar.gz; do
  if [[ ! -f "${FROM_DIR}/${req}" ]]; then
    echo "ERROR: Missing ${FROM_DIR}/${req}" >&2
    exit 1
  fi
done

if [[ -f "${FROM_DIR}/SHA256SUMS" ]]; then
  echo "      Verifying SHA-256 checksums..."
  (
    cd "${FROM_DIR}"
    if command -v sha256sum >/dev/null 2>&1; then
      grep -E "  (pulsar-max-stripped|ocean\.dex|station-ui\.tar\.gz)$" SHA256SUMS | sha256sum -c -
    elif command -v shasum >/dev/null 2>&1; then
      grep -E "  (pulsar-max-stripped|ocean\.dex|station-ui\.tar\.gz)$" SHA256SUMS | shasum -a 256 -c -
    else
      echo "      (sha256sum/shasum not found, skipping checksum check)"
    fi
  )
fi

echo "[4/6] Creating backups & uploading files to Station Max..."
run_remote "mkdir -p /data/pulsar-max/bin /data/station-ui/www/cgi-bin /data/station-ui/state /data/local/tmp/maxnova_stage"
run_remote "[ -f /data/pulsar-max/bin/pulsar-max ] && cp -f /data/pulsar-max/bin/pulsar-max /data/local/tmp/pulsar-max.pre-install.bak || true"
run_remote "[ -f /data/station-ui/ocean.dex ] && cp -f /data/station-ui/ocean.dex /data/station-ui/ocean.dex.bak || true"
run_remote "[ -f /data/station-ui/www/index.html ] && cp -f /data/station-ui/www/index.html /data/station-ui/www/index.html.bak || true"

upload_file "${FROM_DIR}/pulsar-max-stripped" "/data/local/tmp/maxnova_stage/pulsar-max"
upload_file "${FROM_DIR}/ocean.dex" "/data/local/tmp/maxnova_stage/ocean.dex"
upload_file "${FROM_DIR}/station-ui.tar.gz" "/data/local/tmp/maxnova_stage/station-ui.tar.gz"

echo "[5/6] Installing binaries and PWA (preserving existing config.js)..."
run_remote '
  set -e
  chmod 755 /data/local/tmp/maxnova_stage/pulsar-max
  mv -f /data/local/tmp/maxnova_stage/pulsar-max /data/pulsar-max/bin/pulsar-max
  mv -f /data/local/tmp/maxnova_stage/ocean.dex /data/station-ui/ocean.dex
  mkdir -p /data/local/tmp/maxnova_stage/ui
  tar -xzf /data/local/tmp/maxnova_stage/station-ui.tar.gz -C /data/local/tmp/maxnova_stage/ui
  for f in ocean_loop.sh render.awk start.sh ui_daemon.sh; do
    if [ -f "/data/local/tmp/maxnova_stage/ui/station-ui/$f" ]; then
      cp -f "/data/local/tmp/maxnova_stage/ui/station-ui/$f" "/data/station-ui/$f"
    fi
  done
  cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/index.html /data/station-ui/www/index.html
  cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/manifest.json /data/station-ui/www/manifest.json
  cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/sw.js /data/station-ui/www/sw.js
  cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/icon.svg /data/station-ui/www/icon.svg
  cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/cgi-bin/api /data/station-ui/www/cgi-bin/api
  if [ ! -f /data/station-ui/www/config.js ]; then
    cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/config.js.example /data/station-ui/www/config.js
  fi
  chmod 755 /data/station-ui/*.sh /data/station-ui/www/cgi-bin/api
  chmod 644 /data/station-ui/ocean.dex /data/station-ui/render.awk /data/station-ui/www/index.html /data/station-ui/www/manifest.json /data/station-ui/www/sw.js /data/station-ui/www/icon.svg
  rm -rf /data/local/tmp/maxnova_stage
  pkill -x pulsar-max 2>/dev/null || true
  sh /data/station-ui/start.sh >/dev/null 2>&1 || true
'

echo "[6/6] Running smoke tests..."
sleep 5
run_remote "tail -n 12 /data/pulsar-max/pulsar-max.log 2>/dev/null || true"
if [[ "${STATION_IP}" == *.* ]]; then
  if curl -sf --max-time 5 "http://${STATION_IP}:8088/cgi-bin/api?cmd=status" >/dev/null; then
    echo "OK: Station UI responding at http://${STATION_IP}:8088/"
  else
    echo "WARNING: Station UI (:8088) did not respond yet. Check /data/station-ui/start.sh."
  fi
fi
echo ""
echo "Done! Next steps:"
echo "  1. Start gemini-live-bridge (Home Assistant Add-on, Docker, or scripts/setup_bridge.sh)."
echo "  2. Open PWA and complete the Setup Wizard in Settings (or edit .env.local)."
echo "  3. To revert: bash scripts/rollback_maxnova.sh --ip ${STATION_IP} --transport ${TRANSPORT}"
