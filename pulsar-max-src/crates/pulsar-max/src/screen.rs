use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender, SyncSender, TryRecvError};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use log::{info, warn};
use max_core::screen::{FRAME_BYTES, Frame, ScreenOwner, Source};
use max_core::spectrogram::{Analyzer, Spectrogram, Spectrum, Style};
use max_core::spectrum_sync::{MusicChunk, MusicSource, TapFormat};

use crate::aaudio::monotonic_ns;
use crate::quasar_pause::QuasarClockPause;
use crate::ring::RingVizState;
use crate::sys::FbMap;

const FB_NAME: &str = "YNDX LED screen";
const CUSTOM_FRAME_PATH: &str = "/data/pulsar-max/custom_fb4.raw";
const VIZ_CONF_PATH: &str = "/data/pulsar-max/viz.conf";
const CUSTOM_TICK_NS: i64 = 100_000_000;
const VIZ_CONF_TICK_NS: i64 = 1_000_000_000;
const SETTLE_NS: i64 = 200_000;
/// Two holder pans: they push our frame while the guard goes on watching.
const PUSH_NS: i64 = 3_500_000;
/// ~0.6 s of the capture's 20 ms chunks.
const QUEUE_CHUNKS: usize = 32;
const SPEAKER_RATE: u32 = 48_000;
const POLL: Duration = Duration::from_millis(100);
/// A clock hunt lasts seconds; between its slices the run loop serves the audio feeds.
const GUARD_SLICE_NS: i64 = 10_000_000;

#[derive(Debug)]
enum Cmd {
    Show {
        style: Style,
        restart: bool,
        source: Source,
    },
    Hide,
    ForeignDraw,
    VolumeHud(u8),
}

enum Audio {
    Speaker(Vec<i16>),
    Music(MusicChunk),
}

pub struct ScreenHandle {
    tx: Option<Sender<Cmd>>,
    thread: Option<JoinHandle<()>>,
}

pub struct ReferenceFeed {
    tx: SyncSender<Audio>,
    active: Arc<AtomicBool>,
}

impl ReferenceFeed {
    pub fn wanted(&self) -> bool {
        self.active.load(Ordering::Relaxed)
    }

    pub fn send(&self, stereo: Vec<i16>) {
        let _ = self.tx.try_send(Audio::Speaker(stereo));
    }
}

/// Called on the audio thread: never waits.
pub struct MusicTap {
    tx: SyncSender<Audio>,
    active: Arc<AtomicBool>,
    format: Mutex<TapFormat>,
}

impl MusicTap {
    pub fn configure(&self, rate: u32, channels: u8, bits: u8) {
        let mut f = self
            .format
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        *f = f.next(rate, channels, bits);
    }

    pub fn format(&self) -> Option<TapFormat> {
        if !self.active.load(Ordering::Relaxed) {
            return None;
        }
        self.format.try_lock().ok().map(|f| *f)
    }

    pub fn send(&self, before: TapFormat, taken: &[u8], finish_in_us: i64) {
        // A configure during the write: the bytes may belong to either stream.
        if self.format() != Some(before) {
            return;
        }
        if let Some(chunk) = before.chunk(taken, finish_in_us, monotonic_ns()) {
            let _ = self.tx.try_send(Audio::Music(chunk));
        }
    }
}

pub struct Inputs {
    rx: Receiver<Audio>,
    speaker: Arc<AtomicBool>,
    music: Arc<AtomicBool>,
}

pub fn feeds() -> (ReferenceFeed, MusicTap, Inputs) {
    let (tx, rx) = mpsc::sync_channel(QUEUE_CHUNKS);
    let speaker = Arc::new(AtomicBool::new(false));
    let music = Arc::new(AtomicBool::new(false));
    let reference = ReferenceFeed {
        tx: tx.clone(),
        active: speaker.clone(),
    };
    let tap = MusicTap {
        tx,
        active: music.clone(),
        format: Mutex::new(TapFormat::default()),
    };
    (reference, tap, Inputs { rx, speaker, music })
}

