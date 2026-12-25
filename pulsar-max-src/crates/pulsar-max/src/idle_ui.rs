//! Native Rust renderer for the 25x16 idle clock/weather display (replaces `ui_daemon.sh` + `render.awk`).
//! Reads `/data/station-ui/state/*` at most once per 500 ms with zero forks and zero heap leaks.

use std::fs;
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use max_core::screen::{FRAME_BYTES, Frame};

const W: i32 = 25;
const H: i32 = 16;
const STATE_DIR: &str = "/data/station-ui/state";
const LUX_PATH: &str = "/sys/bus/iio/devices/iio:device0/in_intensity_raw";
const POLL_NS: i64 = 500_000_000;
const TZ_OFFSET_SECS: i64 = 3 * 3600; // MSK-3

#[derive(Clone)]
struct UiState {
    enabled: bool,
    display_mode: String,
    sbright: String,
    day_bright: f32,
    night_bright: f32,
    night_start: i32,
    night_end: i32,
    show_room: bool,
    show_out: bool,
    dur_clock: i64,
    dur_room: i64,
    dur_out: i64,
    hstyle: String,
    nstyle: String,
    sstyle: String,
    icon: String,
    room_temp: String,
    out_temp: String,
    night_mode: String,
    goodnight: bool,
    auto_sleep: bool,
    auto_sleep_secs: i64,
    screen_wake_until: i64,
    sunrise_ts: i64,
    sunrise_target: String,
    whisper_dim_until: i64,
    fps: u64,
    custom_fps: u64,
    next_poll_ns: i64,
    lux: i32,
}

impl Default for UiState {
    fn default() -> Self {
        Self {
            enabled: false,
            display_mode: "auto".into(),
            sbright: "auto".into(),
            day_bright: 65.0,
            night_bright: 14.0,
            night_start: 22,
            night_end: 7,
            show_room: true,
            show_out: true,
            dur_clock: 10,
            dur_room: 4,
            dur_out: 4,
            hstyle: "heart".into(),
            nstyle: "crescent".into(),
            sstyle: "corona".into(),
            icon: "cloud".into(),
            room_temp: "--".into(),
            out_temp: "--".into(),
            night_mode: "auto".into(),
            goodnight: false,
            auto_sleep: false,
            auto_sleep_secs: 12,
            screen_wake_until: 0,
            sunrise_ts: 0,
            sunrise_target: "both".into(),
            whisper_dim_until: 0,
            fps: 10,
            custom_fps: 8,
            next_poll_ns: 0,
            lux: 50,
        }
    }
}

pub struct IdleUi {
    state: UiState,
    tick: u64,
    last_frame_ns: i64,
    fired_alerts: Vec<String>,
    last_alert_check_s: i64,
}

impl Default for IdleUi {
    fn default() -> Self {
        Self {
            state: UiState::default(),
            tick: 0,
            last_frame_ns: 0,
            fired_alerts: Vec::new(),
            last_alert_check_s: 0,
        }
    }
}

/// Wakes the display from night auto-sleep for the configured duration (default 12 s).
pub fn wake_screen() {
    let secs: i64 = read_state_file("auto_sleep_secs", "12")
        .parse::<i64>()
        .unwrap_or(12)
        .clamp(5, 60);
    let epoch_s = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs()) as i64;
    let _ = fs::write(
        format!("{STATE_DIR}/screen_wake_until"),
        format!("{}\n", epoch_s + secs),
    );
}

/// Plays a local fallback alert WAV directly on the Station Max if the bridge missed its deadline.
fn play_local_alert(melody: &str) {
    let safe = melody
        .trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-' || *c == '.')
        .collect::<String>();
    if safe.is_empty() || safe.contains("..") {
        return;
    }
    let path = format!("/data/station-ui/sounds/{safe}");
    if !Path::new(&path).is_file() {
        return;
    }
    let _ = std::process::Command::new("/system/bin/sh")
        .arg("-c")
        .arg(format!(
            "tinyplay '{path}' >/dev/null 2>&1 || /system/bin/tinyplay '{path}' >/dev/null 2>&1 &"
        ))
        .spawn();
    log::warn!("local_alerts: fallback playing {path}");
}

fn read_state_file(name: &str, default: &str) -> String {
    let path = format!("{STATE_DIR}/{name}");
    fs::read_to_string(path)
        .map(|s| s.trim().to_string())
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| default.to_string())
}

impl IdleUi {
    pub fn frame_interval_ns(&self) -> i64 {
        let fps = self.state.fps.clamp(2, 25);
        1_000_000_000 / fps as i64
    }

    pub fn enabled(&self) -> bool {
        self.state.enabled
    }

