#!/system/bin/sh
BASE=/data/station-ui
ST=$BASE/state
export ANDROID_ASSETS=/system/app
export ANDROID_DATA=/data
export ANDROID_ROOT=/system
export BOOTCLASSPATH=$(/odm/bin/busybox grep 'BOOTCLASSPATH' /init.environ.rc | /odm/bin/busybox awk '{print $3}')
export SYSTEMSERVERCLASSPATH=/system/framework/services.jar:/system/framework/ethernet-service.jar:/system/framework/wifi-service.jar:/system/framework/com.android.location.provider.jar
export CLASSPATH=$BASE/ocean.dex

find_sound() {
    name="$1"
    for ext in mp3 ogg m4a opus flac aac wav; do
        cand="$BASE/sounds/${name}.${ext}"
        if [ -f "$cand" ]; then
            echo "$cand"
            return 0
        fi
    done
    if [ -f "$BASE/ocean.wav" ]; then
        echo "$BASE/ocean.wav"
        return 0
    fi
    return 1
}

while [ "$(cat "$ST/ocean" 2>/dev/null)" = "1" ]; do
    snd=$(cat "$ST/sound" 2>/dev/null || echo ocean)
    media=$(find_sound "$snd")
    if [ -z "$media" ]; then
        sleep 1
        continue
    fi
    runcon u:r:shell:s0 /system/bin/app_process /system/bin OceanPlay "$media" "$ST/volume" "$ST/ocean" >/data/local/tmp/ocean.log 2>&1 || sleep 1
done
