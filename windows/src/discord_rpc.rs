//! Lightweight zero-dependency Windows Discord IPC client (`\\?\pipe\discord-ipc-0..9`).

use serde_json::{json, Value};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::time::{SystemTime, UNIX_EPOCH};

pub const DEFAULT_DISCORD_CLIENT_ID: &str = "1346936221862133801";
const OP_HANDSHAKE: u32 = 0;
const OP_FRAME: u32 = 1;

#[derive(Debug, Clone, Default)]
pub struct NowPlayingTrack {
    pub playing: bool,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub position_ms: u64,
    pub duration_ms: u64,
}

#[derive(Default)]
pub struct DiscordRpc {
    pipe: Option<File>,
    connected_client_id: String,
    last_signature: String,
    nonce: u64,
}

fn encode_ipc_frame(opcode: u32, payload: &Value) -> Vec<u8> {
    let body = payload.to_string();
    let bytes = body.as_bytes();
    let mut buf = Vec::with_capacity(8 + bytes.len());
    buf.extend_from_slice(&opcode.to_le_bytes());
    buf.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
    buf.extend_from_slice(bytes);
    buf
}

fn truncate_discord(s: &str, max_chars: usize) -> String {
    let trimmed = s.trim();
    if trimmed.chars().count() <= max_chars {
        trimmed.to_string()
    } else {
        let mut out: String = trimmed.chars().take(max_chars.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

fn build_activity_payload(np: Option<&NowPlayingTrack>, pid: u32, nonce: &str) -> Value {
    let now_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);

    let activity = np.filter(|t| t.playing && !t.title.trim().is_empty()).map(|t| {
        let mut act = json!({
            "type": 2,
            "details": truncate_discord(&t.title, 128),
            "state": truncate_discord(
                if t.artist.trim().is_empty() { "HomeMusic" } else { &t.artist },
                128
            ),
            "assets": {
                "large_text": truncate_discord(
                    if t.album.trim().is_empty() { "HomeMusic" } else { &t.album },
                    128
                )
            }
        });
        if now_ms > t.position_ms {
            let start_s = (now_ms - t.position_ms) / 1000;
            if t.duration_ms > 0 {
                let end_s = (now_ms - t.position_ms + t.duration_ms) / 1000;
                act["timestamps"] = json!({ "start": start_s, "end": end_s });
            } else {
                act["timestamps"] = json!({ "start": start_s });
            }
        }
        act
    });

    json!({
        "cmd": "SET_ACTIVITY",
        "args": {
            "pid": pid,
            "activity": activity,
        },
        "nonce": nonce,
    })
}

fn open_discord_pipe() -> Option<File> {
    for i in 0..10 {
        let path = format!(r"\\?\pipe\discord-ipc-{i}");
        if let Ok(f) = OpenOptions::new().read(true).write(true).open(&path) {
            return Some(f);
        }
    }
    None
}

fn write_and_drain(pipe: &mut File, opcode: u32, payload: &Value) -> Result<(), String> {
    let frame = encode_ipc_frame(opcode, payload);
    pipe.write_all(&frame).map_err(|e| e.to_string())?;
    pipe.flush().map_err(|e| e.to_string())?;
    let mut header = [0u8; 8];
    pipe.read_exact(&mut header).map_err(|e| e.to_string())?;
    let len = u32::from_le_bytes([header[4], header[5], header[6], header[7]]) as usize;
    if len > 0 && len < 65_536 {
        let mut body = vec![0u8; len];
        pipe.read_exact(&mut body).map_err(|e| e.to_string())?;
    }
    Ok(())
}

impl DiscordRpc {
    fn disconnect(&mut self) {
        self.pipe = None;
        self.connected_client_id.clear();
        self.last_signature.clear();
    }

    fn ensure_connected(&mut self, client_id: &str) -> bool {
        if self.pipe.is_some() && self.connected_client_id == client_id {
            return true;
        }
        self.disconnect();
        let Some(mut pipe) = open_discord_pipe() else {
            return false;
        };
        let handshake = json!({ "v": 1, "client_id": client_id });
        if write_and_drain(&mut pipe, OP_HANDSHAKE, &handshake).is_err() {
            return false;
        }
        self.pipe = Some(pipe);
        self.connected_client_id = client_id.to_string();
        true
    }

    pub fn clear(&mut self) {
        if let Some(pipe) = self.pipe.as_mut() {
            self.nonce = self.nonce.wrapping_add(1);
            let nonce = format!("hm-clear-{}", self.nonce);
            let payload = build_activity_payload(None, std::process::id(), &nonce);
            let _ = write_and_drain(pipe, OP_FRAME, &payload);
        }
        self.disconnect();
    }

    pub fn sync(&mut self, enabled: bool, client_id: &str, np: Option<&NowPlayingTrack>) {
        if !enabled {
            if self.pipe.is_some() {
                self.clear();
            }
            return;
        }
        let cid = client_id.trim();
        if cid.is_empty() {
            return;
        }
        let active = np.filter(|t| t.playing && !t.title.trim().is_empty());
        let now_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let started_bucket = active
            .map(|t| now_ms.saturating_sub(t.position_ms) / 5000)
            .unwrap_or(0);
        let sig = match active {
            Some(t) => format!("{}|{}|{}|{}", t.title, t.artist, t.album, started_bucket),
            None => "idle".to_string(),
        };
        if sig == self.last_signature && self.pipe.is_some() {
            return;
        }
        if active.is_none() && self.pipe.is_none() {
            self.last_signature = sig;
            return;
        }
        if !self.ensure_connected(cid) {
            return;
        }
        self.nonce = self.nonce.wrapping_add(1);
        let nonce = format!("hm-{}-{}", now_ms, self.nonce);
        let payload = build_activity_payload(active, std::process::id(), &nonce);
        if let Some(pipe) = self.pipe.as_mut() {
            if write_and_drain(pipe, OP_FRAME, &payload).is_ok() {
                self.last_signature = sig;
            } else {
                self.disconnect();
            }
        }
    }
}
