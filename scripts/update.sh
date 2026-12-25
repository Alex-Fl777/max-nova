#!/usr/bin/env bash
# Safe OTA updater for Yandex Station Max stack.
# Supports primary UPDATE_BASE_URL (e.g. GitHub Releases) with automatic fallback
# to UPDATE_MIRROR_URL (VPS / GitVerse / Codeberg).
#
# Usage:
#   bash scripts/update.sh [--check-only] [--channel stable]

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-${ROOT}/.env.local}"
CHECK_ONLY=0
CHANNEL_OVERRIDE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check-only) CHECK_ONLY=1; shift ;;
    --channel) CHANNEL_OVERRIDE="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

get_env() {
  local k="$1"
  [[ -f "${ENV_FILE}" ]] || return 0
  grep -E "^${k}=" "${ENV_FILE}" | tail -n1 | cut -d= -f2- | tr -d '"\r' || true
}

BASE_URL="${UPDATE_BASE_URL:-$(get_env UPDATE_BASE_URL)}"
MIRROR_URL="${UPDATE_MIRROR_URL:-$(get_env UPDATE_MIRROR_URL)}"
CHANNEL="${CHANNEL_OVERRIDE:-${UPDATE_CHANNEL:-$(get_env UPDATE_CHANNEL)}}"
CHANNEL="${CHANNEL:-stable}"
SUP_KEY="${SUPPORTER_KEY:-$(get_env SUPPORTER_KEY)}"
STATION_IP="${STATION_IP:-$(get_env STATION_IP)}"
STATION_SSH_PORT="${STATION_SSH_PORT:-$(get_env STATION_SSH_PORT)}"
STATION_SSH_PORT="${STATION_SSH_PORT:-2222}"

if [[ -z "${BASE_URL}" && -z "${MIRROR_URL}" ]]; then
  echo "ERROR: Set UPDATE_BASE_URL (and optional UPDATE_MIRROR_URL) in .env.local." >&2
  exit 1
fi

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

fetch_with_fallback() {
  local rel="$1"
  local out="$2"
  local hdr=()
  [[ -n "${SUP_KEY}" ]] && hdr=(-H "X-Supporter-Key: ${SUP_KEY}")
  for base in "${BASE_URL}" "${MIRROR_URL}"; do
    [[ -z "${base}" ]] && continue
    local url="${base%/}/${rel}"
    echo "Fetching: ${url}" >&2
    if curl -sfL --connect-timeout 8 --max-time 60 "${hdr[@]}" "${url}" -o "${out}"; then
      return 0
    fi
    echo "  -> failed, trying fallback..." >&2
  done
  return 1
}

MANIFEST_REL="channels/${CHANNEL}/manifest.json"
fetch_with_fallback "${MANIFEST_REL}" "${WORK}/manifest.json" || {
  echo "ERROR: Could not download ${MANIFEST_REL} from primary or mirror." >&2
  exit 1
}

echo "=== Manifest (${CHANNEL}) ==="
cat "${WORK}/manifest.json"
echo ""

if [[ "${CHECK_ONLY}" == "1" ]]; then
  exit 0
fi

# Parse manifest using python3
python3 - "${WORK}/manifest.json" << 'PY' > "${WORK}/artifacts.tsv"
import json, sys
m = json.load(open(sys.argv[1]))
for a in m.get("assets", []):
    print(f"{a['name']}\t{a['path']}\t{a['sha256']}\t{a.get('dest','')}")
PY

# Download & verify SHA-256 of every asset before modifying the device
while IFS=$'\t' read -r name rel expected_sha dest; do
  [[ -z "${name}" ]] && continue
  local_file="${WORK}/${name}"
  fetch_with_fallback "${rel}" "${local_file}" || {
    echo "ERROR: Failed to download ${name}" >&2
    exit 1
  }
  actual_sha="$(sha256sum "${local_file}" | awk '{print $1}')"
  if [[ "${actual_sha}" != "${expected_sha}" ]]; then
    echo "ERROR: SHA-256 mismatch for ${name}! expected=${expected_sha} actual=${actual_sha}" >&2
    exit 1
  fi
  echo "Verified OK: ${name}"
done < "${WORK}/artifacts.tsv"

# Deploy verified artifacts to Station Max with backup & auto-rollback
if [[ -n "${STATION_IP}" && -f "${WORK}/pulsar-max-stripped" ]]; then
  echo "Deploying pulsar-max to ${STATION_IP}:${STATION_SSH_PORT}..."
  ssh -o BatchMode=yes -p "${STATION_SSH_PORT}" "root@${STATION_IP}" \
    "cat > /data/local/tmp/pulsar-max.ota.new && chmod 755 /data/local/tmp/pulsar-max.ota.new" \
    < "${WORK}/pulsar-max-stripped"
  ssh -o BatchMode=yes -p "${STATION_SSH_PORT}" "root@${STATION_IP}" '
    set -e
    cp -f /data/pulsar-max/bin/pulsar-max /data/local/tmp/pulsar-max.ota.bak
    mv -f /data/local/tmp/pulsar-max.ota.new /data/pulsar-max/bin/pulsar-max
    pkill -x pulsar-max || true
    sleep 8
    if ! ps -A | grep -q "[p]ulsar-max"; then
      echo "ROLLBACK: pulsar-max failed to stay up, restoring backup!" >&2
      cp -f /data/local/tmp/pulsar-max.ota.bak /data/pulsar-max/bin/pulsar-max
      exit 1
    fi
    echo "Station Max updated and running."
  '
fi

if [[ -n "${STATION_IP}" && -f "${WORK}/ocean.dex" ]]; then
  echo "Deploying ocean.dex..."
  ssh -o BatchMode=yes -p "${STATION_SSH_PORT}" "root@${STATION_IP}" \
    "cp -f /data/station-ui/ocean.dex /data/station-ui/ocean.dex.ota.bak && cat > /data/station-ui/ocean.dex.tmp && mv -f /data/station-ui/ocean.dex.tmp /data/station-ui/ocean.dex" \
    < "${WORK}/ocean.dex"
fi

echo "OTA update complete."
