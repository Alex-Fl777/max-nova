# Renders 25x16 monochrome-white frames (RGB888) as \xRR\xGG\xBB escape strings for busybox printf '%b'
# Supports variable fps (10, 15, 20, 25) via -v fps=10 (normalizes animation speed to real time).

BEGIN {
    W = 25; H = 16
    if (fps == "" || fps < 1) fps = 10
    if (sec == "") sec = int(tick / fps)
    # Normalized 10Hz-equivalent tick for consistent animation speed across 10/15/20/25 fps
    ntk = tick * 10.0 / fps

    # 4x7 classic font
    g4["0",0]="0110"; g4["0",1]="1001"; g4["0",2]="1001"; g4["0",3]="1001"; g4["0",4]="1001"; g4["0",5]="1001"; g4["0",6]="0110"
    g4["1",0]="0010"; g4["1",1]="0110"; g4["1",2]="0010"; g4["1",3]="0010"; g4["1",4]="0010"; g4["1",5]="0010"; g4["1",6]="0111"
    g4["2",0]="0110"; g4["2",1]="1001"; g4["2",2]="0001"; g4["2",3]="0010"; g4["2",4]="0100"; g4["2",5]="1000"; g4["2",6]="1111"
    g4["3",0]="1110"; g4["3",1]="0001"; g4["3",2]="0001"; g4["3",3]="0110"; g4["3",4]="0001"; g4["3",5]="0001"; g4["3",6]="1110"
    g4["4",0]="1001"; g4["4",1]="1001"; g4["4",2]="1001"; g4["4",3]="1111"; g4["4",4]="0001"; g4["4",5]="0001"; g4["4",6]="0001"
    g4["5",0]="1111"; g4["5",1]="1000"; g4["5",2]="1110"; g4["5",3]="0001"; g4["5",4]="0001"; g4["5",5]="1001"; g4["5",6]="0110"
    g4["6",0]="0110"; g4["6",1]="1000"; g4["6",2]="1110"; g4["6",3]="1001"; g4["6",4]="1001"; g4["6",5]="1001"; g4["6",6]="0110"
    g4["7",0]="1111"; g4["7",1]="0001"; g4["7",2]="0010"; g4["7",3]="0100"; g4["7",4]="0100"; g4["7",5]="0100"; g4["7",6]="0100"
    g4["8",0]="0110"; g4["8",1]="1001"; g4["8",2]="1001"; g4["8",3]="0110"; g4["8",4]="1001"; g4["8",5]="1001"; g4["8",6]="0110"
    g4["9",0]="0110"; g4["9",1]="1001"; g4["9",2]="1001"; g4["9",3]="0111"; g4["9",4]="0001"; g4["9",5]="0001"; g4["9",6]="0110"
    g4["-",0]="0000"; g4["-",1]="0000"; g4["-",2]="0000"; g4["-",3]="1110"; g4["-",4]="0000"; g4["-",5]="0000"; g4["-",6]="0000"
    g4["+",0]="0000"; g4["+",1]="0100"; g4["+",2]="0100"; g4["+",3]="1110"; g4["+",4]="0100"; g4["+",5]="0100"; g4["+",6]="0000"
    g4["d",0]="0110"; g4["d",1]="1001"; g4["d",2]="0110"; g4["d",3]="0000"; g4["d",4]="0000"; g4["d",5]="0000"; g4["d",6]="0000"
    g4[":",0]="0000"; g4[":",1]="0100"; g4[":",2]="0100"; g4[":",3]="0000"; g4[":",4]="0100"; g4[":",5]="0100"; g4[":",6]="0000"
    g4["?",0]="0110"; g4["?",1]="1001"; g4["?",2]="0010"; g4["?",3]="0100"; g4["?",4]="0100"; g4["?",5]="0000"; g4["?",6]="0100"

    gw4["0"]=4; gw4["1"]=4; gw4["2"]=4; gw4["3"]=4; gw4["4"]=4; gw4["5"]=4; gw4["6"]=4; gw4["7"]=4; gw4["8"]=4; gw4["9"]=4
    gw4["-"]=3; gw4["+"]=3; gw4["d"]=3; gw4[":"]=3; gw4["?"]=4

    for (y = 0; y < H; y++)
        for (x = 0; x < W; x++) pv[x,y] = 0

    if (bright < 5) bright = 5
    if (bright > 100) bright = 100
    sc = bright / 100.0

    if (mode == "off") { emit_frame(); exit 0 }

    if (mode == "clock") {
        clk_v = int(255 * sc)
        if (night == 1) {
            draw_night_sky(icon, ntk, sc, nstyle)
            clk_v = int(160 * sc)
        } else {
            draw_day_weather(icon, ntk, sc, sstyle)
            if (icon == "storm" && ((int(ntk) % 35) < 2)) clk_v = int(125 * sc)
        }
        draw_text(text, 9, clk_v)
    } else if (mode == "room") {
        if (hstyle == "therm") {
            setg(3,4, int(180*sc)); setg(3,5, int(180*sc)); setg(3,6, int(220*sc)); setg(3,7, int(255*sc))
            for (x=2; x<=4; x++) { setg(x,8, int(255*sc)); setg(x,9, int(255*sc)) }
        } else if (hstyle == "house") {
            setg(3,4, int(255*sc)); setg(2,5, int(255*sc)); setg(4,5, int(255*sc))
            setg(1,6, int(255*sc)); setg(5,6, int(255*sc))
            for (x=2; x<=4; x++) { setg(x,7, int(200*sc)); setg(x,8, int(200*sc)); setg(x,9, int(200*sc)) }
            setg(3,8, int(60*sc))
        } else {
            setg(2,5, int(255*sc)); setg(4,5, int(255*sc))
            for (x=1; x<=5; x++) { setg(x,6, int(255*sc)); setg(x,7, int(255*sc)) }
            for (x=2; x<=4; x++) setg(x,8, int(255*sc))
            setg(3,9, int(255*sc))
        }
        draw_text_at(text, 8, 4, int(255*sc))
    } else if (mode == "out") {
        draw_mini_icon6(icon, 1, 5, ntk, sc)
        draw_text_at(text, 9, 4, int(255*sc))
    } else if (mode == "weather_test") {
        draw_mini_icon6(icon, 1, 1, ntk, sc)
        draw_text_at(out "d", 9, 1, int(255*sc))
        setg(2,10, int(255*sc)); setg(4,10, int(255*sc))
        for (x=1; x<=5; x++) { setg(x,11, int(230*sc)); setg(x,12, int(230*sc)) }
        for (x=2; x<=4; x++) setg(x,13, int(230*sc))
        setg(3,14, int(230*sc))
        draw_text_at(room "d", 9, 9, int(210*sc))
    }

    emit_frame()
}