pub fn spawn(inputs: Inputs, ring_viz: Arc<RingVizState>) -> Option<ScreenHandle> {
    let path = crate::ring::find_framebuffer(FB_NAME)?;
    let fb = match FbMap::open(&path, FRAME_BYTES) {
        Ok(f) => f,
        Err(e) => {
            warn!("screen: {}: {e}", path.display());
            return None;
        }
    };
    let holder = LockHolder::spawn(&path);
    let (tx, rx) = mpsc::channel();
    let thread = std::thread::Builder::new()
        .name("screen".into())
        .spawn(move || run(fb, holder, &rx, &inputs, ring_viz))
        .map_err(|e| warn!("screen: thread: {e}"))
        .ok()?;
    info!("screen: {}", path.display());
    Some(ScreenHandle {
        tx: Some(tx),
        thread: Some(thread),
    })
}

impl ScreenHandle {
    pub fn show(&self, style: Style, restart: bool, source: Source) {
        self.send(Cmd::Show {
            style,
            restart,
            source,
        });
    }

    pub fn hide(&self) {
        self.send(Cmd::Hide);
    }

    pub fn foreign_draw(&self) {
        self.send(Cmd::ForeignDraw);
    }

    pub fn show_volume(&self, pct: u8) {
        self.send(Cmd::VolumeHud(pct.min(100)));
    }

    fn send(&self, cmd: Cmd) {
        if let Some(tx) = &self.tx {
            let _ = tx.send(cmd);
        }
    }
}

impl Drop for ScreenHandle {
    fn drop(&mut self) {
        self.tx.take();
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

/// Pans back to back while io.sdk's clock is due, so its pan waits until our frame is back in memory.
/// Two threads: the pan takes console_lock, a semaphore handed straight to a queued waiter.
struct LockHolder {
    until_ns: Arc<AtomicI64>,
    stop: Arc<AtomicBool>,
    threads: Vec<JoinHandle<()>>,
}

impl LockHolder {
    fn spawn(path: &std::path::Path) -> Option<Self> {
        let until_ns = Arc::new(AtomicI64::new(0));
        let stop = Arc::new(AtomicBool::new(false));
        let mut threads = Vec::new();
        for i in 0..2 {
            let fb = FbMap::open(path, FRAME_BYTES)
                .map_err(|e| warn!("screen: lock holder: {e}"))
                .ok()?;
            let (until, stopped) = (until_ns.clone(), stop.clone());
            let t = std::thread::Builder::new()
                .name(format!("screen-lock{i}"))
                .spawn(move || {
                    if let Err(e) = crate::sys::realtime_lowest() {
                        warn!("screen: lock holder priority: {e}");
                    }
                    while !stopped.load(Ordering::Relaxed) {
                        if monotonic_ns() < until.load(Ordering::Relaxed) {
                            let _ = fb.pan();
                        } else {
                            std::thread::park_timeout(POLL);
                        }
                    }
                })
                .map_err(|e| warn!("screen: lock holder: {e}"))
                .ok()?;
            threads.push(t);
        }
        Some(Self {
            until_ns,
            stop,
            threads,
        })
    }

    fn hold_until(&self, ns: i64) {
        self.until_ns.store(ns, Ordering::Relaxed);
        for t in &self.threads {
            t.thread().unpark();
        }
    }

    fn release(&self) {
        self.until_ns.store(0, Ordering::Relaxed);
    }

    fn holding(&self) -> bool {
        monotonic_ns() < self.until_ns.load(Ordering::Relaxed)
    }
}

impl Drop for LockHolder {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        for t in self.threads.drain(..) {
            t.thread().unpark();
            let _ = t.join();
        }
    }
}

fn now_ms(ns: i64) -> i64 {
    ns / 1_000_000
}

struct Screen<'a> {
    fb: FbMap,
    inputs: &'a Inputs,
    owner: ScreenOwner,
    /// Kept over a hide: a resume continues the picture.
    spectrogram: Option<Spectrogram>,
    source: Option<Source>,
    speaker: Analyzer,
    music: MusicSource,
    spectra: Vec<(u64, Spectrum)>,
    error_logged: bool,
    in_memory: Frame,
    last_drawn: Frame,
    holder: Option<LockHolder>,
    overflow_logged: bool,
    custom_frame: Option<Frame>,
    next_custom_ns: i64,
    shutting_down: bool,
    quasar_pause: QuasarClockPause,
    viz_style_override: Option<Style>,
    clock_bars: bool,
    custom_viz: u8, // 0=none, 1=matrix, 2=stars, 3=pulse
    viz_tick: u64,
    next_viz_conf_ns: i64,
    ring_viz: Arc<RingVizState>,
    volume_hud: Option<(u8, i64)>,
    idle_ui: crate::idle_ui::IdleUi,
}

