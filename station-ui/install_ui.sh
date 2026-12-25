#!/system/bin/sh
set -e
mkdir -p /data/station-ui/www/cgi-bin /data/station-ui/state
cp /data/local/tmp/ui_stage/ocean.wav /data/station-ui/ocean.wav
cp /data/local/tmp/ui_stage/ocean.dex /data/station-ui/ocean.dex
cp /data/local/tmp/ui_stage/render.awk /data/station-ui/render.awk
cp /data/local/tmp/ui_stage/ui_daemon.sh /data/station-ui/ui_daemon.sh
cp /data/local/tmp/ui_stage/ocean_loop.sh /data/station-ui/ocean_loop.sh
cp /data/local/tmp/ui_stage/start.sh /data/station-ui/start.sh
cp /data/local/tmp/ui_stage/www/index.html /data/station-ui/www/index.html
cp /data/local/tmp/ui_stage/www/cgi-bin/api /data/station-ui/www/cgi-bin/api
chmod 755 /data/station-ui/ui_daemon.sh /data/station-ui/ocean_loop.sh /data/station-ui/start.sh /data/station-ui/www/cgi-bin/api
chmod 644 /data/station-ui/ocean.wav /data/station-ui/render.awk /data/station-ui/www/index.html

mount -o rw,remount /odm
cat << 'EOF' > /odm/etc/init/station-ui.rc
service station_ui /system/bin/sh /data/station-ui/start.sh
    class main
    user root
    group root shell
    seclabel u:r:vendor_init:s0
    oneshot
    disabled

on property:sys.boot_completed=1
    start station_ui
EOF
chown 0:0 /odm/etc/init/station-ui.rc
chmod 644 /odm/etc/init/station-ui.rc
chcon u:object_r:vendor_configs_file:s0 /odm/etc/init/station-ui.rc 2>/dev/null || true
mount -o ro,remount /odm

/system/bin/sh /data/station-ui/start.sh
sleep 2
echo "UI_DAEMON=$(/odm/bin/busybox pgrep -f ui_daemon.sh || echo none)"
echo "HTTPD=$(/odm/bin/busybox pgrep -f 'httpd -p 8088' || echo none)"