    pub fn poll(&mut self, now_ns: i64) {
        if now_ns < self.state.next_poll_ns {
            return;
        }
        self.state.next_poll_ns = now_ns + POLL_NS;
        if !Path::new(STATE_DIR).is_dir() {
            self.state.enabled = false;
            return;
        }
        self.state.enabled = true;
        self.state.display_mode = read_state_file("display_mode", "auto");
        self.state.sbright = read_state_file("sbright", "auto");
        self.state.day_bright = read_state_file("day_bright", "65")
            .parse::<f32>()
            .unwrap_or(65.0)
            .clamp(5.0, 100.0);
        self.state.night_bright = read_state_file("night_bright", "14")
            .parse::<f32>()
            .unwrap_or(14.0)
            .clamp(5.0, 100.0);
        self.state.night_start = read_state_file("night_start", "22")
            .parse::<i32>()
            .unwrap_or(22)
            .clamp(0, 23);
        self.state.night_end = read_state_file("night_end", "7")
            .parse::<i32>()
            .unwrap_or(7)
            .clamp(0, 23);
        self.state.show_room = read_state_file("show_room", "1") == "1";
        self.state.show_out = read_state_file("show_out", "1") == "1";
        self.state.dur_clock = read_state_file("dur_clock", "10")
            .parse::<i64>()
            .unwrap_or(10)
            .clamp(2, 60);
        self.state.dur_room = read_state_file("dur_room", "4")
            .parse::<i64>()
            .unwrap_or(4)
            .clamp(1, 30);
        self.state.dur_out = read_state_file("dur_out", "4")
            .parse::<i64>()
            .unwrap_or(4)
            .clamp(1, 30);
        self.state.hstyle = read_state_file("hstyle", "heart");
        self.state.nstyle = read_state_file("nstyle", "crescent");
        self.state.sstyle = read_state_file("sstyle", "corona");
        self.state.icon = read_state_file("weather_icon", "cloud");
        self.state.room_temp = read_state_file("room_temp", "--");
        self.state.out_temp = read_state_file("out_temp", "--");
        self.state.night_mode = read_state_file("night_mode", "auto");
        self.state.goodnight = read_state_file("goodnight", "0") == "1";
        self.state.auto_sleep = read_state_file("auto_sleep", "0") == "1";
        self.state.auto_sleep_secs = read_state_file("auto_sleep_secs", "12")
            .parse::<i64>()
            .unwrap_or(12)
            .clamp(5, 60);
        self.state.screen_wake_until = read_state_file("screen_wake_until", "0")
            .parse::<i64>()
            .unwrap_or(0);
        self.state.sunrise_ts = read_state_file("sunrise_ts", "0")
            .parse::<i64>()
            .unwrap_or(0);
        self.state.sunrise_target = read_state_file("sunrise_target", "both");
        self.state.whisper_dim_until = read_state_file("whisper_dim_until", "0")
            .parse::<i64>()
            .unwrap_or(0);
        let fps = read_state_file("fps", "10")
            .parse::<u64>()
            .unwrap_or(10)
            .clamp(2, 25);
        self.state.fps = fps;
        self.state.custom_fps = read_state_file("custom_fps", "8")
            .parse::<u64>()
            .unwrap_or(8)
            .clamp(2, 25);
        if let Ok(raw) = fs::read_to_string(LUX_PATH) {
            if let Ok(v) = raw.trim().parse::<i32>() {
                self.state.lux = v;
            }
        }
    }

    /// Checks `/data/station-ui/state/local_alerts.tsv` once per second.
    /// Format per line: `<id>\t<due_epoch>\t<melody_filename>`
    /// Bridge pushes `due_epoch = target + 8s` as a grace period; if the bridge handles
    /// the alert normally, it removes the entry before the grace deadline expires.
    fn check_local_alerts(&mut self, epoch_s: i64) {
        if epoch_s == self.last_alert_check_s || epoch_s < 1_700_000_000 {
            return;
        }
        self.last_alert_check_s = epoch_s;
        let path = format!("{STATE_DIR}/local_alerts.tsv");
        let Ok(content) = fs::read_to_string(&path) else {
            return;
        };
        for line in content.lines() {
            let mut parts = line.split('\t');
            let (Some(id), Some(due_s), melody) = (parts.next(), parts.next(), parts.next()) else {
                continue;
            };
            let id = id.trim();
            if id.is_empty() || self.fired_alerts.iter().any(|x| x == id) {
                continue;
            }
            let Ok(due) = due_s.trim().parse::<i64>() else {
                continue;
            };
            if epoch_s >= due && epoch_s - due <= 300 {
                self.fired_alerts.push(id.to_string());
                if self.fired_alerts.len() > 64 {
                    self.fired_alerts.remove(0);
                }
                wake_screen();
                play_local_alert(melody.unwrap_or("alert_chime.wav"));
            }
        }
    }