impl Screen<'_> {
    fn read(&mut self) -> Frame {
        let mut f = [0; FRAME_BYTES];
        self.fb.snapshot(&mut f);
        self.in_memory = f;
        f
    }

    fn write(&mut self, frame: &Frame) {
        self.in_memory = *frame;
        // Our own pan would queue behind the holders and leave io.sdk's memmove unwatched; theirs push it.
        if self.holder.as_ref().is_some_and(LockHolder::holding) {
            self.fb.store(frame);
            return;
        }
        match self.fb.show(frame) {
            Ok(()) => self.error_logged = false,
            Err(e) => {
                if !self.error_logged {
                    warn!("screen: pan: {e}");
                    self.error_logged = true;
                }
            }
        }
    }

    fn set_source(&mut self, source: Option<Source>) {
        if self.source == source {
            return;
        }
        self.source = source;
        self.inputs
            .speaker
            .store(source == Some(Source::Speaker), Ordering::Relaxed);
        self.inputs
            .music
            .store(source == Some(Source::Sendspin), Ordering::Relaxed);
        self.speaker.reset();
        self.music.stop();
        if source == Some(Source::Sendspin) {
            self.music.start(monotonic_ns());
        }
    }

    fn command(&mut self, cmd: Cmd) {
        match cmd {
            Cmd::Show {
                style,
                restart,
                source,
            } => {
                if !self.owner.showing() {
                    let current = self.read();
                    self.owner.start(&current);
                }
                let now = monotonic_ns();
                self.quasar_pause.set_paused(true, now);
                self.poll_viz_conf(now);
                let effective_style = self.viz_style_override.unwrap_or(style);
                let s = self
                    .spectrogram
                    .get_or_insert_with(|| Spectrogram::new(effective_style));
                s.set_style(effective_style);
                if restart {
                    s.reset();
                    self.speaker.reset();
                }
                self.set_source(Some(source));
            }
            Cmd::Hide => {
                self.set_source(None);
                self.ring_viz.level.store(0, Ordering::Relaxed);
                let now = monotonic_ns();
                if !self.shutting_down && self.load_custom_frame().is_some() {
                    self.next_custom_ns = 0;
                    self.poll_custom(now);
                    return;
                }
                self.quasar_pause.set_paused(false, now);
                self.release_lock();
                if let Some(clock) = self.owner.stop(now_ms(now)) {
                    self.write(&clock);
                }
            }
            Cmd::ForeignDraw => self.owner.foreign_draw(now_ms(monotonic_ns())),
            Cmd::VolumeHud(pct) => {
                let now = monotonic_ns();
                let until = now + 1_600_000_000; // show for 1.6s
                self.volume_hud = Some((pct, until));
                self.quasar_pause.set_paused(true, now);
                if !self.owner.showing() {
                    let current = self.read();
                    self.owner.start(&current);
                }
                let mut f = self.custom_frame.unwrap_or([0; FRAME_BYTES]);
                overlay_volume_hud(&mut f, pct);
                self.write(&f);
                self.last_drawn = f;
            }
        }
    }

    fn release_lock(&self) {
        if let Some(h) = &self.holder {
            h.release();
        }
    }

    fn watching(&self, ms: i64) -> bool {
        self.owner.watch(ms).is_some_and(|w| w.contains(&ms))
    }

    /// io.sdk's memmove may still be landing when we see its first bytes.
    fn settle(&mut self, ours: &Frame) {
        let end = monotonic_ns() + SETTLE_NS;
        while monotonic_ns() < end {
            if self.fb.differs(ours) {
                self.fb.store(ours);
            }
            std::hint::spin_loop();
        }
    }

    /// Spins: our frame back in memory before io.sdk's pan copies it means the clock never shows.
    fn guard_until(&mut self, end_ns: i64, tick_ns: Option<i64>) {
        if let Some(h) = &self.holder {
            h.hold_until(end_ns);
        }
        loop {
            if self.fb.differs(&self.in_memory) {
                let mut current = [0; FRAME_BYTES];
                let took = self.in_memory == self.last_drawn;
                if took {
                    let ours = self.last_drawn;
                    self.fb.take_over(&mut current, &ours);
                } else {
                    self.fb.snapshot(&mut current);
                }
                let ms = now_ms(monotonic_ns());
                match self.owner.guard(ms, &current) {
                    Some(f) => {
                        self.settle(&f);
                        if let Some(h) = &self.holder {
                            h.hold_until(monotonic_ns() + PUSH_NS);
                        }
                        self.write(&f);
                        return;
                    }
                    None if took => self.write(&current),
                    None => self.in_memory = current,
                }
                if !self.watching(ms) {
                    self.release_lock();
                    return;
                }
            }
            let ns = monotonic_ns();
            if ns >= end_ns || tick_ns.is_some_and(|t| ns >= t) {
                return;
            }
            std::hint::spin_loop();
        }
    }

    fn draw(&mut self, spectrum: Option<&Spectrum>) {
        if let Some(s) = spectrum {
            // Compute average energy from frame RGB brightness as a quick bass+level proxy
            // after rendering below.
            let _ = s;
        }
        let Some(spec) = self.spectrogram.as_mut() else {
            return;
        };
        let mut next = spec.render(spectrum);
        let sum: u32 = next.iter().map(|&b| u32::from(b)).sum();
        let avg = (sum as f32 / next.len() as f32).clamp(0.0, 255.0);
        let pct = ((avg * 2.2).min(100.0)) as u8;
        if self.ring_viz.enabled.load(Ordering::Relaxed) {
            self.ring_viz.level.store(pct, Ordering::Relaxed);
        }
        if self.custom_viz > 0 {
            self.viz_tick = self.viz_tick.wrapping_add(1);
            render_custom_viz(&mut next, self.custom_viz, pct, self.viz_tick);
        }
        if self.clock_bars {
            overlay_clock_bars(&mut next);
        }
        if let Some((pct, until)) = self.volume_hud {
            if monotonic_ns() < until {
                overlay_volume_hud(&mut next, pct);
            } else {
                self.volume_hud = None;
            }
        }
        let current = self.read();
        if let Some(f) = self.owner.frame(now_ms(monotonic_ns()), &current, &next) {
            self.write(&f);
            self.last_drawn = f;
        }
    }

    fn audio(&mut self, audio: Audio) {
        match (audio, self.source) {
            (Audio::Speaker(chunk), Some(Source::Speaker)) => {
                let mut spectra = std::mem::take(&mut self.spectra);
                spectra.clear();
                self.speaker.push(&chunk, &mut spectra);
                for (_, s) in &spectra {
                    self.draw(Some(s));
                }
                self.spectra = spectra;
            }
            (Audio::Music(chunk), Some(Source::Sendspin)) => {
                let kept = self.music.push(&chunk);
                if !kept && !self.overflow_logged {
                    warn!("screen: spectrum queue overflow");
                }
                self.overflow_logged = !kept;
            }
            _ => {}
        }
    }

    fn load_custom_frame(&self) -> Option<Frame> {
        let bytes = std::fs::read(CUSTOM_FRAME_PATH).ok()?;
        let frame: Frame = bytes.try_into().ok()?;
        Some(frame)
    }

    fn poll_viz_conf(&mut self, now_ns: i64) {
        if now_ns < self.next_viz_conf_ns {
            return;
        }
        self.next_viz_conf_ns = now_ns + VIZ_CONF_TICK_NS;
        let mut parsed_style = None;
        let mut clock_bars = false;
        let mut custom_viz: u8 = 0;
        let mut ring_mode: u8 = 0;
        if let Ok(txt) = std::fs::read_to_string(VIZ_CONF_PATH) {
            for line in txt.lines() {
                if let Some((k, v)) = line.split_once('=') {
                    match k.trim() {
                        "viz_style" => {
                            let val = v.trim();
                            if val == "clockBars" {
                                clock_bars = true;
                                parsed_style = Some(Style::BarsBottom);
                            } else if val == "matrix" {
                                custom_viz = 1;
                                parsed_style = Some(Style::BarsBottom);
                            } else if val == "stars" {
                                custom_viz = 2;
                                parsed_style = Some(Style::BarsBottom);
                            } else if val == "pulse" {
                                custom_viz = 3;
                                parsed_style = Some(Style::BarsBottom);
                            } else {
                                parsed_style = match val {
                                    "flame" => Some(Style::Flame),
                                    "waveCenter" => Some(Style::WaveCenter),
                                    "pads" => Some(Style::Pads),
                                    "barsBottom" => Some(Style::BarsBottom),
                                    "barsCenter" => Some(Style::BarsCenter),
                                    "bricksSmall" => Some(Style::BricksSmall),
                                    _ => None,
                                };
                            }
                        }
                        "viz_ring" => {
                            ring_mode = match v.trim() {
                                "vu" => 1,
                                "pulse" => 2,
                                "rainbow" => 3,
                                "fire" => 4,
                                "custom" => 5,
                                _ => 0,
                            };
                        }
                        _ => {}
                    }
                }
            }
        }
        self.clock_bars = clock_bars;
        self.custom_viz = custom_viz;
        self.ring_viz.mode.store(ring_mode, Ordering::Relaxed);
        self.ring_viz.enabled.store(ring_mode > 0, Ordering::Relaxed);
        if ring_mode == 0 {
            self.ring_viz.level.store(0, Ordering::Relaxed);
        }
        if parsed_style != self.viz_style_override {
            self.viz_style_override = parsed_style;
            if let (Some(style), Some(spec)) = (parsed_style, self.spectrogram.as_mut()) {
                spec.set_style(style);
            }
        }
    }

    fn poll_custom(&mut self, now_ns: i64) {
        if self.source.is_some() || self.shutting_down {
            return;
        }
        let native_frame = self.idle_ui.render(now_ns);
        let frame_opt = if self.idle_ui.enabled() {
            native_frame
        } else {
            if now_ns < self.next_custom_ns {
                return;
            }
            self.next_custom_ns = now_ns + CUSTOM_TICK_NS;
            self.load_custom_frame()
        };
        if let Some(frame) = frame_opt {
            self.quasar_pause.set_paused(true, now_ns);
            self.custom_frame = Some(frame);
            if !self.owner.showing() {
                let current = self.read();
                self.owner.start(&current);
            }
            let mut next = frame;
            if let Some((pct, until)) = self.volume_hud {
                if now_ns < until {
                    overlay_volume_hud(&mut next, pct);
                } else {
                    self.volume_hud = None;
                }
            }
            let current = self.read();
            if let Some(f) = self.owner.frame(now_ms(now_ns), &current, &next) {
                self.write(&f);
                self.last_drawn = f;
            }
        } else if !self.idle_ui.enabled() && self.custom_frame.take().is_some() {
            self.quasar_pause.set_paused(false, now_ns);
            self.release_lock();
            if let Some(clock) = self.owner.stop(now_ms(now_ns)) {
                self.write(&clock);
            }
        }
    }

    fn tick(&mut self, now_ns: i64) {
        let spectrum = self.music.tick(now_ns);
        self.draw(spectrum.as_ref());
    }
}

