use std::fmt::Display;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use log::{error, info};
use max_wake::command::CommandSpotter;
use max_wake::spotter::{AcousticModel, Detection, Spotter};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

use crate::capture::SpotterAudio;
use crate::mww::MwwEngine;

/// ~0.6 s: rides out a slow inference without firing on stale audio.
const QUEUE_CHUNKS: usize = 32;
const STOP_POLL: Duration = Duration::from_millis(200);

#[derive(Debug)]
pub enum SpotEvent {
    Wake {
        /// End of the hit frame's window, the stock `spotter_get_unhandled_nbytes` anchor: still
        /// inside the tail of the word.
        end: u64,
        phrase: String,
    },
    Command {
        phrase: String,
    },
}

pub struct WakeHandle {
    enabled: Arc<AtomicBool>,
    stop: Arc<AtomicBool>,
    active: Arc<Mutex<String>>,
    thread: Option<JoinHandle<()>>,
}

pub type Spawned = (
    WakeHandle,
    SyncSender<SpotterAudio>,
    UnboundedReceiver<SpotEvent>,
);

pub fn spawn<M>(
    spotter: Option<Spotter<M>>,
    mww_engines: Vec<MwwEngine>,
    commands: Option<CommandSpotter>,
    initial_active: String,
) -> Option<Spawned>
where
    M: AcousticModel + Send + 'static,
    M::Error: Display,
{
    if spotter.is_none() && mww_engines.is_empty() && commands.is_none() {
        return None;
    }
    let (audio_tx, audio_rx) = mpsc::sync_channel(QUEUE_CHUNKS);
    let (events, rx) = unbounded_channel();
    let enabled = Arc::new(AtomicBool::new(true));
    let stop = Arc::new(AtomicBool::new(false));
    let active = Arc::new(Mutex::new(initial_active));
    let (e, s, a) = (enabled.clone(), stop.clone(), active.clone());
    let thread = std::thread::Builder::new()
        .name("wake".into())
        .spawn(move || run(spotter, mww_engines, commands, &e, &s, &a, &audio_rx, &events))
        .map_err(|e| error!("wake: thread: {e}"))
        .ok();
    let handle = WakeHandle {
        enabled,
        stop,
        active,
        thread,
    };
    Some((handle, audio_tx, rx))
}

#[allow(clippy::too_many_arguments)]
fn run<M>(
    mut spotter: Option<Spotter<M>>,
    mut mww_engines: Vec<MwwEngine>,
    mut commands: Option<CommandSpotter>,
    enabled: &AtomicBool,
    stop: &AtomicBool,
    active: &Mutex<String>,
    audio: &Receiver<SpotterAudio>,
    events: &UnboundedSender<SpotEvent>,
) where
    M: AcousticModel,
    M::Error: Display,
{
    let mut detections = Vec::new();
    let mut failures = 0u64;
    let mut next_pos = None;
    let mut prev_active = String::new();
    while !stop.load(Ordering::Relaxed) {
        let chunk = match audio.recv_timeout(STOP_POLL) {
            Ok(c) => c,
            Err(RecvTimeoutError::Timeout) => continue,
            Err(RecvTimeoutError::Disconnected) => return,
        };
        if !enabled.load(Ordering::Relaxed) {
            continue;
        }
        let cur_active = active.lock().map(|g| g.clone()).unwrap_or_default();
        if cur_active != prev_active {
            info!("wake: active model -> '{cur_active}'");
            if let Some(s) = spotter.as_mut() {
                s.reset();
            }
            for eng in &mut mww_engines {
                eng.reset();
            }
            prev_active = cur_active.clone();
        }

        if cur_active == "no_wake_word" || cur_active.is_empty() {
            // disabled
        } else if cur_active.eq_ignore_ascii_case("alisa")
            || cur_active.eq_ignore_ascii_case("алиса")
            || cur_active.to_lowercase() == crate::WAKE_PHRASE.to_lowercase()
        {
            if let Some(spotter) = spotter.as_mut() {
                detections.clear();
                let pushed = spotter.push(
                    chunk.pos,
                    &chunk.omni,
                    &chunk.bnr,
                    &chunk.raw,
                    &mut detections,
                );
                if let Err(e) = pushed {
                    failures += 1;
                    if failures.is_power_of_two() {
                        error!("wake: model: {e} ({failures} failures)");
                    }
                }
                for d in &detections {
                    match *d {
                        Detection::Wake { end, confidence } => {
                            info!("wake: confidence {confidence:.3}");
                            let _ = events.send(SpotEvent::Wake {
                                end,
                                phrase: crate::WAKE_PHRASE.to_owned(),
                            });
                        }
                        Detection::Blocked {
                            confidence, filter, ..
                        } => info!(
                            "wake: confidence {confidence:.3} blocked by the frequency filter ({filter:.2})"
                        ),
                    }
                }
            }
        } else if let Some(eng) = mww_engines
            .iter_mut()
            .find(|e| e.id.eq_ignore_ascii_case(&cur_active) || e.phrase.eq_ignore_ascii_case(&cur_active))
        {
            if let Some(prob) = eng.push(&chunk.omni) {
                let end = chunk.pos + chunk.omni.len() as u64;
                info!("wake: '{}' confidence {prob:.3}", eng.phrase);
                let _ = events.send(SpotEvent::Wake {
                    end,
                    phrase: eng.phrase.clone(),
                });
            }
        }

        if let Some(commands) = commands.as_mut() {
            if next_pos.is_some_and(|p| p != chunk.pos) {
                commands.reset();
            }
            next_pos = Some(chunk.pos + chunk.omni.len() as u64);
            for hit in commands.push(&chunk.omni) {
                info!("command: '{}' confidence {:.3}", hit.phrase, hit.confidence);
                let _ = events.send(SpotEvent::Command { phrase: hit.phrase });
            }
        }
    }
}

impl WakeHandle {
    pub fn set_enabled(&self, on: bool) {
        self.enabled.store(on, Ordering::Relaxed);
    }

    pub fn set_active(&self, id_or_phrase: &str) {
        if let Ok(mut g) = self.active.lock() {
            *g = id_or_phrase.to_owned();
        }
    }
}

impl Drop for WakeHandle {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}
