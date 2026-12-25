use std::fs::{File, OpenOptions};
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use log::{debug, info, warn};
use max_core::dialog::Ui;
use max_core::ledpattern::{LEDS, Pattern};
use max_core::ring::{FILES, Output, Patterns, Ring};

const STOCK_PATTERNS: &str = "/data/data/com.yandex.io.sdk/files/system/ledpatterns";
const FB_NAME: &str = "YNDX LED ring";
const IDLE_WAIT: Duration = Duration::from_secs(1);
const VU_WAIT: Duration = Duration::from_millis(40);
const GEMINI_WAIT: Duration = Duration::from_millis(33);
const NIGHTLIGHT_FLAG: &str = "/data/station-ui/state/nightlight";
const NIGHTLIGHT_RGB: &str = "/data/station-ui/state/ring_rgb";
const NIGHTLIGHT_BRIGHT: &str = "/data/station-ui/state/ring_bright";
const NIGHTLIGHT_WAIT: Duration = Duration::from_millis(250);

/// Shared state between `screen` (music spectrum analyzer), `gemini_live`, and `ring` (24-LED RGB ring).
#[derive(Default)]
pub struct RingVizState {
    pub enabled: AtomicBool,
    pub mode: AtomicU8, // 0=off, 1=vu, 2=pulse, 3=rainbow, 4=fire
    pub level: AtomicU8,
    pub gemini_active: AtomicBool,
}

#[derive(Debug)]
enum Cmd {
    Show(Ui),
    Muted(bool),
    VoiceIndication(bool),
    ForeignDraw,
}

pub struct RingHandle {
    tx: Option<Sender<Cmd>>,
    thread: Option<JoinHandle<()>>,
}

pub fn spawn(viz: Arc<RingVizState>) -> Option<RingHandle> {
    let path = find_framebuffer(FB_NAME)?;
    let fb = match OpenOptions::new().write(true).open(&path) {
        Ok(f) => f,
        Err(e) => {
            warn!("ring: {}: {e}", path.display());
            return None;
        }
    };
    let ring = Ring::new(load_patterns(Path::new(STOCK_PATTERNS)));
    let (tx, rx) = mpsc::channel();
    let thread = std::thread::Builder::new()
        .name("ring".into())
        .spawn(move || run(ring, &fb, &rx, &viz))
        .map_err(|e| warn!("ring: thread: {e}"))
        .ok()?;
    info!("ring: {}", path.display());
    Some(RingHandle {
        tx: Some(tx),
        thread: Some(thread),
    })
}

impl RingHandle {
    pub fn show(&self, ui: Ui) {
        self.send(Cmd::Show(ui));
    }

    pub fn set_muted(&self, muted: bool) {
        self.send(Cmd::Muted(muted));
    }

    pub fn set_voice_indication(&self, on: bool) {
        self.send(Cmd::VoiceIndication(on));
    }

    pub fn foreign_draw(&self) {
        self.send(Cmd::ForeignDraw);
    }

    fn send(&self, cmd: Cmd) {
        if let Some(tx) = &self.tx {
            let _ = tx.send(cmd);
        }
    }
}