function setg(x, y, v) {
    if (x >= 0 && x < W && y >= 0 && y < H) {
        if (v > 255) v = 255
        if (v < 0) v = 0
        if (v > pv[x,y]) pv[x,y] = int(v)
    }
}

function setg_occlude(x, y, v) {
    # Overwrites background (stars) so moon and clouds cleanly occlude them
    if (x >= 0 && x < W && y >= 0 && y < H) {
        if (v > 255) v = 255
        if (v < 0) v = 0
        pv[x,y] = int(v)
    }
}

function pingpong(t, span,   m) {
    m = int(t) % (2 * span)
    return (m <= span) ? m : (2 * span - m)
}

function draw_cloud_shape(cx, cy, v,   dx) {
    for (dx=-4; dx<=4; dx++) setg_occlude(cx+dx, cy+2, v)
    for (dx=-5; dx<=5; dx++) setg_occlude(cx+dx, cy+1, v)
    for (dx=-3; dx<=3; dx++) setg_occlude(cx+dx, cy, v)
    for (dx=-1; dx<=1; dx++) setg_occlude(cx+dx, cy-1, v)
}

function draw_small_cloud(cx, cy, v,   dx) {
    # Compact cloud for night mode
    for (dx=-3; dx<=3; dx++) setg_occlude(cx+dx, cy+1, v)
    for (dx=-2; dx<=2; dx++) setg_occlude(cx+dx, cy, v)
    setg_occlude(cx, cy-1, v)
}

