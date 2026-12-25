//! Full-duplex Gemini Live client bridging `pulsar-max` (mic + AAudio speaker)
//! to `gemini-live-bridge` on your bridge server (default port `9090`).
//!
//! Controlled at runtime by `/data/pulsar-max/gemini.conf`:
//!   enabled=1
//!   host=<bridge-ip>
//!   port=9090

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, SyncSender};
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use log::{info, warn};

use crate::aaudio;
use crate::ring::RingVizState;

const CONF_PATH: &str = "/data/pulsar-max/gemini.conf";
const MSG_AUDIO_IN: u8 = 0x01;
const MSG_END_IN: u8 = 0x02;
const MSG_AUDIO_OUT: u8 = 0x10;
const MSG_INTERRUPT_OUT: u8 = 0x11;
const MSG_DONE_OUT: u8 = 0x12;
const OUT_RATE: u32 = 24_000;
const TX_QUEUE: usize = 64;

#[derive(Clone, Debug)]
struct Config {
    enabled: bool,
    addr: String,
}

fn load_config() -> Config {
    let mut enabled = false;
    let mut host = String::new();
    let mut port: u16 = 9090;
    if let Ok(txt) = std::fs::read_to_string(CONF_PATH) {
        for line in txt.lines() {
            let Some((k, v)) = line.split_once('=') else {
                continue;
            };
            match k.trim() {
                "enabled" => enabled = matches!(v.trim(), "1" | "true" | "yes" | "on"),
                "host" => {
                    let h = v.trim();
                    if !h.is_empty() {
                        host = h.to_string();
                    }
                }
                "port" => {
                    if let Ok(p) = v.trim().parse::<u16>() {
                        port = p;
                    }
                }
                _ => {}
            }
        }
    }
    Config {
        enabled,
        addr: format!("{host}:{port}"),
    }
}

pub struct GeminiLiveClient {
    active: Arc<AtomicBool>,
    stop: Arc<AtomicBool>,
    tx: Option<SyncSender<Vec<u8>>>,
    ring_viz: Arc<RingVizState>,
}

impl GeminiLiveClient {
    pub fn new(ring_viz: Arc<RingVizState>) -> Self {
        Self {
            active: Arc::new(AtomicBool::new(false)),
            stop: Arc::new(AtomicBool::new(false)),
            tx: None,
            ring_viz,
        }
    }

    pub fn enabled(&self) -> bool {
        load_config().enabled
    }

    pub fn active(&self) -> bool {
        self.active.load(Ordering::Relaxed)
    }