fn run(
    fb: FbMap,
    holder: Option<LockHolder>,
    cmds: &Receiver<Cmd>,
    inputs: &Inputs,
    ring_viz: Arc<RingVizState>,
) {
    // A preempted guard lets the lock holder's next pan push io.sdk's clock itself.
    if let Err(e) = crate::sys::realtime_lowest() {
        warn!("screen: priority: {e}");
    }
    let mut screen = Screen {
        fb,
        inputs,
        owner: ScreenOwner::default(),
        spectrogram: None,
        source: None,
        speaker: Analyzer::new(SPEAKER_RATE),
        music: MusicSource::default(),
        spectra: Vec::new(),
        error_logged: false,
        in_memory: [0; FRAME_BYTES],
        last_drawn: [0; FRAME_BYTES],
        holder,
        overflow_logged: false,
        custom_frame: None,
        next_custom_ns: 0,
        shutting_down: false,
        quasar_pause: QuasarClockPause::default(),
        viz_style_override: None,
        clock_bars: false,
        custom_viz: 0,
        viz_tick: 0,
        next_viz_conf_ns: 0,
        ring_viz,
        volume_hud: None,
        idle_ui: crate::idle_ui::IdleUi::default(),
    };
    let mut audio_open = true;
    loop {
        loop {
            match cmds.try_recv() {
                Ok(cmd) => screen.command(cmd),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    screen.shutting_down = true;
                    screen.command(Cmd::Hide);
                    return;
                }
            }
        }
        let ns = monotonic_ns();
        screen.poll_viz_conf(ns);
        screen.poll_custom(ns);
        let tick = screen.music.next_tick_ns();
        if tick.is_some_and(|t| t <= ns) {
            screen.tick(ns);
            continue;
        }
        let ms = now_ms(ns);
        let watch = screen.owner.watch(ms);
        if let Some(w) = watch.as_ref().filter(|w| w.contains(&ms)) {
            let end_ns = w.end * 1_000_000;
            // Audio waits out a known window: a draw there could meet the tick unguarded.
            if !screen.owner.hunting(ms) {
                screen.guard_until(end_ns, tick);
                continue;
            }
            if audio_open {
                match inputs.rx.try_recv() {
                    Ok(audio) => {
                        screen.audio(audio);
                        continue;
                    }
                    Err(TryRecvError::Empty) => {}
                    Err(TryRecvError::Disconnected) => audio_open = false,
                }
            }
            screen.guard_until(end_ns.min(ns + GUARD_SLICE_NS), tick);
            continue;
        }
        let until_watch = watch
            .filter(|w| w.start > ms)
            .map(|w| Duration::from_millis(u64::try_from(w.start - ms).unwrap_or(0)));
        let until_tick = tick.map(|t| Duration::from_nanos(u64::try_from(t - ns).unwrap_or(0)));
        let wait = [until_watch, until_tick]
            .into_iter()
            .flatten()
            .fold(POLL, Duration::min);
        if audio_open {
            match inputs.rx.recv_timeout(wait) {
                Ok(audio) => screen.audio(audio),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => audio_open = false,
            }
            continue;
        }
        match cmds.recv_timeout(wait) {
            Ok(cmd) => screen.command(cmd),
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => {
                screen.shutting_down = true;
                screen.command(Cmd::Hide);
                return;
            }
        }
    }
}


