//! Lightweight native Windows Discord IPC client (`\\?\pipe\discord-ipc-0..9`).
//! Zero external crates: frames opcode+length LE headers directly over the local named pipe.

use crate::collector::NowPlayingInfo;
use crate::config::{MonitorSettings, RETIRED_PLACEHOLDER_CLIENT_ID};
use serde_json::{json, Value};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const OP_HANDSHAKE: u32 = 0;
const OP_FRAME: u32 = 1;
const OP_CLOSE: u32 = 2;
const RECONNECT_BACKOFF: Duration = Duration::from_secs(30);

#[derive(Debug, PartialEq, Eq)]
enum IpcFailure {
    InvalidClientId,
    Transient(String),
}

pub struct DiscordRpc {
    pipe: Option<File>,
    connected_client_id: String,
    rejected_client_id: String,
    retry_after: Option<Instant>,
    retry_client_id: String,
    last_signature: String,
    nonce: u64,
}

impl Default for DiscordRpc {
    fn default() -> Self {
        Self {
            pipe: None,
            connected_client_id: String::new(),
            rejected_client_id: String::new(),
            retry_after: None,
            retry_client_id: String::new(),
            last_signature: String::new(),
            nonce: 0,
        }
    }
}

pub fn sanitize_client_id(raw: &str) -> &str {
    let trimmed = raw.trim();
    if trimmed.is_empty()
        || trimmed == RETIRED_PLACEHOLDER_CLIENT_ID
        || !trimmed.bytes().all(|b| b.is_ascii_digit())
    {
        ""
    } else {
        trimmed
    }
}

pub fn encode_ipc_frame(opcode: u32, payload: &Value) -> Vec<u8> {
    let body = payload.to_string();
    let bytes = body.as_bytes();
    let mut buf = Vec::with_capacity(8 + bytes.len());
    buf.extend_from_slice(&opcode.to_le_bytes());
    buf.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
    buf.extend_from_slice(bytes);
    buf
}