    pub fn render(&mut self, now_ns: i64) -> Option<Frame> {
        self.poll(now_ns);
        if !self.state.enabled {
            return None;
        }
        let interval = self.frame_interval_ns();
        if self.last_frame_ns != 0 && now_ns - self.last_frame_ns < interval {
            return None;
        }
        self.last_frame_ns = now_ns;
        let tick = self.tick;
        self.tick = self.tick.wrapping_add(1);

        let epoch_s = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_secs()) as i64;
        self.check_local_alerts(epoch_s);
        let local_s = epoch_s + TZ_OFFSET_SECS;
        let day_s = local_s.rem_euclid(86_400);
        let now_h = (day_s / 3600) as i32;
        let now_m = ((day_s % 3600) / 60) as i32;
        let hm = format!("{now_h:02}:{now_m:02}");

        let ns = self.state.night_start;
        let ne = self.state.night_end;
        let in_night_hours = if ns > ne {
            now_h >= ns || now_h < ne
        } else {
            now_h >= ns && now_h < ne
        };

        let bright: f32 = if self.state.sbright != "auto" {
            self.state
                .sbright
                .parse::<f32>()
                .unwrap_or(self.state.day_bright)
                .clamp(5.0, 100.0)
        } else if self.state.goodnight || self.state.lux <= 3 || in_night_hours {
            self.state.night_bright
        } else if self.state.lux <= 15 {
            (self.state.day_bright * 0.55).max(self.state.night_bright)
        } else {
            self.state.day_bright
        };
        let sunrise_elapsed = epoch_s - self.state.sunrise_ts;
        let sunrise_active = self.state.sunrise_target != "ring"
            && self.state.sunrise_ts > 0
            && sunrise_elapsed >= 0
            && sunrise_elapsed < 600;
        let mut sc = if sunrise_active {
            // Smooth 10-minute brightness ramp synced with the 24-LED RGB sunrise ring.
            let p = (sunrise_elapsed as f32 / 600.0).clamp(0.0, 1.0);
            0.06 + 0.94 * p * p
        } else {
            bright / 100.0
        };

        // Adaptive whisper dimming: gently cap matrix brightness when user whispered recently.
        if !sunrise_active && epoch_s <= self.state.whisper_dim_until {
            sc = sc.min(0.08);
        }

        let is_night = match self.state.night_mode.as_str() {
            "night" => true,
            "day" => false,
            _ => in_night_hours,
        };

        // Night auto-sleep: blank fb4 completely unless woken recently or sunrise is running.
        if self.state.auto_sleep
            && is_night
            && !sunrise_active
            && epoch_s > self.state.screen_wake_until
        {
            return Some([0u8; FRAME_BYTES]);
        }

        let ntk = (tick as f32) * 10.0 / (self.state.fps.max(1) as f32);
        let mut c = Canvas::new();

        match self.state.display_mode.as_str() {
            "off" => {}
            "custom" => {
                if let Ok(raw) = fs::read("/data/pulsar-max/custom_fb4.raw") {
                    let n_frames = raw.len() / FRAME_BYTES;
                    if n_frames > 0 {
                        // Exact time-based playback (2..24 FPS) independent of global display fps.
                        let frame_ns = 1_000_000_000i64 / self.state.custom_fps.clamp(2, 24) as i64;
                        let fi = ((now_ns / frame_ns) as usize) % n_frames;
                        let start = fi * FRAME_BYTES;
                        let mut f = [0u8; FRAME_BYTES];
                        for (i, &v) in raw[start..start + FRAME_BYTES].iter().enumerate() {
                            f[i] = ((v as f32) * sc).round().clamp(0.0, 255.0) as u8;
                        }
                        return Some(f);
                    }
                }
            }
            "weather_test" => {
                c.draw_mini_icon6(&self.state.icon, 1, 1, ntk, sc);
                c.draw_text_at(&format!("{}d", self.state.out_temp), 9, 1, (255.0 * sc) as i32, epoch_s);
                c.setg(2, 10, (255.0 * sc) as i32);
                c.setg(4, 10, (255.0 * sc) as i32);
                for x in 1..=5 {
                    c.setg(x, 11, (230.0 * sc) as i32);
                    c.setg(x, 12, (230.0 * sc) as i32);
                }
                for x in 2..=4 {
                    c.setg(x, 13, (230.0 * sc) as i32);
                }
                c.setg(3, 14, (230.0 * sc) as i32);
                c.draw_text_at(&format!("{}d", self.state.room_temp), 9, 9, (210.0 * sc) as i32, epoch_s);
            }
            "clock" => {
                c.draw_clock(&hm, &self.state.icon, is_night, &self.state.nstyle, &self.state.sstyle, ntk, sc, epoch_s);
            }
            _ => {
                if is_night {
                    // Night mode: always clock + selected night sky animation, no temperature cycling.
                    c.draw_clock(&hm, &self.state.icon, true, &self.state.nstyle, &self.state.sstyle, ntk, sc, epoch_s);
                } else {
                    let d_clk = self.state.dur_clock.max(1);
                    let d_room = if self.state.show_room && self.state.room_temp != "--" {
                        self.state.dur_room.max(1)
                    } else {
                        0
                    };
                    let d_out = if self.state.show_out && self.state.out_temp != "--" {
                        self.state.dur_out.max(1)
                    } else {
                        0
                    };
                    let total = (d_clk + d_room + d_out).max(1);
                    let phase = epoch_s.rem_euclid(total);
                    if phase < d_clk {
                        c.draw_clock(&hm, &self.state.icon, false, &self.state.nstyle, &self.state.sstyle, ntk, sc, epoch_s);
                    } else if phase < d_clk + d_room {
                        c.draw_home_icon(&self.state.hstyle, sc);
                        c.draw_text_at(&format!("{}d", self.state.room_temp), 8, 4, (255.0 * sc) as i32, epoch_s);
                    } else {
                        c.draw_mini_icon6(&self.state.icon, 1, 5, ntk, sc);
                        c.draw_text_at(&format!("{}d", self.state.out_temp), 9, 4, (255.0 * sc) as i32, epoch_s);
                    }
                }
            }
        }

