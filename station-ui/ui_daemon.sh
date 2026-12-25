#!/system/bin/sh
export TZ=MSK-3
BASE=/data/station-ui
ST=$BASE/state
BB=/odm/bin/busybox
mkdir -p "$ST"

[ -f "$ST/display_mode" ] || echo "auto" > "$ST/display_mode"
[ -f "$ST/sbright" ] || echo "auto" > "$ST/sbright"
[ -f "$ST/cstyle" ] || echo "classic" > "$ST/cstyle"
[ -f "$ST/hstyle" ] || echo "heart" > "$ST/hstyle"
[ -f "$ST/nightlight" ] || echo "0" > "$ST/nightlight"
[ -f "$ST/ring_rgb" ] || echo "255,110,20" > "$ST/ring_rgb"
[ -f "$ST/ring_bright" ] || echo "100" > "$ST/ring_bright"
[ -f "$ST/ocean" ] || echo "0" > "$ST/ocean"
[ -f "$ST/sound" ] || echo "ocean" > "$ST/sound"
[ -f "$ST/volume" ] || echo "60" > "$ST/volume"
[ -f "$ST/sunrise_ts" ] || echo "0" > "$ST/sunrise_ts"
[ -f "$ST/goodnight" ] || echo "0" > "$ST/goodnight"
[ -f "$ST/room_temp" ] || echo "--" > "$ST/room_temp"
[ -f "$ST/out_temp" ] || echo "--" > "$ST/out_temp"
[ -f "$ST/weather_icon" ] || echo "cloud" > "$ST/weather_icon"

freeze_bootanim() {
    $BB pkill -STOP quasar_launcher2 2>/dev/null || true
    for p in $(pgrep maind 2>/dev/null); do
        cmdl=$(cat /proc/$p/cmdline 2>/dev/null | tr '\0' ' ')
        case "$cmdl" in
            *yandexstation_2*|*updatesd*|*telemetry*|*fluent-bitd*)
                kill -STOP "$p" 2>/dev/null || true
                ;;
        esac
    done
}

ring_fill() {
    r=$1; g=$2; b=$3
    hx=$($BB printf '\\x%02x\\x%02x\\x%02x' "$b" "$g" "$r")
    pat=""
    i=0
    while [ "$i" -lt 24 ]; do
        pat="${pat}${hx}"
        i=$((i + 1))
    done
    $BB printf '%b' "$pat" > /dev/graphics/fb5 2>/dev/null || true
}

sync_time() {
    $BB ntpd -n -q -p 162.159.200.1 -p 216.239.35.0 -p 192.168.2.1 >/dev/null 2>&1 &
}

sync_time
tick=0
prev_ring=""
fps=10
sleep_us=100000
half_fps=5

