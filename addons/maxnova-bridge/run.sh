#!/usr/bin/env bash
set -euo pipefail

OPTS="/data/options.json"
mkdir -p /data/tls

opt() { jq -r "${1} // empty" "${OPTS}"; }

export GEMINI_API_KEYS="$(opt '.gemini_api_keys')"
export GEMINI_MODEL="$(opt '.gemini_model')"
export GEMINI_VOICE="$(opt '.gemini_voice')"
export GEMINI_PROXY="$(opt '.gemini_proxy')"
export HA_URL="$(opt '.ha_url')"
CFG_HA_TOKEN="$(opt '.ha_token')"
if [[ -n "${CFG_HA_TOKEN}" ]]; then
  export HA_TOKEN="${CFG_HA_TOKEN}"
elif [[ -n "${SUPERVISOR_TOKEN:-}" && "${HA_URL}" == "http://supervisor/core" ]]; then
  export HA_TOKEN="${SUPERVISOR_TOKEN}"
fi

export STATION_IP="$(opt '.station_ip')"
export STATION_SSH_PORT="$(opt '.station_ssh_port')"
export STATION_SSH_PORT="${STATION_SSH_PORT:-2222}"
if [[ -n "${STATION_IP}" ]]; then
  export STATION_UI_URL="http://${STATION_IP}:8088"
fi
export MUSIC_PLAYER="$(opt '.music_player')"
export MUSIC_SECONDARY_PLAYER="$(opt '.music_secondary_player')"
export TODO_PROVIDER="$(opt '.todo_provider')"
export HA_TODO_ENTITY="$(opt '.ha_todo_entity')"
export TZ_OFFSET_HOURS="$(opt '.tz_offset_hours')"
export WHISPER_GAIN="$(opt '.whisper_gain')"
export IDLE_CLOSE_S="$(opt '.idle_close_s')"

# Persist state files in /data so they survive add-on updates.
export ALARMS_FILE="/data/alarms.json"
export TIMERS_FILE="/data/timers.json"
export DELAYED_FILE="/data/delayed_actions.json"
export ALERT_CONF_FILE="/data/alert_conf.json"
export RINGING_FILE="/data/ringing.json"
export TLS_DIR="/data/tls"

# Keep optional edits saved by PWA Setup Wizard across restarts.
if [[ -f /data/.env.local ]]; then
  ln -sf /data/.env.local /app/.env.local
fi
if [[ ! -f /data/.env.local ]]; then
  touch /data/.env.local
  chmod 600 /data/.env.local
  ln -sf /data/.env.local /app/.env.local
fi

ENABLE_HTTPS="$(opt '.enable_https_pwa')"
BRIDGE_IP="$(opt '.bridge_ip')"
if [[ -z "${BRIDGE_IP}" ]]; then
  BRIDGE_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1")"
fi

if [[ "${ENABLE_HTTPS}" == "true" ]]; then
  if [[ ! -f /data/tls/ca.crt || ! -f /data/tls/ca.key ]]; then
    echo "[addon] Generating local CA in /data/tls..."
    openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
      -keyout /data/tls/ca.key \
      -out /data/tls/ca.crt \
      -subj "/CN=MaxNova Local CA" >/dev/null 2>&1
    chmod 600 /data/tls/ca.key
  fi
  if [[ ! -f /data/tls/server.crt || ! -f /data/tls/server.key ]]; then
    SAN="IP:${BRIDGE_IP},IP:127.0.0.1,DNS:localhost,DNS:homeassistant.local,DNS:station-max.local"
    if [[ -n "${STATION_IP}" ]]; then
      SAN="${SAN},IP:${STATION_IP}"
    fi
    cat > /data/tls/server.ext <<EOF
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${SAN}
EOF
    openssl req -newkey rsa:2048 -nodes \
      -keyout /data/tls/server.key \
      -out /data/tls/server.csr \
      -subj "/CN=${BRIDGE_IP}" >/dev/null 2>&1
    openssl x509 -req -days 825 \
      -in /data/tls/server.csr \
      -CA /data/tls/ca.crt \
      -CAkey /data/tls/ca.key \
      -CAcreateserial \
      -extfile /data/tls/server.ext \
      -out /data/tls/server.crt >/dev/null 2>&1
    chmod 600 /data/tls/server.key
    rm -f /data/tls/server.csr /data/tls/server.ext
    echo "[addon] Generated HTTPS certificate with SAN: ${SAN}"
  fi
fi

echo "[addon] Starting MaxNova Gemini Live Bridge (HA API: ${HA_URL}, Station: ${STATION_IP:-unset})..."
exec python3 /app/gemini_live_bridge.py