function draw_star_pulse(sx, sy, phase, sc,   lvl, glow) {
    phase = int(phase)
    lvl = 0; glow = 0
    if (phase == 10 || phase == 22) { lvl = int(50*sc) }
    else if (phase == 11 || phase == 21) { lvl = int(95*sc) }
    else if (phase == 12 || phase == 20) { lvl = int(145*sc); glow = int(35*sc) }
    else if (phase == 13 || phase == 19) { lvl = int(195*sc); glow = int(65*sc) }
    else if (phase == 14 || phase == 18) { lvl = int(235*sc); glow = int(105*sc) }
    else if (phase >= 15 && phase <= 17) { lvl = 255; glow = int(145*sc) }

    if (lvl > 0) setg(sx, sy, lvl)
    if (glow > 0) {
        setg(sx-1,sy, glow); setg(sx+1,sy, glow); setg(sx,sy-1, glow); setg(sx,sy+1, glow)
    }
}

function draw_crescent_moon(mx, mv) {
    # Clear dark inner shadow of crescent first so stars don't shine through the dark side!
    setg_occlude(mx+2, 2, 0); setg_occlude(mx+3, 2, 0)
    setg_occlude(mx+1, 3, 0); setg_occlude(mx+2, 3, 0); setg_occlude(mx+3, 3, 0)
    setg_occlude(mx+1, 4, 0); setg_occlude(mx+2, 4, 0); setg_occlude(mx+3, 4, 0)
    setg_occlude(mx+2, 5, 0); setg_occlude(mx+3, 5, 0)

    setg_occlude(mx+1, 1, mv); setg_occlude(mx+2, 1, mv); setg_occlude(mx+3, 1, mv*0.5)
    setg_occlude(mx,   2, mv); setg_occlude(mx+1, 2, mv)
    setg_occlude(mx,   3, mv)
    setg_occlude(mx,   4, mv)
    setg_occlude(mx,   5, mv); setg_occlude(mx+1, 5, mv)
    setg_occlude(mx+1, 6, mv); setg_occlude(mx+2, 6, mv); setg_occlude(mx+3, 6, mv*0.5)
}

function draw_full_moon(mx, mv,   x, y) {
    # Round 5x5 anti-aliased full moon (occludes stars behind it)
    for (y=2; y<=4; y++) for (x=mx+1; x<=mx+3; x++) setg_occlude(x, y, mv)
    setg_occlude(mx+1, 1, mv*0.7); setg_occlude(mx+2, 1, mv); setg_occlude(mx+3, 1, mv*0.7)
    setg_occlude(mx+1, 5, mv*0.7); setg_occlude(mx+2, 5, mv); setg_occlude(mx+3, 5, mv*0.7)
    setg_occlude(mx,   2, mv*0.7); setg_occlude(mx,   3, mv); setg_occlude(mx,   4, mv*0.7)
    setg_occlude(mx+4, 2, mv*0.7); setg_occlude(mx+4, 3, mv); setg_occlude(mx+4, 4, mv*0.7)
}

function draw_night_sky(ic, tk, sc, ns,   mx, mv, dim, cx1, cx2) {
    # 1. Fixed stars first (so moon & clouds drawn next cleanly occlude them!)
    dim = 32 * sc
    setg(2, 6, dim); setg(11, 2, dim); setg(22, 6, dim)
    draw_star_pulse(5, 2, tk % 45, sc)
    draw_star_pulse(19, 3, (tk + 20) % 55, sc)

    # 2. Moon (drifts smoothly; occludes stars)
    mx = (int(tk / 8) % 29) - 4
    mv = 135 * sc
    if (ns == "full") {
        draw_full_moon(mx, mv)
    } else {
        draw_crescent_moon(mx, mv)
    }

    # 3. Night cloud if nstyle == "clouds" (single cloud alternating same/opposite direction, mostly separated from moon)
    if (ns == "clouds") {
        cx1 = pingpong(int(tk / 11) + 18, 26) - 2
        draw_small_cloud(cx1, 5, 95 * sc)
    }

    # 4. Night precipitation overlay
    if (ic == "snow") draw_snow_field(tk, sc, 0)
    else if (ic == "rain") draw_rain_field(tk, sc, 0)
}