while true; do
    if [ $((tick % half_fps)) -eq 0 ]; then
        sec=$($BB date +%s)
        if [ $((tick % (fps * 10))) -eq 0 ]; then
            freeze_bootanim
        fi
        now_y=$($BB date +%Y 2>/dev/null || echo 2022)
        if [ "$now_y" -lt 2025 ] 2>/dev/null && [ $((sec % 60)) -lt 2 ]; then
            sync_time
        elif [ $((sec % 3600)) -lt 2 ] && [ "$tick" -gt 20 ]; then
            sync_time
        fi

        fps=$(cat "$ST/fps" 2>/dev/null || echo 10)
        case "$fps" in
            10|15|20|25) ;;
            *) fps=10 ;;
        esac
        sleep_us=$((1000000 / fps))
        half_fps=$((fps / 2))
        [ "$half_fps" -lt 1 ] && half_fps=1

        now_h=$($BB date +%H | $BB sed 's/^0//')
        [ -z "$now_h" ] && now_h=12
        hm=$($BB date +%H:%M)

        sb=$(cat "$ST/sbright" 2>/dev/null || echo auto)
        if [ "$sb" != "auto" ] && [ "$sb" -ge 5 ] 2>/dev/null && [ "$sb" -le 100 ] 2>/dev/null; then
            bright=$sb
        else
            raw_lux=50
            if [ -r /sys/bus/iio/devices/iio:device0/in_intensity_raw ]; then
                raw_lux=$(cat /sys/bus/iio/devices/iio:device0/in_intensity_raw 2>/dev/null || echo 50)
            fi
            gn=$(cat "$ST/goodnight" 2>/dev/null || echo 0)
            if [ "$gn" = "1" ] || [ "$raw_lux" -le 3 ] 2>/dev/null || [ "$now_h" -ge 22 ] || [ "$now_h" -lt 7 ]; then
                bright=14
            elif [ "$raw_lux" -le 15 ] 2>/dev/null; then
                bright=35
            else
                bright=65
            fi
        fi

        hstyle=$(cat "$ST/hstyle" 2>/dev/null || echo heart)
        nstyle=$(cat "$ST/nstyle" 2>/dev/null || echo crescent)
        sstyle=$(cat "$ST/sstyle" 2>/dev/null || echo corona)
        ic=$(cat "$ST/weather_icon" 2>/dev/null || echo "cloud")
        rt=$(cat "$ST/room_temp" 2>/dev/null || echo "23")
        ot=$(cat "$ST/out_temp" 2>/dev/null || echo "-2")
        nm=$(cat "$ST/night_mode" 2>/dev/null || echo "auto")
        is_night=0
        if [ "$nm" = "night" ]; then
            is_night=1
        elif [ "$nm" = "auto" ] && { [ "$now_h" -ge 22 ] || [ "$now_h" -lt 7 ]; }; then
            is_night=1
        fi
        dmode=$(cat "$ST/display_mode" 2>/dev/null || echo auto)
    fi

    # 1. Screen (/dev/graphics/fb4)
    if [ "$dmode" = "off" ]; then
        if [ $((tick % (fps * 5))) -eq 0 ]; then
            frame=$($BB awk -v mode=off -f "$BASE/render.awk")
            $BB printf '%b' "$frame" > /dev/graphics/fb4 2>/dev/null || true
        fi
    elif [ "$dmode" = "weather_test" ]; then
        frame=$($BB awk -v mode=weather_test -v out="$ot" -v room="$rt" -v icon="$ic" -v night="$is_night" -v nstyle="$nstyle" -v tick="$tick" -v sec="$sec" -v fps="$fps" -v bright="$bright" -f "$BASE/render.awk")
        $BB printf '%b' "$frame" > /dev/graphics/fb4 2>/dev/null || true
    elif [ "$dmode" = "clock" ]; then
        frame=$($BB awk -v mode=clock -v text="$hm" -v icon="$ic" -v night="$is_night" -v nstyle="$nstyle" -v sstyle="$sstyle" -v tick="$tick" -v sec="$sec" -v fps="$fps" -v bright="$bright" -f "$BASE/render.awk")
        $BB printf '%b' "$frame" > /dev/graphics/fb4 2>/dev/null || true
    else
        phase=$((sec % 18))
        if [ "$phase" -lt 10 ]; then
            sc_mode="clock"; sc_txt="$hm"
        elif [ "$phase" -lt 14 ] && [ "$rt" != "--" ]; then
            sc_mode="room"; sc_txt="${rt}d"
        elif [ "$phase" -ge 14 ] && [ "$ot" != "--" ]; then
            sc_mode="out"; sc_txt="${ot}d"
        else
            sc_mode="clock"; sc_txt="$hm"
        fi
        frame=$($BB awk -v mode="$sc_mode" -v text="$sc_txt" -v icon="$ic" -v night="$is_night" -v nstyle="$nstyle" -v sstyle="$sstyle" -v hstyle="$hstyle" -v tick="$tick" -v sec="$sec" -v fps="$fps" -v bright="$bright" -f "$BASE/render.awk")
        $BB printf '%b' "$frame" > /dev/graphics/fb4 2>/dev/null || true
    fi

    # 2. Ring (/dev/graphics/fb5) check every 0.5s
    if [ $((tick % half_fps)) -eq 0 ]; then
        sr_ts=$(cat "$ST/sunrise_ts" 2>/dev/null || echo 0)
        nl=$(cat "$ST/nightlight" 2>/dev/null || echo 0)
        if [ "$sr_ts" -gt 0 ] 2>/dev/null; then
            now_s=$($BB date +%s)
            el=$((now_s - sr_ts))
            if [ "$el" -lt 0 ]; then el=0; fi
            if [ "$el" -ge 600 ]; then
                ring_fill 255 210 140
                prev_ring="sunrise_done"
            else
                r=$((10 + (245 * el) / 600))
                g=$(( (210 * el * el) / (600 * 600) ))
                b=$(( (140 * el * el) / (600 * 600) ))
                ring_fill "$r" "$g" "$b"
                prev_ring="sunrise"
            fi
        elif [ "$nl" = "1" ]; then
            rgb=$(cat "$ST/ring_rgb" 2>/dev/null || echo "255,110,20")
            rb=$(cat "$ST/ring_bright" 2>/dev/null || echo "100")
            sig="nl:${rgb}:${rb}"
            if [ "$prev_ring" != "$sig" ]; then
                IFS=, read -r cr cg cb <<EOF
$rgb
EOF
                rr=$(( (cr * rb) / 100 ))
                gg=$(( (cg * rb) / 100 ))
                bb=$(( (cb * rb) / 100 ))
                ring_fill "$rr" "$gg" "$bb"
                prev_ring="$sig"
            fi
        else
            if [ "$prev_ring" != "off" ] && [ -n "$prev_ring" ]; then
                ring_fill 0 0 0
            fi
            prev_ring="off"
        fi
    fi

    tick=$((tick + 1))
    $BB usleep "$sleep_us"
done
