use std::ffi::c_void;
use std::fs;
use std::path::Path;

use log::{info, warn};

unsafe extern "C" {
    fn mww_create(
        model_data: *const u8,
        model_len: usize,
        arena_size: usize,
        step_ms: u8,
        sliding_window: u8,
        cutoff: f32,
    ) -> *mut c_void;
    fn mww_push_audio(
        h: *mut c_void,
        pcm: *const i16,
        samples: usize,
        out_prob: *mut f32,
    ) -> i32;
    fn mww_reset(h: *mut c_void);
    fn mww_destroy(h: *mut c_void);
}

#[derive(Clone, Debug)]
pub struct MwwManifest {
    pub id: String,
    pub phrase: String,
    pub model_bytes: Vec<u8>,
    pub arena_size: usize,
    pub step_ms: u8,
    pub sliding_window: u8,
    pub cutoff: f32,
}

pub struct MwwEngine {
    pub id: String,
    pub phrase: String,
    ptr: *mut c_void,
}

unsafe impl Send for MwwEngine {}

impl MwwEngine {
    pub fn from_manifest(m: &MwwManifest) -> Result<Self, String> {
        let ptr = unsafe {
            mww_create(
                m.model_bytes.as_ptr(),
                m.model_bytes.len(),
                m.arena_size,
                m.step_ms,
                m.sliding_window,
                m.cutoff,
            )
        };
        if ptr.is_null() {
            return Err(format!("mww_create failed for '{}'", m.phrase));
        }
        Ok(Self {
            id: m.id.clone(),
            phrase: m.phrase.clone(),
            ptr,
        })
    }

    pub fn push(&mut self, pcm: &[i16]) -> Option<f32> {
        let mut prob = 0.0f32;
        let rc = unsafe { mww_push_audio(self.ptr, pcm.as_ptr(), pcm.len(), &mut prob) };
        if rc == 1 { Some(prob) } else { None }
    }

    pub fn reset(&mut self) {
        unsafe { mww_reset(self.ptr) };
    }
}

impl Drop for MwwEngine {
    fn drop(&mut self) {
        if !self.ptr.is_null() {
            unsafe { mww_destroy(self.ptr) };
            self.ptr = std::ptr::null_mut();
        }
    }
}

fn json_str(json: &str, key: &str) -> Option<String> {
    let needle = format!("\"{key}\"");
    let idx = json.find(&needle)?;
    let rest = &json[idx + needle.len()..];
    let colon = rest.find(':')?;
    let after = rest[colon + 1..].trim_start();
    let after = after.strip_prefix('"')?;
    let end = after.find('"')?;
    Some(after[..end].to_owned())
}

fn json_num(json: &str, key: &str) -> Option<f64> {
    let needle = format!("\"{key}\"");
    let idx = json.find(&needle)?;
    let rest = &json[idx + needle.len()..];
    let colon = rest.find(':')?;
    let after = rest[colon + 1..].trim_start();
    let end = after
        .find(|c: char| !c.is_ascii_digit() && c != '.' && c != '-')
        .unwrap_or(after.len());
    after[..end].parse::<f64>().ok()
}

pub fn load_dir(dir: &Path) -> Vec<MwwManifest> {
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir(dir) else {
        return out;
    };
    let mut paths: Vec<_> = entries
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().is_some_and(|e| e == "json"))
        .collect();
    paths.sort();

    for path in paths {
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        let Some(model_file) = json_str(&text, "model") else {
            continue;
        };
        let Some(phrase) = json_str(&text, "wake_word") else {
            continue;
        };
        let model_path = dir.join(&model_file);
        let Ok(model_bytes) = fs::read(&model_path) else {
            warn!("mww: missing {}", model_path.display());
            continue;
        };
        let id = path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("mww")
            .to_owned();
        let cutoff = json_num(&text, "probability_cutoff").unwrap_or(0.95) as f32;
        let step_ms = json_num(&text, "feature_step_size").unwrap_or(10.0) as u8;
        let sliding_window = json_num(&text, "sliding_window_size").unwrap_or(5.0) as u8;
        let arena_size = json_num(&text, "tensor_arena_size").unwrap_or(32768.0) as usize;
        info!(
            "mww: loaded '{}' ({id}, cutoff={cutoff:.2}, step={step_ms}ms, win={sliding_window}, arena={arena_size})",
            phrase
        );
        out.push(MwwManifest {
            id,
            phrase,
            model_bytes,
            arena_size,
            step_ms,
            sliding_window,
            cutoff,
        });
    }
    out
}