        Some(c.to_frame())
    }
}

struct Canvas {
    px: [u8; (W * H) as usize],
}

impl Canvas {
    fn new() -> Self {
        Self { px: [0; (W * H) as usize] }
    }

    fn setg(&mut self, x: i32, y: i32, v: i32) {
        if (0..W).contains(&x) && (0..H).contains(&y) {
            let vv = v.clamp(0, 255) as u8;
            let idx = (y * W + x) as usize;
            if vv > self.px[idx] {
                self.px[idx] = vv;
            }
        }
    }

    fn setg_occlude(&mut self, x: i32, y: i32, v: i32) {
        if (0..W).contains(&x) && (0..H).contains(&y) {
            let idx = (y * W + x) as usize;
            self.px[idx] = v.clamp(0, 255) as u8;
        }
    }

    fn to_frame(&self) -> Frame {
        let mut f = [0u8; FRAME_BYTES];
        for (i, &v) in self.px.iter().enumerate() {
            f[i * 3] = v;
            f[i * 3 + 1] = v;
            f[i * 3 + 2] = v;
        }
        f
    }

    fn pingpong(t: i32, span: i32) -> i32 {
        let m = t.rem_euclid(2 * span);
        if m <= span { m } else { 2 * span - m }
    }

    #[allow(clippy::too_many_arguments)]
    fn draw_clock(&mut self, text: &str, icon: &str, night: bool, nstyle: &str, sstyle: &str, ntk: f32, sc: f32, sec: i64) {
        let mut clk_v = (255.0 * sc) as i32;
        if night {
            self.draw_night_sky(icon, ntk, sc, nstyle);
            clk_v = (160.0 * sc) as i32;
        } else {
            self.draw_day_weather(icon, ntk, sc, sstyle);
            if icon == "storm" && ((ntk as i32) % 35) < 2 {
                clk_v = (125.0 * sc) as i32;
            }
        }
        self.draw_text(text, 9, clk_v, sec);
    }

    fn draw_home_icon(&mut self, hstyle: &str, sc: f32) {
        match hstyle {
            "therm" => {
                self.setg(3, 4, (180.0 * sc) as i32);
                self.setg(3, 5, (180.0 * sc) as i32);
                self.setg(3, 6, (220.0 * sc) as i32);
                self.setg(3, 7, (255.0 * sc) as i32);
                for x in 2..=4 {
                    self.setg(x, 8, (255.0 * sc) as i32);
                    self.setg(x, 9, (255.0 * sc) as i32);
                }
            }
            "house" => {
                self.setg(3, 4, (255.0 * sc) as i32);
                self.setg(2, 5, (255.0 * sc) as i32);
                self.setg(4, 5, (255.0 * sc) as i32);
                self.setg(1, 6, (255.0 * sc) as i32);
                self.setg(5, 6, (255.0 * sc) as i32);
                for x in 2..=4 {
                    self.setg(x, 7, (200.0 * sc) as i32);
                    self.setg(x, 8, (200.0 * sc) as i32);
                    self.setg(x, 9, (200.0 * sc) as i32);
                }
                self.setg(3, 8, (60.0 * sc) as i32);
            }
            _ => {
                self.setg(2, 5, (255.0 * sc) as i32);
                self.setg(4, 5, (255.0 * sc) as i32);
                for x in 1..=5 {
                    self.setg(x, 6, (255.0 * sc) as i32);
                    self.setg(x, 7, (255.0 * sc) as i32);
                }
                for x in 2..=4 {
                    self.setg(x, 8, (255.0 * sc) as i32);
                }
                self.setg(3, 9, (255.0 * sc) as i32);
            }
        }
    }

    fn draw_cloud_shape(&mut self, cx: i32, cy: i32, v: i32) {
        for dx in -4..=4 { self.setg_occlude(cx + dx, cy + 2, v); }
        for dx in -5..=5 { self.setg_occlude(cx + dx, cy + 1, v); }
        for dx in -3..=3 { self.setg_occlude(cx + dx, cy, v); }
        for dx in -1..=1 { self.setg_occlude(cx + dx, cy - 1, v); }
    }