/// Overlay a crisp 3x5 HH:MM clock in the upper band (y=1..6) while keeping spectrum bars below.
fn render_custom_viz(frame: &mut Frame, mode: u8, level_pct: u8, tick: u64) {
    const W: usize = 25;
    const H: usize = 16;
    let lvl = (level_pct as f32 / 100.0).clamp(0.12, 1.0);
    frame.fill(0);
    let mut set_px = |x: usize, y: usize, v: u8| {
        if x < W && y < H {
            let idx = (y * W + x) * 3;
            frame[idx] = v;
            frame[idx + 1] = v;
            frame[idx + 2] = v;
        }
    };
    match mode {
        1 => {
            // "Matrix" falling rain with fading trails driven by audio level
            let speed = 1 + (level_pct / 45) as u64;
            for x in 0..W {
                let hash = ((x as u64).wrapping_mul(37) + 13) % 19;
                if (x % 2 == 1) && lvl < 0.45 && hash > 9 {
                    continue;
                }
                let period = 18 + (hash % 11);
                let head = ((tick.wrapping_mul(speed) / 2).wrapping_add(hash.wrapping_mul(3))) % period;
                let tail_len = (3 + (lvl * 5.0) as usize).min(7);
                for t in 0..tail_len {
                    let y = head as isize - t as isize;
                    if (0..H as isize).contains(&y) {
                        let fade = (1.0 - t as f32 / tail_len as f32).powf(1.4);
                        let v = (255.0 * fade * (0.45 + 0.55 * lvl)).clamp(0.0, 255.0) as u8;
                        set_px(x, y as usize, v);
                    }
                }
            }
        }
        2 => {
            // Starfield twinkling bursts reactive to track energy
            let count = (6 + (lvl * 22.0) as usize).min(28);
            for i in 0..count {
                let seed = (i as u64).wrapping_mul(2654435761) ^ (tick / 2).wrapping_mul(97);
                let x = (seed % W as u64) as usize;
                let y = ((seed >> 8) % H as u64) as usize;
                let phase = ((tick + (i as u64) * 5) % 16) as f32 / 16.0;
                let twinkle = (phase * std::f32::consts::PI).sin();
                let v = (255.0 * twinkle * (0.35 + 0.65 * lvl)).clamp(0.0, 255.0) as u8;
                set_px(x, y, v);
            }
        }
        _ => {
            // Concentric radial pulse wave expanding from center on beats
            let (cx, cy) = (12.0f32, 7.5f32);
            let r_wave = ((tick as f32 * (0.35 + lvl * 0.45)) % 14.0);
            for y in 0..H {
                for x in 0..W {
                    let dx = x as f32 - cx;
                    let dy = (y as f32 - cy) * 1.15;
                    let d = (dx * dx + dy * dy).sqrt();
                    let dist = (d - r_wave).abs();
                    if dist < 2.2 {
                        let fade = (1.0 - dist / 2.2) * (1.0 - r_wave / 15.0).max(0.2);
                        let v = (255.0 * fade * lvl).clamp(0.0, 255.0) as u8;
                        set_px(x, y, v);
                    }
                }
            }
        }
    }
}

