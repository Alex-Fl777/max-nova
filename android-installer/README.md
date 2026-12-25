# MaxNova Installer (Android APK)

Лёгкий **Direct LAN** установщик для **уже рутованной** Яндекс Станции Макс (`YNDX-00052` / `YNDX-00053`):
- **НЕ требует root или Shizuku на телефоне**;
- **НЕ перезаписывает системные разделы** (`system`/`vendor`/`boot`/`odm`);
- Подключается к Станции по SSH (`root@IP:2222`), скачивает артефакты с GitHub Releases (или зеркала), проверяет **SHA-256**, делает `.bak`-бэкапы и ставит всё в `/data/`;
- Имеет кнопку **«Откатить (.bak)»** для мгновенного возврата предыдущей версии.

## Сборка

Собирается автоматически в GitHub Actions (`.github/workflows/release.yml` → `MaxNovaInstaller.apk`) либо локально:

```bash
cd android-installer
gradle assembleDebug
```
