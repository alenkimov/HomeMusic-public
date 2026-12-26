use crate::discord_rpc::DEFAULT_DISCORD_CLIENT_ID;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;

pub fn baked_server_url() -> String {
    let raw = option_env!("HM_DEFAULT_SERVER_URL").unwrap_or("");
    normalize_server_url(raw).unwrap_or_default()
}

pub fn version_name() -> &'static str {
    match option_env!("HM_VERSION_NAME") {
        Some(v) if !v.is_empty() => v,
        _ => env!("CARGO_PKG_VERSION"),
    }
}

pub fn version_code() -> u64 {
    if let Some(raw) = option_env!("HM_VERSION_CODE") {
        if let Ok(n) = raw.trim().parse::<u64>() {
            if n > 0 {
                return n;
            }
        }
    }
    parse_calver_code(version_name())
}

pub fn parse_calver_code(ver: &str) -> u64 {
    let parts: Vec<u64> = ver
        .trim()
        .split('.')
        .filter_map(|p| p.parse::<u64>().ok())
        .collect();
    if parts.len() == 3 {
        parts[0] * 10_000 + parts[1] * 100 + parts[2]
    } else {
        1
    }
}

pub fn normalize_server_url(raw: &str) -> Option<String> {
    let trimmed = raw.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        return None;
    }
    let with_scheme = if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        trimmed.to_string()
    } else if trimmed.starts_with("localhost")
        || trimmed.starts_with("127.0.0.1")
        || trimmed.starts_with("192.168.")
        || trimmed.starts_with("10.")
    {
        format!("http://{trimmed}")
    } else {
        format!("https://{trimmed}")
    };
    let parsed = tauri::Url::parse(&with_scheme).ok()?;
    let scheme = parsed.scheme();
    if scheme != "http" && scheme != "https" {
        return None;
    }
    let host = parsed.host_str()?;
    if host.is_empty() {
        return None;
    }
    let mut base = format!("{scheme}://{host}");
    if let Some(port) = parsed.port() {
        base.push(':');
        base.push_str(&port.to_string());
    }
    let path = parsed.path().trim_end_matches('/');
    if !path.is_empty() {
        base.push_str(path);
    }
    Some(base)
}

pub fn extract_host(url_str: &str) -> Option<String> {
    let parsed = tauri::Url::parse(url_str).ok()?;
    parsed.host_str().map(|h| h.to_ascii_lowercase())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct DesktopConfig {
    pub custom_server_url: String,
    pub close_to_tray: bool,
    pub discord_rpc_enabled: bool,
    pub discord_client_id: String,
    pub window_width: f64,
    pub window_height: f64,
    pub window_x: Option<i32>,
    pub window_y: Option<i32>,
    pub maximized: bool,
}

impl Default for DesktopConfig {
    fn default() -> Self {
        Self {
            custom_server_url: String::new(),
            close_to_tray: true,
            discord_rpc_enabled: true,
            discord_client_id: DEFAULT_DISCORD_CLIENT_ID.to_string(),
            window_width: 1280.0,
            window_height: 820.0,
            window_x: None,
            window_y: None,
            maximized: false,
        }
    }
}

impl DesktopConfig {
    pub fn effective_server_url(&self) -> String {
        if let Some(custom) = normalize_server_url(&self.custom_server_url) {
            return custom;
        }
        baked_server_url()
    }

    pub fn load() -> Self {
        let Some(path) = config_file_path() else {
            return Self::default();
        };
        let Ok(raw) = fs::read_to_string(path) else {
            return Self::default();
        };
        serde_json::from_str(&raw).unwrap_or_default()
    }

    pub fn save(&self) {
        let Some(path) = config_file_path() else {
            return;
        };
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        if let Ok(json) = serde_json::to_string_pretty(self) {
            let _ = fs::write(path, json);
        }
    }
}

fn config_file_path() -> Option<PathBuf> {
    let base = std::env::var_os("APPDATA")
        .or_else(|| std::env::var_os("LOCALAPPDATA"))
        .map(PathBuf::from)?;
    Some(base.join("HomeMusic").join("desktop-player.json"))
}