function ray_lvl(idx, active, sc,   d) {
    d = (idx - active + 8) % 8
    if (d == 0) return int(250 * sc)
    if (d == 1 || d == 7) return int(155 * sc)
    return int(55 * sc)
}

function draw_sun_corona(cx, cy, tk, sc,   x, y, act) {
    # Large round 5x5 anti-aliased sun disk + rotating 8-ray corona
    for (y=cy-1; y<=cy+1; y++)
        for (x=cx-1; x<=cx+1; x++) setg(x, y, int(250*sc))
    setg(cx-2, cy, int(175*sc)); setg(cx+2, cy, int(175*sc))
    setg(cx, cy-2, int(175*sc)); setg(cx, cy+2, int(175*sc))
    setg(cx-2, cy-1, int(90*sc)); setg(cx+2, cy-1, int(90*sc))
    setg(cx-2, cy+1, int(90*sc)); setg(cx+2, cy+1, int(90*sc))
    setg(cx-1, cy-2, int(90*sc)); setg(cx+1, cy-2, int(90*sc))
    setg(cx-1, cy+2, int(90*sc)); setg(cx+1, cy+2, int(90*sc))

    act = int(tk / 2) % 8
    setg(cx,   cy-3, ray_lvl(0, act, sc))
    setg(cx+2, cy-2, ray_lvl(1, act, sc))
    setg(cx+3, cy,   ray_lvl(2, act, sc))
    setg(cx+2, cy+2, ray_lvl(3, act, sc))
    setg(cx,   cy+3, ray_lvl(4, act, sc))
    setg(cx-2, cy+2, ray_lvl(5, act, sc))
    setg(cx-3, cy,   ray_lvl(6, act, sc))
    setg(cx-2, cy-2, ray_lvl(7, act, sc))
}

function draw_sun_horizon(tk, sc,   x, y, ph, v_core, v_ray, r1, r2) {
    # Rising sun semi-circle at y=5..7 with soft fan of rays
    v_core = 240 * sc
    for (x=10; x<=14; x++) setg(x, 7, v_core)
    for (x=10; x<=14; x++) setg(x, 6, v_core)
    for (x=11; x<=13; x++) setg(x, 5, int(190*sc))
    ph = int(tk / 3) % 4
    r1 = (ph == 0 || ph == 1) ? int(190*sc) : int(85*sc)
    r2 = (ph == 2 || ph == 3) ? int(190*sc) : int(85*sc)
    setg(12, 2, r1); setg(12, 3, int(130*sc))
    setg(8,  3, r2); setg(9,  4, int(130*sc))
    setg(16, 3, r2); setg(15, 4, int(130*sc))
    setg(6,  6, r1); setg(7,  6, int(110*sc))
    setg(18, 6, r1); setg(17, 6, int(110*sc))
}

function draw_sun_glow(tk, sc,   pulse, cx, cy, x, y, v_c, v_m, v_o) {
    # Soft breathing sun halo in upper-right corner (leaves sky clean)
    cx = 20; cy = 3
    pulse = pingpong(int(tk / 2), 10) / 10.0
    v_c = int((185 + 70 * pulse) * sc)
    v_m = int((95 + 85 * pulse) * sc)
    v_o = int((25 + 65 * pulse) * sc)
    for (y=cy-1; y<=cy+1; y++) for (x=cx-1; x<=cx+1; x++) setg(x, y, v_c)
    setg(cx-2, cy, v_m); setg(cx+2, cy, v_m); setg(cx, cy-2, v_m); setg(cx, cy+2, v_m)
    setg(cx-2, cy-1, v_o); setg(cx+2, cy-1, v_o); setg(cx-2, cy+1, v_o); setg(cx+2, cy+1, v_o)
    setg(cx-1, cy-2, v_o); setg(cx+1, cy-2, v_o); setg(cx-1, cy+2, v_o); setg(cx+1, cy+2, v_o)
    if (pulse > 0.4) {
        setg(cx-3, cy, v_o); setg(cx+3, cy, v_o); setg(cx, cy-3, v_o); setg(cx, cy+3, v_o)
    }
}