impl Drop for RingHandle {
    fn drop(&mut self) {
        drop(self.tx.take());
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

pub(crate) fn find_framebuffer(name: &str) -> Option<PathBuf> {
    let dir = std::fs::read_dir("/sys/class/graphics").ok()?;
    let found = dir
        .filter_map(Result::ok)
        .find(|e| std::fs::read_to_string(e.path().join("name")).is_ok_and(|n| n.trim() == name));
    match found {
        Some(e) => Some(Path::new("/dev/graphics").join(e.file_name())),
        None => {
            warn!("no '{name}' framebuffer");
            None
        }
    }
}

fn load_patterns(dir: &Path) -> Patterns {
    let mut patterns = Patterns::default();
    for (role, file) in FILES {
        let path = dir.join(file);
        let parsed = std::fs::read_to_string(&path)
            .map_err(|e| e.to_string())
            .and_then(|text| Pattern::parse(&text));
        match parsed {
            Ok(p) => patterns.set(role, p),
            Err(e) => warn!("ring: {}: {e}", path.display()),
        }
    }
    patterns
}

fn render_gemini_wave(t_ms: u64) -> [u8; 3 * LEDS] {
    // Smooth Gemini gradient rotating around the 24-LED ring with gentle breathing brightness.
    const PALETTE: [(f32, f32, f32); 4] = [
        (66.0, 133.0, 244.0),  // #4285F4 Gemini blue
        (71.0, 181.0, 255.0),  // #47B5FF cyan
        (142.0, 84.0, 233.0),  // #8E54E9 violet
        (234.0, 67.0, 130.0),  // soft magenta/coral
    ];
    let phase = (t_ms as f32 / 2400.0).rem_euclid(1.0); // full rotation every 2.4s
    let breath = 0.65 + 0.35 * ((t_ms as f32 / 700.0).sin() * 0.5 + 0.5);
    let mut frame = [0u8; 3 * LEDS];
    let plen = PALETTE.len() as f32;
    for i in 0..LEDS {
        let u = ((i as f32 / LEDS as f32) + phase).rem_euclid(1.0) * plen;
        let idx0 = u.floor() as usize % PALETTE.len();
        let idx1 = (idx0 + 1) % PALETTE.len();
        let frac = u - u.floor();
        let c0 = PALETTE[idx0];
        let c1 = PALETTE[idx1];
        let r = (c0.0 + (c1.0 - c0.0) * frac) * breath;
        let g = (c0.1 + (c1.1 - c0.1) * frac) * breath;
        let b = (c0.2 + (c1.2 - c0.2) * frac) * breath;
        let base = i * 3;
        frame[base] = r.clamp(0.0, 255.0) as u8;
        frame[base + 1] = g.clamp(0.0, 255.0) as u8;
        frame[base + 2] = b.clamp(0.0, 255.0) as u8;
    }
    frame
}

fn load_nightlight_frame() -> Option<[u8; 3 * LEDS]> {
    // Sunrise ramp (10 min): /data/station-ui/state/sunrise_ts
    // Respect /data/station-ui/state/sunrise_target: "both" (default) | "ring" | "matrix"
    let sr_target = std::fs::read_to_string("/data/station-ui/state/sunrise_target")
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|_| "both".into());
    if sr_target != "matrix" {
        if let Ok(sr_str) = std::fs::read_to_string("/data/station-ui/state/sunrise_ts") {
            if let Ok(sr_ts) = sr_str.trim().parse::<i64>() {
                if sr_ts > 0 {
                    let now_s = std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)
                        .map_or(0, |d| d.as_secs()) as i64;
                    let el = (now_s - sr_ts).clamp(0, 600) as f32;
                    let t = el / 600.0;
                    let px = [
                        (10.0 + 245.0 * t).clamp(0.0, 255.0) as u8,
                        (210.0 * t * t).clamp(0.0, 255.0) as u8,
                        (140.0 * t * t).clamp(0.0, 255.0) as u8,
                    ];
                    let mut frame = [0u8; 3 * LEDS];
                    for i in 0..LEDS {
                        frame[i * 3..i * 3 + 3].copy_from_slice(&px);
                    }
                    return Some(frame);
                }
            }
        }
    }
    let on = std::fs::read_to_string(NIGHTLIGHT_FLAG).ok()?;
    if on.trim() != "1" {
        return None;
    }
    let rgb_str = std::fs::read_to_string(NIGHTLIGHT_RGB).unwrap_or_else(|_| "255,150,50".into());
    let mut parts = rgb_str.trim().split(',');
    let r = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(255.0);
    let g = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(150.0);
    let b = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(50.0);
    let bright = std::fs::read_to_string(NIGHTLIGHT_BRIGHT)
        .ok()
        .and_then(|v| v.trim().parse::<f32>().ok())
        .unwrap_or(70.0)
        .clamp(5.0, 100.0)
        / 100.0;
    let px = [
        (r * bright).clamp(0.0, 255.0) as u8,
        (g * bright).clamp(0.0, 255.0) as u8,
        (b * bright).clamp(0.0, 255.0) as u8,
    ];
    let mut frame = [0u8; 3 * LEDS];
    for i in 0..LEDS {
        frame[i * 3..i * 3 + 3].copy_from_slice(&px);
    }
    Some(frame)
}

