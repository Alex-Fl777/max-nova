# PWA & Local HTTPS Setup

The control panel runs over plain HTTP on Station Max (`http://<STATION_IP>:8088/`) and is also exposed via a **same-origin HTTPS proxy** on `gemini_live_bridge.py` (`https://<BRIDGE_IP>:8443/`).

HTTPS enables:
- Native **"Install app"** banner in Chrome/Android.
- Service Worker caching (`sw.js`).
- Single origin for both `/cgi-bin/api` (Station Max) and `/api/*` (bridge timers/alarms/music) with no mixed-content errors.

## 1. Configure `config.js` on Station Max
Copy `station-ui/www/config.js.example` to `/data/station-ui/www/config.js` and fill in your LAN URLs:
```js
window.STATION_CFG = {
  ha_url: 'http://<home-assistant-ip>',
  bridge_api: 'http://<bridge-ip>:9091',
  secondary_label: 'Вторая',
};
```

## 2. Generate Local CA & SAN Certificate (on Bridge Server)
```bash
mkdir -p tls && cd tls
openssl genrsa -out ca.key 2048
openssl req -x509 -new -nodes -key ca.key -sha256 -days 3650 \
  -subj "/CN=StationMax Local CA" -out ca.crt

cat > ext.cnf <<EOF
authorityKeyIdentifier=keyid,issuer
basicConstraints=CA:FALSE
keyUsage = digitalSignature, keyEncipherment
subjectAltName = @alt_names
[alt_names]
IP.1 = <BRIDGE_IP>
IP.2 = <STATION_IP>
DNS.1 = station-max.local
EOF

openssl genrsa -out server.key 2048
openssl req -new -key server.key -subj "/CN=<BRIDGE_IP>" -out server.csr
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out server.crt -days 825 -sha256 -extfile ext.cnf
```

## 3. Trust `ca.crt` on Your Phone
Download `https://<BRIDGE_IP>:8443/ca.crt` (or copy `tls/ca.crt`):
- **Android:** *Settings → Security → Encryption & credentials → Install a certificate → CA certificate*.
- **iOS:** Install the downloaded profile, then enable trust in *Settings → General → About → Certificate Trust Settings*.

Open `https://<BRIDGE_IP>:8443/` in Chrome (Android) or Safari (iOS) and install it to your home screen.
