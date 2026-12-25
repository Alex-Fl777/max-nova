#!/usr/bin/env bash
# Roll back MaxNova Station Max files from .bak backups created by install_maxnova.sh.
#
# Usage:
#   bash scripts/rollback_maxnova.sh --ip 192.168.1.50 [--transport ssh|adb] [--port 2222]

set -euo pipefail

STATION_IP=""
TRANSPORT="ssh"
PORT=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ip) STATION_IP="$2"; shift 2 ;;
    --transport) TRANSPORT="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "${STATION_IP}" ]]; then
  read -r -p "Station Max IP (or ADB USB serial): " STATION_IP
fi
if [[ -z "${PORT}" ]]; then
  if [[ "${TRANSPORT}" == "adb" ]]; then PORT="5555"; else PORT="2222"; fi
fi

run_remote() {
  local cmd="$1"
  if [[ "${TRANSPORT}" == "adb" ]]; then
    local target="${STATION_IP}"
    if [[ "${target}" == *.* && "${target}" != *:* ]]; then target="${target}:${PORT}"; fi
    adb connect "${target}" >/dev/null 2>&1 || true
    adb -s "${target}" shell "${cmd}"
  else
    ssh -o ConnectTimeout=10 -p "${PORT}" "root@${STATION_IP}" "${cmd}"
  fi
}

echo "Restoring MaxNova backups on ${STATION_IP} (${TRANSPORT})..."
run_remote '
  set -e
  if [ -f /data/local/tmp/pulsar-max.pre-install.bak ]; then
    cp -f /data/local/tmp/pulsar-max.pre-install.bak /data/pulsar-max/bin/pulsar-max
    chmod 755 /data/pulsar-max/bin/pulsar-max
    echo "Restored pulsar-max binary."
  else
    echo "No pulsar-max.pre-install.bak found."
  fi
  if [ -f /data/station-ui/ocean.dex.bak ]; then
    cp -f /data/station-ui/ocean.dex.bak /data/station-ui/ocean.dex
    echo "Restored ocean.dex."
  fi
  if [ -f /data/station-ui/www/index.html.bak ]; then
    cp -f /data/station-ui/www/index.html.bak /data/station-ui/www/index.html
    echo "Restored index.html."
  fi
  pkill -x pulsar-max 2>/dev/null || true
  sh /data/station-ui/start.sh >/dev/null 2>&1 || true
  sleep 3
  tail -n 10 /data/pulsar-max/pulsar-max.log 2>/dev/null || true
'
echo "Rollback complete."