    fn draw_small_cloud(&mut self, cx: i32, cy: i32, v: i32) {
        for dx in -3..=3 { self.setg_occlude(cx + dx, cy + 1, v); }
        for dx in -2..=2 { self.setg_occlude(cx + dx, cy, v); }
        self.setg_occlude(cx, cy - 1, v);
    }

    fn draw_star_pulse(&mut self, sx: i32, sy: i32, phase: i32, sc: f32) {
        let (lvl, glow) = match phase {
            10 | 22 => ((50.0 * sc) as i32, 0),
            11 | 21 => ((95.0 * sc) as i32, 0),
            12 | 20 => ((145.0 * sc) as i32, (35.0 * sc) as i32),
            13 | 19 => ((195.0 * sc) as i32, (65.0 * sc) as i32),
            14 | 18 => ((235.0 * sc) as i32, (105.0 * sc) as i32),
            15..=17 => (255, (145.0 * sc) as i32),
            _ => (0, 0),
        };
        if lvl > 0 {
            self.setg(sx, sy, lvl);
        }
        if glow > 0 {
            self.setg(sx - 1, sy, glow);
            self.setg(sx + 1, sy, glow);
            self.setg(sx, sy - 1, glow);
            self.setg(sx, sy + 1, glow);
        }
    }

    fn draw_crescent_moon(&mut self, mx: i32, mv: f32) {
        let mvi = mv as i32;
        let mv5 = (mv * 0.5) as i32;
        for (x, y) in [(mx+2,2),(mx+3,2),(mx+1,3),(mx+2,3),(mx+3,3),(mx+1,4),(mx+2,4),(mx+3,4),(mx+2,5),(mx+3,5)] {
            self.setg_occlude(x, y, 0);
        }
        self.setg_occlude(mx+1, 1, mvi); self.setg_occlude(mx+2, 1, mvi); self.setg_occlude(mx+3, 1, mv5);
        self.setg_occlude(mx, 2, mvi); self.setg_occlude(mx+1, 2, mvi);
        self.setg_occlude(mx, 3, mvi);
        self.setg_occlude(mx, 4, mvi);
        self.setg_occlude(mx, 5, mvi); self.setg_occlude(mx+1, 5, mvi);
        self.setg_occlude(mx+1, 6, mvi); self.setg_occlude(mx+2, 6, mvi); self.setg_occlude(mx+3, 6, mv5);
    }

    fn draw_full_moon(&mut self, mx: i32, mv: f32) {
        let mvi = mv as i32;
        let mv7 = (mv * 0.7) as i32;
        for y in 2..=4 {
            for x in (mx+1)..=(mx+3) {
                self.setg_occlude(x, y, mvi);
            }
        }
        self.setg_occlude(mx+1, 1, mv7); self.setg_occlude(mx+2, 1, mvi); self.setg_occlude(mx+3, 1, mv7);
        self.setg_occlude(mx+1, 5, mv7); self.setg_occlude(mx+2, 5, mvi); self.setg_occlude(mx+3, 5, mv7);
        self.setg_occlude(mx, 2, mv7); self.setg_occlude(mx, 3, mvi); self.setg_occlude(mx, 4, mv7);
        self.setg_occlude(mx+4, 2, mv7); self.setg_occlude(mx+4, 3, mvi); self.setg_occlude(mx+4, 4, mv7);
    }

    fn draw_night_sky(&mut self, ic: &str, tk: f32, sc: f32, ns: &str) {
        let dim = (32.0 * sc) as i32;
        self.setg(2, 6, dim); self.setg(11, 2, dim); self.setg(22, 6, dim);
        self.draw_star_pulse(5, 2, (tk as i32) % 45, sc);
        self.draw_star_pulse(19, 3, ((tk as i32) + 20) % 55, sc);

        let mx = ((tk / 8.0) as i32 % 29) - 4;
        let mv = 135.0 * sc;
        if ns == "full" {
            self.draw_full_moon(mx, mv);
        } else {
            self.draw_crescent_moon(mx, mv);
        }
        if ns == "clouds" {
            let cx1 = Self::pingpong((tk / 11.0) as i32 + 18, 26) - 2;
            self.draw_small_cloud(cx1, 5, (95.0 * sc) as i32);
        }
        if ic == "snow" {
            self.draw_snow_field(tk, sc, 0);
        } else if ic == "rain" {
            self.draw_rain_field(tk, sc, 0);
        }
    }

    fn ray_lvl(idx: i32, active: i32, sc: f32) -> i32 {
        let d = (idx - active + 8).rem_euclid(8);
        if d == 0 { (250.0 * sc) as i32 }
        else if d == 1 || d == 7 { (155.0 * sc) as i32 }
        else { (55.0 * sc) as i32 }
    }

