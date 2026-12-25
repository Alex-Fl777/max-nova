#!/system/bin/sh
BASE=/data/station-ui
BB=/odm/bin/busybox

$BB pkill -STOP quasar_launcher2 2>/dev/null || true
$BB pkill -STOP maind 2>/dev/null || true
$BB pkill -f "$BASE/ui_daemon.sh" 2>/dev/null || true
$BB pkill -f "httpd -p 8088" 2>/dev/null || true

$BB nohup /system/bin/sh "$BASE/ui_daemon.sh" >/data/local/tmp/station_ui.log 2>&1 &
$BB httpd -p 8088 -h "$BASE/www"