function draw_sun_sparkle(tk, sc,   x, y, p1, p2) {
    # Small corner sun + 2-3 gentle shimmering sunbeams/sparkles in open sky
    for (y=1; y<=3; y++) for (x=2; x<=4; x++) setg(x, y, int(235*sc))
    setg(3, 0, int(130*sc)); setg(3, 4, int(130*sc)); setg(1, 2, int(130*sc)); setg(5, 2, int(130*sc))
    p1 = int(tk) % 30
    p2 = (int(tk) + 14) % 36
    if (p1 >= 6 && p1 <= 14) setg(11, 2, int((255 - 25 * (p1 > 10 ? p1-10 : 10-p1)) * sc))
    if (p2 >= 8 && p2 <= 16) setg(18, 5, int((255 - 25 * (p2 > 12 ? p2-12 : 12-p2)) * sc))
    if ((int(tk / 4) % 5) == 0) setg(15, 1, int(140*sc))
}

function draw_day_weather(ic, tk, sc, ss,   cx1, cx2) {
    if (ic == "sun") {
        if (ss == "horizon") draw_sun_horizon(tk, sc)
        else if (ss == "glow") draw_sun_glow(tk, sc)
        else if (ss == "sparkle") draw_sun_sparkle(tk, sc)
        else draw_sun_corona(12, 3, tk, sc)
    } else if (ic == "partly") {
        # Rotating corona sun on left + drifting cloud on right
        draw_sun_corona(4, 3, tk, sc)
        cx1 = 12 + pingpong(int(tk / 3), 9)
        draw_small_cloud(cx1, 5, 195 * sc)
    } else if (ic == "cloud") {
        cx2 = 27 - (int(tk / 4) % 32)
        cx1 = (int(tk / 3) % 33) - 4
        draw_cloud_shape(cx2, 1, 75 * sc)
        draw_cloud_shape(cx1, 4, 200 * sc)
    } else if (ic == "rain") {
        draw_cloud_shape(12, 1, 130 * sc)
        draw_rain_field(tk, sc, 4)
    } else if (ic == "snow") {
        draw_snow_field(tk, sc, 0)
    } else if (ic == "storm") {
        if ((int(tk) % 35) < 2) {
            draw_cloud_shape(12, 1, 165)
            setg(13,4, 255); setg(12,5, 255); setg(13,5, 255); setg(12,6, 255); setg(11,7, 255); setg(10,8, 255)
        } else {
            draw_cloud_shape(12, 1, 100 * sc)
            draw_rain_field(tk, sc, 4)
        }
    } else if (ic == "fog") {
        cx1 = 5 + pingpong(int(tk / 4), 14)
        cx2 = 19 - pingpong(int(tk / 3), 14)
        draw_mist_bank(cx1, 0, 95 * sc)
        draw_mist_bank(cx2, 3, 140 * sc)
        draw_mist_bank(5 + pingpong(int(tk / 5) + 7, 14), 6, 110 * sc)
    }
}

function draw_mist_bank(cx, cy, v,   dx) {
    for (dx=-5; dx<=5; dx++) {
        if (dx >= -2 && dx <= 2) { setg(cx+dx, cy, v); setg(cx+dx, cy+1, v*0.7) }
        else if (dx >= -4 && dx <= 4) { setg(cx+dx, cy, v*0.65); setg(cx+dx, cy+1, v*0.4) }
        else { setg(cx+dx, cy, v*0.3) }
    }
}

function draw_rain_field(tk, sc, ystart,   i, rx, ry, v, step) {
    v = 195 * sc
    step = int(tk / 2)
    for (i = 0; i < 6; i++) {
        rx = (2 + i*4 + (step % 2)) % W
        ry = ystart + ((step + i*2) % (8 - ystart))
        if (ry <= 6) {
            setg(rx, ry, v)
            setg(rx-1, ry+1, v*0.7)
        }
    }
}