pub fn build_activity_payload(np: Option<&NowPlayingInfo>, pid: u32, nonce: &str) -> Value {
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
                    t.album.as_deref().filter(|a| !a.trim().is_empty()).unwrap_or("HomeMusic"),
                    128
                )
            }
        });
        if let Some(start_ms) = t.started_at_ms {
            let start_s = start_ms / 1000;
            if let Some(end_ms) = t.ends_at_ms {
                act["timestamps"] = json!({ "start": start_s, "end": end_ms / 1000 });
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

fn classify_ipc_response(resp_opcode: u32, body: &[u8]) -> Result<(), IpcFailure> {
    let parsed: Option<Value> = if body.is_empty() {
        None
    } else {
        serde_json::from_slice(body).ok()
    };
    if resp_opcode == OP_CLOSE {
        let code = parsed.as_ref().and_then(|v| v.get("code")).and_then(Value::as_i64);
        let msg = parsed
            .as_ref()
            .and_then(|v| v.get("message"))
            .and_then(Value::as_str)
            .unwrap_or("");
        if code == Some(4000) || msg.to_ascii_lowercase().contains("invalid client id") {
            return Err(IpcFailure::InvalidClientId);
        }
        return Err(IpcFailure::Transient(format!("discord ipc closed ({msg})")));
    }
    if resp_opcode != OP_FRAME {
        return Err(IpcFailure::Transient(format!("unexpected discord opcode {resp_opcode}")));
    }
    if let Some(ref val) = parsed {
        if val.get("evt").and_then(Value::as_str) == Some("ERROR") {
            let msg = val
                .pointer("/data/message")
                .and_then(Value::as_str)
                .unwrap_or("discord rpc error");
            return Err(IpcFailure::Transient(msg.to_string()));
        }
    }
    Ok(())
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

fn write_and_drain(pipe: &mut File, opcode: u32, payload: &Value) -> Result<(), IpcFailure> {
    let frame = encode_ipc_frame(opcode, payload);
    pipe.write_all(&frame).map_err(|e| IpcFailure::Transient(e.to_string()))?;
    pipe.flush().map_err(|e| IpcFailure::Transient(e.to_string()))?;
    let mut header = [0u8; 8];
    pipe.read_exact(&mut header).map_err(|e| IpcFailure::Transient(e.to_string()))?;
    let resp_op = u32::from_le_bytes([header[0], header[1], header[2], header[3]]);
    let len = u32::from_le_bytes([header[4], header[5], header[6], header[7]]) as usize;
    if len > 65_536 {
        return Err(IpcFailure::Transient(format!("oversized discord frame ({len} bytes)")));
    }
    let mut body = vec![0u8; len];
    if len > 0 {
        pipe.read_exact(&mut body).map_err(|e| IpcFailure::Transient(e.to_string()))?;
    }
    classify_ipc_response(resp_op, &body)
}

impl DiscordRpc {
    fn disconnect(&mut self) {
        self.pipe = None;
        self.connected_client_id.clear();
        self.last_signature.clear();
    }

    fn note_failure(&mut self, client_id: &str, err: IpcFailure) {
        self.disconnect();
        match err {
            IpcFailure::InvalidClientId => {
                self.rejected_client_id = client_id.to_string();
                self.retry_after = None;
            }
            IpcFailure::Transient(_) => {
                self.retry_client_id = client_id.to_string();
                self.retry_after = Some(Instant::now() + RECONNECT_BACKOFF);
            }
        }
    }

    fn ensure_connected(&mut self, client_id: &str) -> bool {
        if self.rejected_client_id == client_id {
            return false;
        }
        if self.pipe.is_some() && self.connected_client_id == client_id {
            return true;
        }
        if let Some(until) = self.retry_after {
            if self.retry_client_id == client_id && Instant::now() < until {
                return false;
            }
        }
        self.disconnect();
        let Some(mut pipe) = open_discord_pipe() else {
            self.retry_client_id = client_id.to_string();
            self.retry_after = Some(Instant::now() + RECONNECT_BACKOFF);
            return false;
        };
        let handshake = json!({
            "v": 1,
            "client_id": client_id,
        });
        if let Err(err) = write_and_drain(&mut pipe, OP_HANDSHAKE, &handshake) {
            self.note_failure(client_id, err);
            return false;
        }
        self.retry_after = None;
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

    pub fn sync(&mut self, settings: &MonitorSettings, np: Option<&NowPlayingInfo>) {
        let client_id = sanitize_client_id(&settings.discord_client_id);
        if !settings.discord_rpc_enabled || client_id.is_empty() {
            if self.pipe.is_some() {
                self.clear();
            }
            return;
        }
        if self.rejected_client_id == client_id {
            return;
        }

        let active = np.filter(|t| t.playing && !t.title.trim().is_empty());
        let sig = match active {
            Some(t) => format!(
                "{}|{}|{}|{}",
                t.title,
                t.artist,
                t.album.as_deref().unwrap_or(""),
                t.started_at_ms.unwrap_or(0) / 5000
            ),
            None => "idle".to_string(),
        };

        if sig == self.last_signature && self.pipe.is_some() {
            return;
        }

        if active.is_none() && self.pipe.is_none() {
            self.last_signature = sig;
            return;
        }

        if !self.ensure_connected(client_id) {
            return;
        }

        self.nonce = self.nonce.wrapping_add(1);
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        let nonce = format!("hm-{}-{}", ts, self.nonce);
        let payload = build_activity_payload(active, std::process::id(), &nonce);
        if let Some(mut pipe) = self.pipe.take() {
            match write_and_drain(&mut pipe, OP_FRAME, &payload) {
                Ok(()) => {
                    self.pipe = Some(pipe);
                    self.last_signature = sig;
                }
                Err(err) => {
                    self.note_failure(client_id, err);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_ipc_frame_with_little_endian_header() {
        let val = json!({"v": 1});
        let frame = encode_ipc_frame(OP_HANDSHAKE, &val);
        let op = u32::from_le_bytes([frame[0], frame[1], frame[2], frame[3]]);
        let len = u32::from_le_bytes([frame[4], frame[5], frame[6], frame[7]]) as usize;
        assert_eq!(op, 0);
        assert_eq!(len, frame.len() - 8);
        assert_eq!(&frame[8..], br#"{"v":1}"#);
    }

    #[test]
    fn builds_listening_activity_with_timestamps() {
        let np = NowPlayingInfo {
            playing: true,
            title: "КОД ГИАС".to_string(),
            artist: "GONE.Fludd".to_string(),
            album: Some("VOODOO CHILD".to_string()),
            position_s: 30.0,
            duration_s: Some(180.0),
            started_at_ms: Some(1_700_000_000_000),
            ends_at_ms: Some(1_700_000_180_000),
        };
        let payload = build_activity_payload(Some(&np), 1234, "n1");
        assert_eq!(payload["cmd"], "SET_ACTIVITY");
        assert_eq!(payload["args"]["activity"]["type"], 2);
        assert_eq!(payload["args"]["activity"]["details"], "КОД ГИАС");
        assert_eq!(payload["args"]["activity"]["state"], "GONE.Fludd");
        assert_eq!(payload["args"]["activity"]["timestamps"]["start"], 1_700_000_000);
        assert_eq!(payload["args"]["activity"]["timestamps"]["end"], 1_700_000_180);
    }

    #[test]
    fn builds_null_activity_when_idle() {
        let payload = build_activity_payload(None, 1234, "n2");
        assert!(payload["args"]["activity"].is_null());
    }

    #[test]
    fn classifies_invalid_client_id_close_frame() {
        let invalid = br#"{"code":4000,"message":"Invalid Client ID"}"#;
        assert_eq!(
            classify_ipc_response(OP_CLOSE, invalid),
            Err(IpcFailure::InvalidClientId)
        );
        assert_eq!(sanitize_client_id(RETIRED_PLACEHOLDER_CLIENT_ID), "");
    }
}
