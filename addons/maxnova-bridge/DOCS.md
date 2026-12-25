# MaxNova Gemini Live Bridge — Home Assistant Add-on

Запускает мост **`gemini_live_bridge.py`** прямо внутри Home Assistant OS / Supervised — отдельный Linux-сервер или Docker-хост не нужен!

## Установка

1. В Home Assistant откройте **Настройки → Дополнения → Магазин дополнений → ⋮ → Репозитории**.
2. Добавьте URL:
   ```text
   https://github.com/Alex-Fl777/max-nova
   ```
3. Установите **MaxNova Gemini Live Bridge**.
4. Во вкладке **Конфигурация** укажите:
   - `gemini_api_keys` — один или несколько ключей Google AI Studio (через запятую);
   - `station_ip` — IP вашей Яндекс Станции Макс (например `192.168.1.50`);
   - `music_player` / `music_secondary_player` — сущности `media_player.*` для Music Assistant;
   - `bridge_ip` — IP вашего Home Assistant (для SAN локального HTTPS-сертификата).
   - `ha_url` и `ha_token`: по умолчанию используется внутренний `http://supervisor/core` с автоматическим токеном Supervisor (долгосрочный токен нужен только если подключаетесь к внешнему HA).
5. Нажмите **Запустить**.

## Порты

| Порт | Назначение |
|---|---|
| `9090` | Полнодуплексный аудио-мост TCP для `pulsar-max` |
| `9091` | HTTP REST API (`/api/state`, `/api/setup`, таймеры, будильники, музыка) |
| `8443` | Same-origin HTTPS-прокси для мобильного PWA и `/ca.crt` |

## Дополнительно

- Локальный сертификат CA автоматически создаётся в `/data/tls/ca.crt` — скачайте его по адресу `https://<IP_HA>:8443/ca.crt` и установите на телефон.
- Будильники, таймеры и отложенные задачи сохраняются в `/data/` и переживают перезапуски и обновления аддона.
- Персональный `system_prompt_local.txt` (необязательно) можно положить через SSH/Samba в `/data/`.