fn overlay_clock_bars(frame: &mut Frame) {
    const W: usize = 25;
    const DIGITS: [[u8; 5]; 10] = [
        [0b111, 0b101, 0b101, 0b101, 0b111], // 0
        [0b010, 0b110, 0b010, 0b010, 0b111], // 1
        [0b111, 0b001, 0b111, 0b100, 0b111], // 2
        [0b111, 0b001, 0b111, 0b001, 0b111], // 3
        [0b101, 0b101, 0b111, 0b001, 0b001], // 4
        [0b111, 0b100, 0b111, 0b001, 0b111], // 5
        [0b111, 0b100, 0b111, 0b101, 0b111], // 6
        [0b111, 0b001, 0b010, 0b010, 0b010], // 7
        [0b111, 0b101, 0b111, 0b101, 0b111], // 8
        [0b111, 0b101, 0b111, 0b001, 0b111], // 9
    ];
    let epoch_s = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs()) as i64;
    // Moscow local offset (UTC+3) matching station TZ=MSK-3
    let local_s = epoch_s + 3 * 3600;
    let day_s = local_s.rem_euclid(86_400);
    let hh = (day_s / 3600) as usize;
    let mm = ((day_s % 3600) / 60) as usize;
    let show_colon = (day_s % 2) == 0;

    // Clear top band (y=0..8) so clock stays readable over loud tracks
    for y in 0..8 {
        let start = y * W * 3;
        frame[start..start + W * 3].fill(0);
    }

    let mut draw_digit = |x0: usize, d: usize| {
        let glyph = DIGITS[d % 10];
        for (dy, row) in glyph.iter().enumerate() {
            for dx in 0..3 {
                if (row >> (2 - dx)) & 1 == 1 {
                    let idx = ((1 + dy) * W + (x0 + dx)) * 3;
                    frame[idx] = 255;
                    frame[idx + 1] = 240;
                    frame[idx + 2] = 210;
                }
            }
        }
    };
    draw_digit(3, hh / 10);
    draw_digit(7, hh % 10);
    draw_digit(14, mm / 10);
    draw_digit(18, mm % 10);
    if show_colon {
        for y in [2usize, 4usize] {
            let idx = (y * W + 11) * 3;
            frame[idx] = 255;
            frame[idx + 1] = 240;
            frame[idx + 2] = 210;
        }
    }
}