fn render_vu(level_pct: u8) -> [u8; 3 * LEDS] {
    let mut frame = [0u8; 3 * LEDS];
    let half = LEDS / 2; // 12 LEDs per side, symmetric VU arc
    let lit = (u32::from(level_pct) * half as u32 + 50) / 100;
    for i in 0..half {
        if i as u32 >= lit {
            break;
        }
        // Green -> cyan/yellow -> orange/red toward the peak
        let (r, g, b) = if i < 5 {
            (0u8, 180u8, 90u8)
        } else if i < 9 {
            (220u8, 170u8, 0u8)
        } else {
            (235u8, 40u8, 15u8)
        };
        let scale = 0.25f32 + 0.75 * (level_pct as f32 / 100.0);
        let px = [
            (r as f32 * scale) as u8,
            (g as f32 * scale) as u8,
            (b as f32 * scale) as u8,
        ];
        // Mirror from bottom-center outward
        let left = (half - 1 - i) * 3;
        let right = (half + i) * 3;
        frame[left..left + 3].copy_from_slice(&px);
        frame[right..right + 3].copy_from_slice(&px);
    }
    frame
}

fn render_ring_mode(mode: u8, level_pct: u8, t_ms: u64) -> [u8; 3 * LEDS] {
    match mode {
        2 => {
            // Pulse: whole ring breathes cool cyan->violet with audio level
            let lvl = (level_pct as f32 / 100.0).clamp(0.08, 1.0);
            let wave = 0.5 + 0.5 * (t_ms as f32 / 900.0).sin();
            let px = [
                ((40.0 + 110.0 * wave) * lvl) as u8,
                ((140.0 - 60.0 * wave) * lvl) as u8,
                ((255.0 - 20.0 * wave) * lvl) as u8,
            ];
            let mut f = [0u8; 3 * LEDS];
            for i in 0..LEDS {
                f[i * 3..i * 3 + 3].copy_from_slice(&px);
            }
            f
        }
        3 => {
            // Rainbow: rotating hue wheel accelerated slightly by audio level
            let speed = 1.0 + (level_pct as f32 / 100.0) * 1.5;
            let phase = (t_ms as f32 * speed / 3200.0).rem_euclid(1.0);
            let bright = 0.25 + 0.75 * (level_pct as f32 / 100.0);
            let mut f = [0u8; 3 * LEDS];
            for i in 0..LEDS {
                let h = ((i as f32 / LEDS as f32) + phase).rem_euclid(1.0) * 6.0;
                let x = 1.0 - (h.rem_euclid(2.0) - 1.0).abs();
                let (r, g, b) = match h as u32 {
                    0 => (1.0, x, 0.0),
                    1 => (x, 1.0, 0.0),
                    2 => (0.0, 1.0, x),
                    3 => (0.0, x, 1.0),
                    4 => (x, 0.0, 1.0),
                    _ => (1.0, 0.0, x),
                };
                let idx = i * 3;
                f[idx] = (r * 255.0 * bright) as u8;
                f[idx + 1] = (g * 255.0 * bright) as u8;
                f[idx + 2] = (b * 255.0 * bright) as u8;
            }
            f
        }
        4 => {
            // Fire: warm amber/red flicker reactive to level
            let lvl = (level_pct as f32 / 100.0).clamp(0.1, 1.0);
            let mut f = [0u8; 3 * LEDS];
            for i in 0..LEDS {
                let s = ((t_ms as f32 / 130.0) + i as f32 * 1.7).sin() * 0.5 + 0.5;
                let s2 = ((t_ms as f32 / 73.0) + i as f32 * 2.9).cos() * 0.5 + 0.5;
                let flick = (0.45 + 0.55 * (0.6 * s + 0.4 * s2)) * lvl;
                let idx = i * 3;
                f[idx] = (255.0 * flick) as u8;
                f[idx + 1] = ((95.0 + 90.0 * s) * flick) as u8;
                f[idx + 2] = (15.0 * flick) as u8;
            }
            f
        }
        5 => {
            // Custom user-configured RGB color + behavior from /data/station-ui/state/
            let rgb_str = std::fs::read_to_string("/data/station-ui/state/viz_ring_rgb")
                .unwrap_or_else(|_| "45,127,249".into());
            let mut parts = rgb_str.trim().split(',');
            let cr = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(45.0);
            let cg = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(127.0);
            let cb = parts.next().and_then(|v| v.trim().parse::<f32>().ok()).unwrap_or(249.0);
            let beh = std::fs::read_to_string("/data/station-ui/state/viz_ring_behavior")
                .unwrap_or_else(|_| "pulse".into());
            let beh = beh.trim();
            let lvl = (level_pct as f32 / 100.0).clamp(0.08, 1.0);
            let mut f = [0u8; 3 * LEDS];
            let hsl_to_rgb = |h_deg: f32, s: f32, l: f32| -> (f32, f32, f32) {
                let h = h_deg.rem_euclid(360.0) / 60.0;
                let c = (1.0 - (2.0 * l - 1.0).abs()) * s;
                let x = c * (1.0 - (h.rem_euclid(2.0) - 1.0).abs());
                let (r1, g1, b1) = match h as u32 {
                    0 => (c, x, 0.0),
                    1 => (x, c, 0.0),
                    2 => (0.0, c, x),
                    3 => (0.0, x, c),
                    4 => (x, 0.0, c),
                    _ => (c, 0.0, x),
                };
                let m = l - c / 2.0;
                ((r1 + m) * 255.0, (g1 + m) * 255.0, (b1 + m) * 255.0)
            };
            let rgb_to_hue = |r: f32, g: f32, b: f32| -> f32 {
                let (rn, gn, bn) = (r / 255.0, g / 255.0, b / 255.0);
                let mx = rn.max(gn).max(bn);
                let mn = rn.min(gn).min(bn);
                let d = mx - mn;
                if d < 1e-4 {
                    0.0
                } else if (mx - rn).abs() < 1e-4 {
                    60.0 * (((gn - bn) / d).rem_euclid(6.0))
                } else if (mx - gn).abs() < 1e-4 {
                    60.0 * (((bn - rn) / d) + 2.0)
                } else {
                    60.0 * (((rn - gn) / d) + 4.0)
                }
            };
            if beh == "flow" || beh == "breathe" {
                let base_h = rgb_to_hue(cr, cg, cb);
                for i in 0..LEDS {
                    let (hue, amp) = if beh == "flow" {
                        // Rotating smooth shimmer ±55° around chosen color
                        let sweep = ((t_ms as f32 / 2200.0) + i as f32 / LEDS as f32) * std::f32::consts::TAU;
                        let h = base_h + sweep.sin() * 55.0;
                        let k = (0.45 + 0.55 * (sweep.cos() * 0.5 + 0.5)) * lvl;
                        (h, k)
                    } else {
                        // Slow breathing color shift across the ring
                        let drift = (t_ms as f32 / 3500.0) * std::f32::consts::TAU;
                        let h = base_h + drift.sin() * 45.0 + (i as f32 / LEDS as f32) * 30.0;
                        let k = (0.28 + 0.72 * (drift.cos() * 0.5 + 0.5)) * lvl;
                        (h, k)
                    };
                    let (rr, gg, bb) = hsl_to_rgb(hue, 0.95, 0.5);
                    let idx = i * 3;
                    f[idx] = (rr * amp).clamp(0.0, 255.0) as u8;
                    f[idx + 1] = (gg * amp).clamp(0.0, 255.0) as u8;
                    f[idx + 2] = (bb * amp).clamp(0.0, 255.0) as u8;
                }
                return f;
            }
            for i in 0..LEDS {
                let k = match beh {
                    "steady" => lvl,
                    "spin" => {
                        let phase = ((t_ms as f32 / 1400.0) * LEDS as f32) % LEDS as f32;
                        let mut d = (i as f32 - phase).abs();
                        if d > (LEDS as f32 / 2.0) {
                            d = LEDS as f32 - d;
                        }
                        ((1.0 - d / 5.0).max(0.08)) * lvl
                    }
                    "sparkle" => {
                        let s = ((t_ms as f32 / 90.0) + i as f32 * 3.1).sin() * 0.5 + 0.5;
                        (if s > 0.72 { 1.0 } else { 0.15 }) * lvl
                    }
                    _ => {
                        let wave = 0.35 + 0.65 * ((t_ms as f32 / 420.0).sin() * 0.5 + 0.5);
                        wave * lvl
                    }
                };
                let idx = i * 3;
                f[idx] = (cr * k).clamp(0.0, 255.0) as u8;
                f[idx + 1] = (cg * k).clamp(0.0, 255.0) as u8;
                f[idx + 2] = (cb * k).clamp(0.0, 255.0) as u8;
            }
            f
        }
        _ => render_vu(level_pct),
    }
}

