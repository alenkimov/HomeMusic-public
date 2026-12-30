use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

pub const DEFAULT_DISCORD_CLIENT_ID: &str = "";
pub const RETIRED_PLACEHOLDER_CLIENT_ID: &str = "1346936221862133801";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonitorSettings {
    pub wsl_distro: String,
    pub disk_warn_gb: u64,
    pub hub_url: String,
    pub navidrome_url: String,
    pub project_dir: String,
    pub music_root: String,
    #[serde(default)]
    pub discord_rpc_enabled: bool,
    #[serde(default = "default_discord_client_id")]
    pub discord_client_id: String,
}

fn default_discord_client_id() -> String {
    DEFAULT_DISCORD_CLIENT_ID.to_string()
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct PersistedSettings {
    wsl_distro: Option<String>,
    disk_warn_gb: Option<u64>,
    hub_url: Option<String>,
    navidrome_url: Option<String>,
    project_dir: Option<String>,
    discord_rpc_enabled: Option<bool>,
    discord_client_id: Option<String>,
}

fn settings_file() -> Option<PathBuf> {
    let base = std::env::var_os("APPDATA").map(PathBuf::from)?;
    Some(base.join("HomeMusicMonitor").join("settings.json"))
}

fn find_project_dir(hint: Option<&str>) -> PathBuf {
    if let Some(h) = hint {
        let p = PathBuf::from(h);
        if p.join("docker-compose.yml").is_file() {
            return p;
        }
    }
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(Path::to_path_buf);
        while let Some(dir) = cur {
            candidates.push(dir.clone());
            cur = dir.parent().map(Path::to_path_buf);
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        let mut cur = Some(cwd);
        while let Some(dir) = cur {
            candidates.push(dir.clone());
            cur = dir.parent().map(Path::to_path_buf);
        }
    }
    for dir in candidates {
        if dir.join("docker-compose.yml").is_file() && dir.join("HomeMusic.bat").is_file() {
            return dir;
        }
    }
    PathBuf::from(".")
}

fn read_env_value(project_dir: &Path, key: &str) -> Option<String> {
    let content = fs::read_to_string(project_dir.join(".env")).ok()?;
    for line in content.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }
        if let Some((k, v)) = trimmed.split_once('=') {
            if k.trim() == key {
                let val = v.trim().trim_matches('"').trim_matches('\'');
                if !val.is_empty() {
                    return Some(val.to_string());
                }
            }
        }
    }
    None
}

pub fn load_settings() -> MonitorSettings {
    let persisted: PersistedSettings = settings_file()
        .and_then(|p| fs::read_to_string(p).ok())
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default();

    let project_dir = find_project_dir(persisted.project_dir.as_deref());
    let music_root = read_env_value(&project_dir, "MUSIC_ROOT")
        .unwrap_or_else(|| "/srv/homemusic".to_string());
    let public_hub = read_env_value(&project_dir, "PUBLIC_HUB_URL");

    MonitorSettings {
        wsl_distro: persisted.wsl_distro.unwrap_or_else(|| "Ubuntu".to_string()),
        disk_warn_gb: persisted.disk_warn_gb.unwrap_or(20),
        hub_url: persisted
            .hub_url
            .or(public_hub)
            .unwrap_or_else(|| "http://localhost:8080".to_string()),
        navidrome_url: persisted
            .navidrome_url
            .unwrap_or_else(|| "http://localhost:4533".to_string()),
        project_dir: project_dir.to_string_lossy().to_string(),
        music_root,
        discord_rpc_enabled: persisted.discord_rpc_enabled.unwrap_or(false),
        discord_client_id: persisted
            .discord_client_id
            .filter(|s| {
                let t = s.trim();
                !t.is_empty() && t != RETIRED_PLACEHOLDER_CLIENT_ID
            })
            .unwrap_or_else(default_discord_client_id),
    }
}

pub fn save_settings(next: &MonitorSettings) -> Result<(), String> {
    let path = settings_file().ok_or_else(|| "APPDATA is not set".to_string())?;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let persisted = PersistedSettings {
        wsl_distro: Some(next.wsl_distro.clone()),
        disk_warn_gb: Some(next.disk_warn_gb),
        hub_url: Some(next.hub_url.clone()),
        navidrome_url: Some(next.navidrome_url.clone()),
        project_dir: Some(next.project_dir.clone()),
        discord_rpc_enabled: Some(next.discord_rpc_enabled),
        discord_client_id: Some(next.discord_client_id.clone()),
    };
    let raw = serde_json::to_string_pretty(&persisted).map_err(|e| e.to_string())?;
    fs::write(path, raw).map_err(|e| e.to_string())
}