/// Overlay volume percentage (0..100) centered on the 25x16 matrix with a bottom progress bar.
fn overlay_volume_hud(frame: &mut Frame, pct: u8) {
    const W: usize = 25;
    const H: usize = 16;
    const DIGITS: [[u8; 5]; 10] = [
        [0b111, 0b101, 0b101, 0b101, 0b111],
        [0b010, 0b110, 0b010, 0b010, 0b111],
        [0b111, 0b001, 0b111, 0b100, 0b111],
        [0b111, 0b001, 0b111, 0b001, 0b111],
        [0b101, 0b101, 0b111, 0b001, 0b001],
        [0b111, 0b100, 0b111, 0b001, 0b111],
        [0b111, 0b100, 0b111, 0b101, 0b111],
        [0b111, 0b001, 0b010, 0b010, 0b010],
        [0b111, 0b101, 0b111, 0b101, 0b111],
        [0b111, 0b101, 0b111, 0b001, 0b111],
    ];
    frame.fill(0);

    let text = pct.to_string();
    let total_w = text.len() * 4 - 1;
    let start_x = (W.saturating_sub(total_w)) / 2;
    for (ci, ch) in text.bytes().enumerate() {
        let d = (ch - b'0') as usize;
        let glyph = DIGITS[d.min(9)];
        let x0 = start_x + ci * 4;
        for (dy, row) in glyph.iter().enumerate() {
            for dx in 0..3 {
                if (row >> (2 - dx)) & 1 == 1 {
                    let y = 3 + dy;
                    let x = x0 + dx;
                    if x < W && y < H {
                        let idx = (y * W + x) * 3;
                        frame[idx] = 255;
                        frame[idx + 1] = 255;
                        frame[idx + 2] = 255;
                    }
                }
            }
        }
    }

    // Progress bar on rows 11..13
    let lit = ((u32::from(pct) * (W as u32 - 2) + 50) / 100) as usize;
    for x in 1..(W - 1) {
        let (r, g, b) = if x - 1 < lit {
            if pct > 80 {
                (255, 90, 60)
            } else {
                (90, 220, 140)
            }
        } else {
            (25, 25, 25)
        };
        for y in 11..=12 {
            let idx = (y * W + x) * 3;
            frame[idx] = r;
            frame[idx + 1] = g;
            frame[idx + 2] = b;
        }
    }
}
