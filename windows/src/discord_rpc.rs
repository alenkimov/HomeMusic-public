//! Lightweight zero-dependency Windows Discord IPC client (`\\?\pipe\discord-ipc-0..9`).
//! All named-pipe I/O runs strictly on a dedicated background worker thread so Discord RPC
//! stalls or rate limits can never block the Win32 window message loop or WebView2 IPC.

use serde_json::{json, Value};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const DEFAULT_DISCORD_CLIENT_ID: &str = "";
pub const RETIRED_PLACEHOLDER_CLIENT_ID: &str = "1346936221862133801";

const OP_HANDSHAKE: u32 = 0;
const OP_FRAME: u32 = 1;
const OP_CLOSE: u32 = 2;
const RECONNECT_BACKOFF: Duration = Duration::from_secs(30);

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct NowPlayingTrack {
    pub playing: bool,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub position_ms: u64,
    pub duration_ms: u64,
}

#[derive(Debug, PartialEq, Eq)]
enum IpcFailure {
    InvalidClientId,
    Transient(String),
}

#[derive(Default)]
struct DiscordRpc {
    pipe: Option<File>,
    connected_client_id: String,
    rejected_client_id: String,
    retry_after: Option<Instant>,
    retry_client_id: String,
    last_signature: String,
    nonce: u64,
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
        let handshake = json!({ "v": 1, "client_id": client_id });
        if let Err(err) = write_and_drain(&mut pipe, OP_HANDSHAKE, &handshake) {
            self.note_failure(client_id, err);
            return false;
        }
        self.retry_after = None;
        self.pipe = Some(pipe);
        self.connected_client_id = client_id.to_string();
        true
    }

    fn clear(&mut self) {
        if let Some(pipe) = self.pipe.as_mut() {
            self.nonce = self.nonce.wrapping_add(1);
            let nonce = format!("hm-clear-{}", self.nonce);
            let payload = build_activity_payload(None, std::process::id(), &nonce);
            let _ = write_and_drain(pipe, OP_FRAME, &payload);
        }
        self.disconnect();
    }

    fn sync(&mut self, enabled: bool, client_id: &str, np: Option<&NowPlayingTrack>) {
        let cid = sanitize_client_id(client_id);
        if !enabled || cid.is_empty() {
            if self.pipe.is_some() {
                self.clear();
            }
            return;
        }
        if self.rejected_client_id == cid {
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
        if let Some(mut pipe) = self.pipe.take() {
            match write_and_drain(&mut pipe, OP_FRAME, &payload) {
                Ok(()) => {
                    self.pipe = Some(pipe);
                    self.last_signature = sig;
                }
                Err(err) => {
                    self.note_failure(cid, err);
                }
            }
        }
    }
}

#[derive(Clone, Default, PartialEq, Eq)]
struct DesiredDiscordState {
    enabled: bool,
    client_id: String,
    track: Option<NowPlayingTrack>,
}

#[derive(Default)]
struct WorkerMailbox {
    generation: u64,
    desired: DesiredDiscordState,
    shutdown: bool,
}

pub struct DiscordWorker {
    shared: Arc<(Mutex<WorkerMailbox>, Condvar)>,
}

impl Default for DiscordWorker {
    fn default() -> Self {
        Self::new()
    }
}

impl DiscordWorker {
    pub fn new() -> Self {
        let shared = Arc::new((Mutex::new(WorkerMailbox::default()), Condvar::new()));
        let worker_shared = Arc::clone(&shared);
        let _ = std::thread::Builder::new()
            .name("hm-discord-rpc".to_string())
            .spawn(move || run_worker_loop(worker_shared));
        Self { shared }
    }

    pub fn sync(&self, enabled: bool, client_id: &str, track: Option<NowPlayingTrack>) {
        let next = DesiredDiscordState {
            enabled: enabled && !sanitize_client_id(client_id).is_empty(),
            client_id: sanitize_client_id(client_id).to_string(),
            track,
        };
        let (lock, cvar) = &*self.shared;
        if let Ok(mut mb) = lock.lock() {
            if mb.desired == next {
                return;
            }
            mb.desired = next;
            mb.generation = mb.generation.wrapping_add(1);
            cvar.notify_one();
        }
    }

    pub fn clear_async(&self) {
        let (lock, cvar) = &*self.shared;
        if let Ok(mut mb) = lock.lock() {
            mb.desired = DesiredDiscordState::default();
            mb.generation = mb.generation.wrapping_add(1);
            mb.shutdown = true;
            cvar.notify_one();
        }
    }
}

fn run_worker_loop(shared: Arc<(Mutex<WorkerMailbox>, Condvar)>) {
    let mut rpc = DiscordRpc::default();
    let mut seen_gen = 0u64;
    let (lock, cvar) = &*shared;

    loop {
        let (desired, shutdown) = {
            let Ok(mut guard) = lock.lock() else {
                return;
            };
            while guard.generation == seen_gen && !guard.shutdown {
                guard = match cvar.wait(guard) {
                    Ok(g) => g,
                    Err(_) => return,
                };
            }
            seen_gen = guard.generation;
            (guard.desired.clone(), guard.shutdown)
        };

        if shutdown {
            rpc.clear();
            return;
        }
        rpc.sync(desired.enabled, &desired.client_id, desired.track.as_ref());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_client_id_rejects_retired_placeholder_and_non_digits() {
        assert_eq!(sanitize_client_id(""), "");
        assert_eq!(sanitize_client_id("   "), "");
        assert_eq!(sanitize_client_id(RETIRED_PLACEHOLDER_CLIENT_ID), "");
        assert_eq!(sanitize_client_id(" 1346936221862133801 "), "");
        assert_eq!(sanitize_client_id("abc123"), "");
        assert_eq!(sanitize_client_id("123456789012345678"), "123456789012345678");
    }

    #[test]
    fn classify_ipc_response_identifies_invalid_client_id_and_errors() {
        let invalid = br#"{"code":4000,"message":"Invalid Client ID"}"#;
        assert_eq!(
            classify_ipc_response(OP_CLOSE, invalid),
            Err(IpcFailure::InvalidClientId)
        );

        let closed = br#"{"code":1000,"message":"Closed"}"#;
        assert!(matches!(
            classify_ipc_response(OP_CLOSE, closed),
            Err(IpcFailure::Transient(_))
        ));

        let evt_err = br#"{"cmd":"SET_ACTIVITY","evt":"ERROR","data":{"code":4002,"message":"Bad payload"}}"#;
        assert!(matches!(
            classify_ipc_response(OP_FRAME, evt_err),
            Err(IpcFailure::Transient(_))
        ));

        let ok_ready = br#"{"cmd":"DISPATCH","evt":"READY","data":{"v":1}}"#;
        assert_eq!(classify_ipc_response(OP_FRAME, ok_ready), Ok(()));
    }

    #[test]
    fn discord_worker_sync_and_clear_are_non_blocking() {
        let worker = DiscordWorker::new();
        let started = Instant::now();
        worker.sync(
            true,
            RETIRED_PLACEHOLDER_CLIENT_ID,
            Some(NowPlayingTrack {
                playing: true,
                title: "Track".to_string(),
                artist: "Artist".to_string(),
                album: "Album".to_string(),
                position_ms: 1000,
                duration_ms: 180_000,
            }),
        );
        worker.clear_async();
        assert!(started.elapsed() < Duration::from_millis(50));
    }
}