    pub fn stop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        self.tx.take();
        self.active.store(false, Ordering::Relaxed);
        self.ring_viz.gemini_active.store(false, Ordering::Relaxed);
    }

    pub fn send_audio(&self, samples: &[i16]) {
        if !self.active() {
            return;
        }
        let Some(tx) = &self.tx else {
            return;
        };
        let mut bytes = Vec::with_capacity(samples.len() * 2);
        for &s in samples {
            bytes.extend_from_slice(&s.to_le_bytes());
        }
        let _ = tx.try_send(bytes);
    }

    pub fn start(&mut self, preroll: &[i16]) {
        let cfg = load_config();
        if !cfg.enabled {
            return;
        }
        if self.active() {
            self.stop();
        }
        let (tx, rx) = mpsc::sync_channel::<Vec<u8>>(TX_QUEUE);
        if !preroll.is_empty() {
            let mut bytes = Vec::with_capacity(preroll.len() * 2);
            for &s in preroll {
                bytes.extend_from_slice(&s.to_le_bytes());
            }
            let _ = tx.try_send(bytes);
        }

        let active = Arc::new(AtomicBool::new(true));
        let stop = Arc::new(AtomicBool::new(false));
        let rv = self.ring_viz.clone();
        rv.gemini_active.store(true, Ordering::Relaxed);
        self.active = active.clone();
        self.stop = stop.clone();
        self.tx = Some(tx);

        let addr = cfg.addr;
        let _ = thread::Builder::new()
            .name("gemini-live".into())
            .spawn(move || {
                info!("gemini_live: connecting to {addr}");
                let stream = match addr
                    .parse()
                    .ok()
                    .and_then(|sa| TcpStream::connect_timeout(&sa, Duration::from_secs(4)).ok())
                {
                    Some(s) => s,
                    None => {
                        warn!("gemini_live: failed to connect to {addr}");
                        rv.gemini_active.store(false, Ordering::Relaxed);
                        active.store(false, Ordering::Relaxed);
                        return;
                    }
                };
                let _ = stream.set_nodelay(true);
                let Ok(mut writer) = stream.try_clone() else {
                    rv.gemini_active.store(false, Ordering::Relaxed);
                    active.store(false, Ordering::Relaxed);
                    return;
                };
                let mut reader = stream;

                let stop_tx = stop.clone();
                let active_tx = active.clone();
                let up = thread::spawn(move || {
                    while !stop_tx.load(Ordering::Relaxed) && active_tx.load(Ordering::Relaxed) {
                        match rx.recv_timeout(Duration::from_millis(200)) {
                            Ok(pcm) => {
                                if write_frame(&mut writer, MSG_AUDIO_IN, &pcm).is_err() {
                                    break;
                                }
                            }
                            Err(mpsc::RecvTimeoutError::Timeout) => {}
                            Err(mpsc::RecvTimeoutError::Disconnected) => break,
                        }
                    }
                    let _ = write_frame(&mut writer, MSG_END_IN, &[]);
                });

                let mut spk: Option<aaudio::Stream> = None;
                let mut hdr = [0u8; 5];
                while !stop.load(Ordering::Relaxed) {
                    if reader.read_exact(&mut hdr).is_err() {
                        break;
                    }
                    let msg_type = hdr[0];
                    let len = u32::from_le_bytes([hdr[1], hdr[2], hdr[3], hdr[4]]) as usize;
                    if len > 2 * 1024 * 1024 {
                        break;
                    }
                    let mut payload = vec![0u8; len];
                    if len > 0 && reader.read_exact(&mut payload).is_err() {
                        break;
                    }
                    match msg_type {
                        MSG_AUDIO_OUT => {
                            if spk.is_none() {
                                match aaudio::Stream::open_output(OUT_RATE, 1) {
                                    Ok(s) => spk = Some(s),
                                    Err(e) => warn!("gemini_live: aaudio open: {e}"),
                                }
                            }
                            if let Some(s) = spk.as_mut() {
                                // Write ALL frames cleanly (never drop partial writes -> fixes stuttering!)
                                let mut offset = 0usize;
                                let total_frames = payload.len() / 2;
                                while offset < total_frames && !stop.load(Ordering::Relaxed) {
                                    let byte_off = offset * 2;
                                    let remaining = total_frames - offset;
                                    match s.write(&payload[byte_off..], remaining, 1000) {
                                        Ok(w) if w > 0 => offset += w,
                                        Ok(_) => thread::sleep(Duration::from_millis(5)),
                                        Err(e) => {
                                            warn!("gemini_live: aaudio write: {e}");
                                            spk = None;
                                            break;
                                        }
                                    }
                                }
                            }
                        }
                        MSG_INTERRUPT_OUT => {
                            info!("gemini_live: barge-in interrupt -> flush AAudio");
                            spk = None; // Drop flushes/closes AAudio immediately
                        }
                        MSG_DONE_OUT => {
                            info!("gemini_live: session done");
                            break;
                        }
                        _ => {}
                    }
                }
                drop(spk);
                stop.store(true, Ordering::Relaxed);
                rv.gemini_active.store(false, Ordering::Relaxed);
                active.store(false, Ordering::Relaxed);
                let _ = up.join();
                info!("gemini_live: closed");
            });
    }
}

fn write_frame(w: &mut TcpStream, msg_type: u8, payload: &[u8]) -> std::io::Result<()> {
    let mut hdr = [0u8; 5];
    hdr[0] = msg_type;
    let len = (payload.len() as u32).to_le_bytes();
    hdr[1..5].copy_from_slice(&len);
    w.write_all(&hdr)?;
    if !payload.is_empty() {
        w.write_all(payload)?;
    }
    w.flush()
}