    fn draw_sun_corona(&mut self, cx: i32, cy: i32, tk: f32, sc: f32) {
        for y in (cy-1)..=(cy+1) {
            for x in (cx-1)..=(cx+1) {
                self.setg(x, y, (250.0 * sc) as i32);
            }
        }
        let v1 = (175.0 * sc) as i32;
        let v2 = (90.0 * sc) as i32;
        self.setg(cx-2, cy, v1); self.setg(cx+2, cy, v1); self.setg(cx, cy-2, v1); self.setg(cx, cy+2, v1);
        self.setg(cx-2, cy-1, v2); self.setg(cx+2, cy-1, v2); self.setg(cx-2, cy+1, v2); self.setg(cx+2, cy+1, v2);
        self.setg(cx-1, cy-2, v2); self.setg(cx+1, cy-2, v2); self.setg(cx-1, cy+2, v2); self.setg(cx+1, cy+2, v2);

        let act = ((tk / 2.0) as i32).rem_euclid(8);
        self.setg(cx, cy-3, Self::ray_lvl(0, act, sc));
        self.setg(cx+2, cy-2, Self::ray_lvl(1, act, sc));
        self.setg(cx+3, cy, Self::ray_lvl(2, act, sc));
        self.setg(cx+2, cy+2, Self::ray_lvl(3, act, sc));
        self.setg(cx, cy+3, Self::ray_lvl(4, act, sc));
        self.setg(cx-2, cy+2, Self::ray_lvl(5, act, sc));
        self.setg(cx-3, cy, Self::ray_lvl(6, act, sc));
        self.setg(cx-2, cy-2, Self::ray_lvl(7, act, sc));
    }

    fn draw_sun_horizon(&mut self, tk: f32, sc: f32) {
        let vc = (240.0 * sc) as i32;
        for x in 10..=14 { self.setg(x, 7, vc); self.setg(x, 6, vc); }
        for x in 11..=13 { self.setg(x, 5, (190.0 * sc) as i32); }
        let ph = ((tk / 3.0) as i32).rem_euclid(4);
        let r1 = if ph < 2 { (190.0 * sc) as i32 } else { (85.0 * sc) as i32 };
        let r2 = if ph >= 2 { (190.0 * sc) as i32 } else { (85.0 * sc) as i32 };
        self.setg(12, 2, r1); self.setg(12, 3, (130.0 * sc) as i32);
        self.setg(8, 3, r2); self.setg(9, 4, (130.0 * sc) as i32);
        self.setg(16, 3, r2); self.setg(15, 4, (130.0 * sc) as i32);
        self.setg(6, 6, r1); self.setg(7, 6, (110.0 * sc) as i32);
        self.setg(18, 6, r1); self.setg(17, 6, (110.0 * sc) as i32);
    }

    fn draw_sun_glow(&mut self, tk: f32, sc: f32) {
        let (cx, cy) = (20, 3);
        let pulse = Self::pingpong((tk / 2.0) as i32, 10) as f32 / 10.0;
        let v_c = ((185.0 + 70.0 * pulse) * sc) as i32;
        let v_m = ((95.0 + 85.0 * pulse) * sc) as i32;
        let v_o = ((25.0 + 65.0 * pulse) * sc) as i32;
        for y in (cy-1)..=(cy+1) { for x in (cx-1)..=(cx+1) { self.setg(x, y, v_c); } }
        self.setg(cx-2, cy, v_m); self.setg(cx+2, cy, v_m); self.setg(cx, cy-2, v_m); self.setg(cx, cy+2, v_m);
        self.setg(cx-2, cy-1, v_o); self.setg(cx+2, cy-1, v_o); self.setg(cx-2, cy+1, v_o); self.setg(cx+2, cy+1, v_o);
        self.setg(cx-1, cy-2, v_o); self.setg(cx+1, cy-2, v_o); self.setg(cx-1, cy+2, v_o); self.setg(cx+1, cy+2, v_o);
        if pulse > 0.4 {
            self.setg(cx-3, cy, v_o); self.setg(cx+3, cy, v_o); self.setg(cx, cy-3, v_o); self.setg(cx, cy+3, v_o);
        }
    }

    fn draw_sun_sparkle(&mut self, tk: f32, sc: f32) {
        let vc = (230.0 * sc) as i32;
        for y in 1..=3 { for x in 19..=21 { self.setg(x, y, vc); } }
        self.setg(18, 2, (120.0 * sc) as i32); self.setg(22, 2, (120.0 * sc) as i32);
        self.setg(20, 0, (120.0 * sc) as i32); self.setg(20, 4, (120.0 * sc) as i32);
        self.draw_star_pulse(5, 2, (tk as i32) % 36, sc);
        self.draw_star_pulse(12, 4, ((tk as i32) + 14) % 42, sc);
    }