fn run(mut ring: Ring, fb: &File, rx: &Receiver<Cmd>, viz: &RingVizState) {
    let epoch = Instant::now();
    let now = || u64::try_from(epoch.elapsed().as_millis()).unwrap_or(u64::MAX);
    let mut output = Output::default();
    let mut error_logged = false;
    let mut vu_active = false;
    let mut gemini_was_on = false;
    let mut nl_active = false;
    let mut last_nl_check: u64 = 0;
    let mut nl_frame: Option<[u8; 3 * LEDS]> = None;
    loop {
        let t_now = now();
        if t_now.saturating_sub(last_nl_check) >= 250 {
            last_nl_check = t_now;
            nl_frame = load_nightlight_frame();
        }
        let step = output.step(&mut ring, t_now);
        let gemini_on = viz.gemini_active.load(Ordering::Relaxed);
        let viz_on = viz.enabled.load(Ordering::Relaxed);
        let viz_mode = viz.mode.load(Ordering::Relaxed);
        let lvl = viz.level.load(Ordering::Relaxed);
        let ring_busy = step.write.is_some_and(|f| f.iter().any(|&b| b != 0));
        let wait = if gemini_on {
            let g_frame = render_gemini_wave(t_now);
            let _ = fb.write_at(&g_frame, 0);
            output.forget();
            gemini_was_on = true;
            vu_active = false;
            nl_active = false;
            GEMINI_WAIT
        } else if !ring_busy && nl_frame.is_some() && step.wake.is_none() {
            if let Some(f) = nl_frame {
                let _ = fb.write_at(&f, 0);
                output.forget();
                nl_active = true;
                gemini_was_on = false;
                vu_active = false;
            }
            NIGHTLIGHT_WAIT
        } else if !ring_busy && viz_on && lvl > 0 && step.wake.is_none() {
            let vu_frame = render_ring_mode(viz_mode, lvl, t_now);
            let _ = fb.write_at(&vu_frame, 0);
            output.forget();
            gemini_was_on = false;
            nl_active = false;
            vu_active = true;
            VU_WAIT
        } else {
            if gemini_was_on || nl_active || (vu_active && (!viz_on || lvl == 0)) {
                let _ = fb.write_at(&[0; 3 * LEDS], 0);
                output.forget();
                gemini_was_on = false;
                nl_active = false;
                vu_active = false;
            }
            if let Some(frame) = step.write {
                match fb.write_at(&frame, 0) {
                    Ok(n) if n == frame.len() => error_logged = false,
                    result => {
                        output.forget();
                        if !error_logged {
                            warn!("ring: write: {result:?}");
                            error_logged = true;
                        }
                    }
                }
                vu_active = false;
            }
            if viz_on && step.wake.is_none() {
                VU_WAIT
            } else {
                step.wake.map_or(NIGHTLIGHT_WAIT, |w| {
                    Duration::from_millis(w.saturating_sub(t_now)).min(NIGHTLIGHT_WAIT)
                })
            }
        };
        let cmd = match rx.recv_timeout(wait) {
            Ok(cmd) => cmd,
            Err(RecvTimeoutError::Timeout) => continue,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        let t = now();
        debug!("ring: {cmd:?} at {t}");
        match cmd {
            Cmd::Show(ui) => ring.show(ui, t),
            Cmd::Muted(m) => ring.set_muted(m, t),
            Cmd::VoiceIndication(on) => ring.set_voice_indication(on, t),
            Cmd::ForeignDraw => ring.foreign_draw(t),
        }
    }
    let _ = fb.write_at(&[0; 3 * LEDS], 0);
}
