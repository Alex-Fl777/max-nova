#!/usr/bin/env bash
set -euo pipefail

STATION_IP="${1:?Usage: deploy_station.sh <STATION_IP> [SSH_PORT]}"
SSH_PORT="${2:-2222}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="${ROOT}/pulsar-max-src/build/pulsar-max-stripped"

if [ ! -f "${BIN}" ]; then
  echo "Binary not found: ${BIN}. Run scripts/build_pulsar.sh first." >&2
  exit 1
fi

SSH_OPTS="-o BatchMode=yes -p ${SSH_PORT}"
ssh ${SSH_OPTS} "root@${STATION_IP}" "df -h /data"
cat "${BIN}" | ssh ${SSH_OPTS} "root@${STATION_IP}" "cat > /data/pulsar-max/bin/pulsar-max.new"
ssh ${SSH_OPTS} "root@${STATION_IP}" "
  set -e
  chmod 755 /data/pulsar-max/bin/pulsar-max.new
  cp -f /data/pulsar-max/bin/pulsar-max /data/local/tmp/pulsar-max.bak
  mv -f /data/pulsar-max/bin/pulsar-max.new /data/pulsar-max/bin/pulsar-max
  pkill -x pulsar-max || true
  sleep 5
  tail -n 20 /data/pulsar-max/pulsar-max.log
"