function draw_snow_field(tk, sc, ystart,   i, sx, sy, v, v2, step) {
    v = 225 * sc; v2 = 110 * sc
    step = int(tk / 4)
    for (i = 0; i < 3; i++) {
        sx = (4 + i*8 + ((step+i)%3 - 1)) % W
        sy = ystart + 1 + ((step + i*3) % 6)
        setg(sx, sy, v)
        setg(sx-1, sy, v2); setg(sx+1, sy, v2)
        setg(sx, sy-1, v2); setg(sx, sy+1, v2)
    }
    for (i = 0; i < 4; i++) {
        sx = (1 + i*6 + (step % 2)) % W
        sy = ystart + ((step + i*2 + 2) % 7)
        setg(sx, sy, v2)
    }
}

function draw_mini_icon6(ic, x0, y0, tk, sc,   v, v2, x, y, off) {
    v = 240 * sc; v2 = 120 * sc
    if (ic == "sun") {
        for (y=y0+1; y<=y0+3; y++) for (x=x0+2; x<=x0+4; x++) setg(x,y, v)
        setg(x0, y0+2, v2); setg(x0+6, y0+2, v2)
        setg(x0+3, y0, v2); setg(x0+3, y0+4, v2)
    } else if (ic == "partly") {
        setg(x0+1,y0+1, v); setg(x0+2,y0+1, v); setg(x0+1,y0+2, v); setg(x0+2,y0+2, v)
        for (x=x0+2; x<=x0+5; x++) setg(x,y0+3, v2)
        for (x=x0+1; x<=x0+6; x++) setg(x,y0+4, v2)
    } else if (ic == "rain") {
        for (x=x0+1; x<=x0+4; x++) setg(x,y0+1, v2)
        for (x=x0; x<=x0+5; x++) setg(x,y0+2, v2)
        off = int(tk / 3) % 2
        setg(x0+1-off, y0+3+off, v); setg(x0+4-off, y0+3+off, v)
    } else if (ic == "snow") {
        setg(x0+3,y0, v); setg(x0+3,y0+4, v); setg(x0+1,y0+2, v); setg(x0+5,y0+2, v); setg(x0+3,y0+2, v)
        setg(x0+2,y0+1, v2); setg(x0+4,y0+1, v2); setg(x0+2,y0+3, v2); setg(x0+4,y0+3, v2)
    } else if (ic == "storm") {
        for (x=x0+1; x<=x0+4; x++) setg(x,y0+1, v2)
        for (x=x0; x<=x0+5; x++) setg(x,y0+2, v2)
        setg(x0+3,y0+3, 255); setg(x0+2,y0+4, 255); setg(x0+3,y0+5, 255)
    } else if (ic == "fog") {
        for (x=x0; x<=x0+5; x++) { setg(x,y0+2, v2); setg(x,y0+4, v) }
    } else {
        setg(x0+2,y0+1, v); setg(x0+3,y0+1, v)
        for (x=x0+1; x<=x0+4; x++) setg(x,y0+2, v)
        for (x=x0; x<=x0+5; x++) setg(x,y0+3, v)
    }
}

function draw_glyph4(ch, x0, y0, v,   row, col, s) {
    for (row = 0; row < 7; row++) {
        s = g4[ch, row]
        for (col = 0; col < gw4[ch]; col++)
            if (substr(s, col+1, 1) == "1") setg(x0+col, y0+row, v)
    }
}

function text_width(t,   i, c, w) {
    w = 0
    for (i = 1; i <= length(t); i++) {
        c = substr(t, i, 1)
        w += (c in gw4 ? gw4[c] : 4)
        if (i < length(t)) w += 1
    }
    return w
}

function draw_text(t, y0, v,   tw, x0) {
    tw = text_width(t); x0 = int((W - tw) / 2)
    draw_text_at(t, x0, y0, v)
}

function draw_text_at(t, x0, y0, v,   i, c, x) {
    x = x0
    for (i = 1; i <= length(t); i++) {
        c = substr(t, i, 1)
        if (c == ":" && (sec % 2) == 1) { x += gw4[c] + 1; continue }
        if (c in gw4) { draw_glyph4(c, x, y0, v); x += gw4[c] + 1 }
    }
}

function emit_frame(   y, x, line, v) {
    line = ""
    for (y = 0; y < H; y++)
        for (x = 0; x < W; x++) {
            v = pv[x,y]
            line = line sprintf("\\x%02x\\x%02x\\x%02x", v, v, v)
        }
    printf "%s", line
}