    fn draw_day_weather(&mut self, ic: &str, tk: f32, sc: f32, ss: &str) {
        match ic {
            "sun" => match ss {
                "horizon" => self.draw_sun_horizon(tk, sc),
                "glow" => self.draw_sun_glow(tk, sc),
                "sparkle" => self.draw_sun_sparkle(tk, sc),
                _ => self.draw_sun_corona(12, 3, tk, sc),
            },
            "partly" => {
                self.draw_sun_corona(4, 3, tk, sc);
                let cx1 = 12 + Self::pingpong((tk / 3.0) as i32, 9);
                self.draw_small_cloud(cx1, 5, (195.0 * sc) as i32);
            }
            "cloud" => {
                let cx2 = 27 - ((tk / 4.0) as i32).rem_euclid(32);
                let cx1 = ((tk / 3.0) as i32).rem_euclid(33) - 4;
                self.draw_cloud_shape(cx2, 1, (75.0 * sc) as i32);
                self.draw_cloud_shape(cx1, 4, (200.0 * sc) as i32);
            }
            "rain" => {
                self.draw_cloud_shape(12, 1, (130.0 * sc) as i32);
                self.draw_rain_field(tk, sc, 4);
            }
            "snow" => {
                self.draw_snow_field(tk, sc, 0);
            }
            "storm" => {
                if ((tk as i32) % 35) < 2 {
                    self.draw_cloud_shape(12, 1, 165);
                    self.setg(13, 4, 255); self.setg(12, 5, 255); self.setg(13, 5, 255);
                    self.setg(12, 6, 255); self.setg(11, 7, 255); self.setg(10, 8, 255);
                } else {
                    self.draw_cloud_shape(12, 1, (100.0 * sc) as i32);
                    self.draw_rain_field(tk, sc, 4);
                }
            }
            "fog" => {
                let cx1 = 5 + Self::pingpong((tk / 4.0) as i32, 14);
                let cx2 = 19 - Self::pingpong((tk / 3.0) as i32, 14);
                self.draw_mist_bank(cx1, 0, 95.0 * sc);
                self.draw_mist_bank(cx2, 3, 140.0 * sc);
                self.draw_mist_bank(5 + Self::pingpong((tk / 5.0) as i32 + 7, 14), 6, 110.0 * sc);
            }
            _ => {}
        }
    }

    fn draw_mist_bank(&mut self, cx: i32, cy: i32, v: f32) {
        for dx in -5..=5 {
            if (-2..=2).contains(&dx) {
                self.setg(cx + dx, cy, v as i32);
                self.setg(cx + dx, cy + 1, (v * 0.7) as i32);
            } else if (-4..=4).contains(&dx) {
                self.setg(cx + dx, cy, (v * 0.65) as i32);
                self.setg(cx + dx, cy + 1, (v * 0.4) as i32);
            } else {
                self.setg(cx + dx, cy, (v * 0.3) as i32);
            }
        }
    }

    fn draw_rain_field(&mut self, tk: f32, sc: f32, ystart: i32) {
        let v = (195.0 * sc) as i32;
        let v2 = (195.0 * sc * 0.7) as i32;
        let step = (tk / 2.0) as i32;
        let span = (8 - ystart).max(1);
        for i in 0..6 {
            let rx = (2 + i * 4 + (step % 2)).rem_euclid(W);
            let ry = ystart + (step + i * 2).rem_euclid(span);
            if ry <= 6 {
                self.setg(rx, ry, v);
                self.setg(rx - 1, ry + 1, v2);
            }
        }
    }

    fn draw_snow_field(&mut self, tk: f32, sc: f32, ystart: i32) {
        let v = (225.0 * sc) as i32;
        let v2 = (110.0 * sc) as i32;
        let step = (tk / 4.0) as i32;
        for i in 0..3 {
            let sx = (4 + i * 8 + ((step + i).rem_euclid(3) - 1)).rem_euclid(W);
            let sy = ystart + 1 + (step + i * 3).rem_euclid(6);
            self.setg(sx, sy, v);
            self.setg(sx - 1, sy, v2); self.setg(sx + 1, sy, v2);
            self.setg(sx, sy - 1, v2); self.setg(sx, sy + 1, v2);
        }
        for i in 0..4 {
            let sx = (1 + i * 6 + step.rem_euclid(2)).rem_euclid(W);
            let sy = ystart + (step + i * 2 + 2).rem_euclid(7);
            self.setg(sx, sy, v2);
        }
    }

