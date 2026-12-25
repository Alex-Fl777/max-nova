//! Pause and resume `com.yandex.io.sdk` stock clock rendering in process memory
//! (`YandexStationFrontalController::isInitialized_`), so it stops overwriting `/dev/graphics/fb4`
//! without killing or restarting `com.yandex.io.sdk`.
//!
//! Adapted from YOpenSOS/maxpkg `crates/hal/src/modules/canvas/quasar_pause.rs`.

use std::fs::{self, OpenOptions};
use std::io::BufRead;
use std::os::unix::fs::FileExt;

use log::info;

const RECHECK_INTERVAL_NS: i64 = 5_000_000_000;

#[derive(Default)]
pub struct QuasarClockPause {
    paused: bool,
    cached: Option<(u32, u64)>,
    next_check_ns: i64,
}

impl QuasarClockPause {
    pub fn set_paused(&mut self, pause: bool, now_ns: i64) {
        if pause == self.paused && (!pause || now_ns < self.next_check_ns) {
            return;
        }
        self.next_check_ns = now_ns + RECHECK_INTERVAL_NS;
        if pause {
            let pid_changed = self
                .cached
                .is_some_and(|(pid, _)| !is_quasar_pid_alive(pid));
            if pid_changed {
                self.cached = None;
            }
            if self.cached.is_none() {
                self.cached = find_quasar_controller_addr();
                if let Some((pid, addr)) = self.cached {
                    info!("screen: quasar_pause target pid={pid} addr=0x{addr:x}");
                }
            }
            if let Some((pid, addr)) = self.cached {
                if write_flag(pid, addr, 0) {
                    if !self.paused {
                        info!("screen: paused io.sdk frontal clock (pid={pid})");
                    }
                    self.paused = true;
                } else {
                    self.cached = None;
                }
            }
        } else if self.paused {
            if let Some((pid, addr)) = self.cached {
                if write_flag(pid, addr, 1) {
                    info!("screen: resumed io.sdk frontal clock (pid={pid})");
                }
            }
            self.paused = false;
            self.cached = None;
        }
    }
}

impl Drop for QuasarClockPause {
    fn drop(&mut self) {
        if self.paused {
            if let Some((pid, addr)) = self.cached {
                let _ = write_flag(pid, addr, 1);
            }
            self.paused = false;
        }
    }
}

fn write_flag(pid: u32, addr: u64, value: u8) -> bool {
    let mem_path = format!("/proc/{pid}/mem");
    let Ok(file) = OpenOptions::new().read(true).write(true).open(mem_path) else {
        return false;
    };
    file.write_all_at(&[value], addr).is_ok()
}

fn is_quasar_pid_alive(pid: u32) -> bool {
    fs::read(format!("/proc/{pid}/cmdline"))
        .is_ok_and(|c| c.starts_with(b"com.yandex.io.sdk"))
}

fn find_quasar_pid() -> Option<u32> {
    let entries = fs::read_dir("/proc").ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name();
        let s = name.to_string_lossy();
        if let Ok(pid) = s.parse::<u32>() {
            if let Ok(cmdline) = fs::read(entry.path().join("cmdline")) {
                if cmdline.starts_with(b"com.yandex.io.sdk\0")
                    || cmdline.starts_with(b"com.yandex.io.sdk")
                {
                    return Some(pid);
                }
            }
        }
    }
    None
}

fn find_quasar_controller_addr() -> Option<(u32, u64)> {
    let pid = find_quasar_pid()?;
    let maps_file = fs::File::open(format!("/proc/{pid}/maps")).ok()?;
    let lines: Vec<String> = std::io::BufReader::new(maps_file)
        .lines()
        .map_while(Result::ok)
        .collect();

    let mut fb4_mmap_addr: u64 = 0;
    for line in &lines {
        if line.contains("/dev/graphics/fb4") || line.contains("/dev/fb4") {
            let range = line.split_whitespace().next()?;
            let start_hex = range.split('-').next()?;
            fb4_mmap_addr = u64::from_str_radix(start_hex, 16).ok()?;
            break;
        }
    }
    if fb4_mmap_addr == 0 {
        return None;
    }

    let mem_file = fs::File::open(format!("/proc/{pid}/mem")).ok()?;
    let mut chunk = vec![0u8; 256 * 1024];

    for line in &lines {
        let mut parts = line.split_whitespace();
        let Some(range) = parts.next() else { continue };
        let Some(perms) = parts.next() else { continue };
        if !perms.starts_with("rw") || !perms.ends_with('p') {
            continue;
        }
        if line.contains("/dev/ashmem/") {
            continue;
        }
        let mut bounds = range.split('-');
        let start = u64::from_str_radix(bounds.next()?, 16).ok()?;
        let end = u64::from_str_radix(bounds.next()?, 16).ok()?;
        if start < 0x50_0000_0000 || (end - start) < 4096 || (end - start) > 64 * 1024 * 1024 {
            continue;
        }

        let mut cur = start;
        while cur < end {
            let to_read = ((end - cur) as usize).min(chunk.len());
            let Ok(n) = mem_file.read_at(&mut chunk[..to_read], cur) else {
                break;
            };
            if n < 24 {
                break;
            }
            let mut off = 0;
            while off <= n - 24 {
                let cand_ptr = u64::from_ne_bytes(chunk[off..off + 8].try_into().ok()?);
                if cand_ptr == fb4_mmap_addr {
                    let cand_h = i32::from_ne_bytes(chunk[off + 16..off + 20].try_into().ok()?);
                    let cand_w = i32::from_ne_bytes(chunk[off + 20..off + 24].try_into().ok()?);
                    if cand_h == 16 && cand_w == 25 {
                        let fb_ptr_va = cur + (off as u64);
                        let mut hdr = [0u8; 288];
                        if fb_ptr_va >= 256 && mem_file.read_at(&mut hdr, fb_ptr_va - 256).is_ok() {
                            let mut best_rel: i64 = -224;
                            for rel in (-232..=-192).step_by(8) {
                                let i1 = (256 + rel - 24) as usize;
                                let i2 = (256 + rel - 8) as usize;
                                let vp1 = u64::from_ne_bytes(hdr[i1..i1 + 8].try_into().ok()?);
                                let vp2 = u64::from_ne_bytes(hdr[i2..i2 + 8].try_into().ok()?);
                                if vp2 > vp1 && (vp2 - vp1) >= 0x30 && (vp2 - vp1) <= 0x100 {
                                    best_rel = rel;
                                    break;
                                }
                            }
                            let is_init_addr = (fb_ptr_va as i64 + best_rel) as u64;
                            return Some((pid, is_init_addr));
                        }
                    }
                }
                off += 8;
            }
            cur += n as u64;
        }
    }
    None
}