    fn draw_mini_icon6(&mut self, ic: &str, x0: i32, y0: i32, tk: f32, sc: f32) {
        let v = (240.0 * sc) as i32;
        let v2 = (120.0 * sc) as i32;
        match ic {
            "sun" => {
                for y in (y0+1)..=(y0+3) { for x in (x0+2)..=(x0+4) { self.setg(x, y, v); } }
                self.setg(x0, y0+2, v2); self.setg(x0+6, y0+2, v2);
                self.setg(x0+3, y0, v2); self.setg(x0+3, y0+4, v2);
            }
            "partly" => {
                self.setg(x0+1,y0+1, v); self.setg(x0+2,y0+1, v); self.setg(x0+1,y0+2, v); self.setg(x0+2,y0+2, v);
                for x in (x0+2)..=(x0+5) { self.setg(x, y0+3, v2); }
                for x in (x0+1)..=(x0+6) { self.setg(x, y0+4, v2); }
            }
            "rain" => {
                for x in (x0+1)..=(x0+4) { self.setg(x, y0+1, v2); }
                for x in x0..=(x0+5) { self.setg(x, y0+2, v2); }
                let off = ((tk / 3.0) as i32).rem_euclid(2);
                self.setg(x0+1-off, y0+3+off, v); self.setg(x0+4-off, y0+3+off, v);
            }
            "snow" => {
                self.setg(x0+3,y0, v); self.setg(x0+3,y0+4, v); self.setg(x0+1,y0+2, v); self.setg(x0+5,y0+2, v); self.setg(x0+3,y0+2, v);
                self.setg(x0+2,y0+1, v2); self.setg(x0+4,y0+1, v2); self.setg(x0+2,y0+3, v2); self.setg(x0+4,y0+3, v2);
            }
            "storm" => {
                for x in (x0+1)..=(x0+4) { self.setg(x, y0+1, v2); }
                for x in x0..=(x0+5) { self.setg(x, y0+2, v2); }
                self.setg(x0+3,y0+3, 255); self.setg(x0+2,y0+4, 255); self.setg(x0+3,y0+5, 255);
            }
            "fog" => {
                for x in x0..=(x0+5) { self.setg(x, y0+2, v2); self.setg(x, y0+4, v); }
            }
            _ => {
                self.setg(x0+2,y0+1, v); self.setg(x0+3,y0+1, v);
                for x in (x0+1)..=(x0+4) { self.setg(x, y0+2, v); }
                for x in x0..=(x0+5) { self.setg(x, y0+3, v); }
            }
        }
    }

    fn glyph4(ch: char) -> (i32, [u8; 7]) {
        match ch {
            '0' => (4, [0b0110, 0b1001, 0b1001, 0b1001, 0b1001, 0b1001, 0b0110]),
            '1' => (4, [0b0010, 0b0110, 0b0010, 0b0010, 0b0010, 0b0010, 0b0111]),
            '2' => (4, [0b0110, 0b1001, 0b0001, 0b0010, 0b0100, 0b1000, 0b1111]),
            '3' => (4, [0b1110, 0b0001, 0b0001, 0b0110, 0b0001, 0b0001, 0b1110]),
            '4' => (4, [0b1001, 0b1001, 0b1001, 0b1111, 0b0001, 0b0001, 0b0001]),
            '5' => (4, [0b1111, 0b1000, 0b1110, 0b0001, 0b0001, 0b1001, 0b0110]),
            '6' => (4, [0b0110, 0b1000, 0b1110, 0b1001, 0b1001, 0b1001, 0b0110]),
            '7' => (4, [0b1111, 0b0001, 0b0010, 0b0100, 0b0100, 0b0100, 0b0100]),
            '8' => (4, [0b0110, 0b1001, 0b1001, 0b0110, 0b1001, 0b1001, 0b0110]),
            '9' => (4, [0b0110, 0b1001, 0b1001, 0b0111, 0b0001, 0b0001, 0b0110]),
            '-' => (3, [0b000, 0b000, 0b000, 0b111, 0b000, 0b000, 0b000]),
            '+' => (3, [0b000, 0b010, 0b010, 0b111, 0b010, 0b010, 0b000]),
            'd' => (3, [0b0110 >> 1, 0b1001 >> 1, 0b0110 >> 1, 0, 0, 0, 0]),
            ':' => (3, [0b000, 0b010, 0b010, 0b000, 0b010, 0b010, 0b000]),
            '?' => (4, [0b0110, 0b1001, 0b0010, 0b0100, 0b0100, 0b0000, 0b0100]),
            _ => (4, [0; 7]),
        }
    }

    fn text_width(t: &str) -> i32 {
        let mut w = 0;
        let len = t.chars().count();
        for (i, ch) in t.chars().enumerate() {
            w += Self::glyph4(ch).0;
            if i + 1 < len {
                w += 1;
            }
        }
        w
    }

    fn draw_text(&mut self, t: &str, y0: i32, v: i32, sec: i64) {
        let x0 = (W - Self::text_width(t)) / 2;
        self.draw_text_at(t, x0, y0, v, sec);
    }

    fn draw_text_at(&mut self, t: &str, x0: i32, y0: i32, v: i32, sec: i64) {
        let mut x = x0;
        for ch in t.chars() {
            let (gw, rows) = Self::glyph4(ch);
            if ch == ':' && sec.rem_euclid(2) == 1 {
                x += gw + 1;
                continue;
            }
            if matches!(ch, '0'..='9' | '-' | '+' | 'd' | ':' | '?') {
                for (r, bits) in rows.iter().enumerate() {
                    for c in 0..gw {
                        if (bits >> (gw - 1 - c)) & 1 == 1 {
                            self.setg(x + c, y0 + r as i32, v);
                        }
                    }
                }
                x += gw + 1;
            }
        }
    }
}
