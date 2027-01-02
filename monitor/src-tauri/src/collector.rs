use crate::config::MonitorSettings;
use crate::tray_icon::TrayStatus;
use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
use std::os::windows::process::CommandExt;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use sysinfo::{ProcessesToUpdate, System};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const WSL_HELPER_SCRIPT: &str = include_str!("wsl_helper.py");
const OPTIONAL_PROFILE_SERVICES: &[&str] = &["ollama", "tunnel", "caddy", "proxy-bridge"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ContainerInfo {
    pub id: String,
    pub name: String,
    pub service: String,
    pub state: String,
    pub health: Option<String>,
    pub status_text: String,
    #[serde(default)]
    pub exit_code: Option<i32>,
    pub cpu_pct: Option<f64>,
    pub mem_used_bytes: Option<u64>,
    pub mem_limit_bytes: Option<u64>,
    pub net_rx_bps: Option<f64>,
    pub net_tx_bps: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DiskInfo {
    pub path: String,
    pub total_bytes: u64,
    pub free_bytes: u64,
    pub used_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LinuxMemInfo {
    pub total_bytes: u64,
    pub used_bytes: u64,
    pub cached_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GpuInfo {
    pub name: String,
    pub util_pct: f64,
    pub vram_used_mb: u64,
    pub vram_total_mb: u64,
    pub temp_c: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackgroundPolicyInfo {
    pub mode: String,
    pub start_hour: u8,
    pub end_hour: u8,
    pub active_now: bool,
    pub timezone: String,
    pub note: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NowPlayingInfo {
    pub playing: bool,
    pub title: String,
    pub artist: String,
    pub album: Option<String>,
    pub position_s: f64,
    pub duration_s: Option<f64>,
    pub started_at_ms: Option<u64>,
    pub ends_at_ms: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HubSummary {
    pub ok: bool,
    pub navidrome: bool,
    pub active_downloads: Option<u64>,
    pub review_downloads: Option<u64>,
    pub background_policy: Option<BackgroundPolicyInfo>,
    pub web_build: Option<String>,
    pub now_playing: Option<NowPlayingInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonitorSnapshot {
    pub timestamp_ms: u64,
    pub wsl_running: bool,
    pub docker_ok: bool,
    pub error: Option<String>,
    pub status: String, // "ok" | "warn" | "error" | "off"
    pub containers: Vec<ContainerInfo>,
    pub running_count: usize,
    pub total_count: usize,
    pub total_cpu_pct: Option<f64>,
    pub total_mem_bytes: Option<u64>,
    pub total_net_rx_bps: Option<f64>,
    pub total_net_tx_bps: Option<f64>,
    pub vmmem_bytes: u64,
    pub host_ram_total_bytes: u64,
    pub linux_mem: Option<LinuxMemInfo>,
    pub disk: Option<DiskInfo>,
    pub gpu: Option<GpuInfo>,
    pub hub: Option<HubSummary>,
    pub disk_low: bool,
}

impl Default for MonitorSnapshot {
    fn default() -> Self {
        Self {
            timestamp_ms: now_ms(),
            wsl_running: false,
            docker_ok: false,
            error: None,
            status: "off".to_string(),
            containers: Vec::new(),
            running_count: 0,
            total_count: 0,
            total_cpu_pct: None,
            total_mem_bytes: None,
            total_net_rx_bps: None,
            total_net_tx_bps: None,
            vmmem_bytes: 0,
            host_ram_total_bytes: 0,
            linux_mem: None,
            disk: None,
            gpu: None,
            hub: None,
            disk_low: false,
        }
    }
}

#[derive(Debug, Deserialize)]
struct HelperResponse {
    docker_ok: bool,
    error: Option<String>,
    containers: Vec<ContainerInfo>,
    total_cpu_pct: Option<f64>,
    total_mem_bytes: Option<u64>,
    total_net_rx_bps: Option<f64>,
    total_net_tx_bps: Option<f64>,
    disk: Option<DiskInfo>,
    linux_mem: Option<LinuxMemInfo>,
}

#[derive(Debug, Deserialize)]
struct RawTraySummary {
    ok: bool,
    navidrome: bool,
    active_downloads: u64,
    review_downloads: u64,
    background_policy: BackgroundPolicyInfo,
    web_build: Option<String>,
    #[serde(default)]
    now_playing: Option<NowPlayingInfo>,
}

#[derive(Debug, Deserialize)]
struct RawHealthz {
    ok: bool,
    navidrome: bool,
    web_build: Option<String>,
}

struct PersistentHelper {
    distro: String,
    music_root: String,
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

impl PersistentHelper {
    fn spawn(distro: &str, music_root: &str) -> Result<Self, String> {
        let mut child = Command::new("wsl.exe")
            .args([
                "-d",
                distro,
                "--",
                "env",
                &format!("HM_MUSIC_ROOT={music_root}"),
                "python3",
                "-u",
                "-c",
                WSL_HELPER_SCRIPT,
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("Failed to start WSL helper: {e}"))?;

        let stdin = child.stdin.take().ok_or("Missing helper stdin")?;
        let stdout = BufReader::new(child.stdout.take().ok_or("Missing helper stdout")?);
        Ok(Self {
            distro: distro.to_string(),
            music_root: music_root.to_string(),
            child,
            stdin,
            stdout,
        })
    }

    fn query(&mut self, with_stats: bool) -> Result<HelperResponse, String> {
        let cmd = if with_stats { "stats\n" } else { "status\n" };
        self.stdin
            .write_all(cmd.as_bytes())
            .and_then(|_| self.stdin.flush())
            .map_err(|e| format!("WSL helper write failed: {e}"))?;

        let mut line = String::new();
        let n = self
            .stdout
            .read_line(&mut line)
            .map_err(|e| format!("WSL helper read failed: {e}"))?;
        if n == 0 {
            return Err("WSL helper closed stdout".to_string());
        }
        serde_json::from_str::<HelperResponse>(line.trim())
            .map_err(|e| format!("WSL helper JSON parse failed: {e}"))
    }
}

impl Drop for PersistentHelper {
    fn drop(&mut self) {
        let _ = self.stdin.write_all(b"quit\n");
        let _ = self.stdin.flush();
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub struct Collector {
    sys: System,
    helper: Option<PersistentHelper>,
    http: reqwest::Client,
    last_gpu: Option<GpuInfo>,
}

impl Collector {
    pub fn new() -> Self {
        let mut sys = System::new();
        sys.refresh_memory();
        let http = reqwest::Client::builder()
            .timeout(Duration::from_millis(1200))
            .no_proxy()
            .build()
            .expect("reqwest client");
        Self {
            sys,
            helper: None,
            http,
            last_gpu: None,
        }
    }

    pub fn drop_helper(&mut self) {
        self.helper = None;
    }

    pub async fn collect(&mut self, settings: &MonitorSettings, live: bool) -> MonitorSnapshot {
        let ts = now_ms();
        let (vmmem_bytes, host_ram_total_bytes) = self.read_vmmem();

        // Zero-wake guard: never invoke `wsl -d <distro>` unless that distro is already running.
        if !is_wsl_distro_running(&settings.wsl_distro) {
            self.helper = None;
            return MonitorSnapshot {
                timestamp_ms: ts,
                wsl_running: false,
                docker_ok: false,
                status: "off".to_string(),
                vmmem_bytes,
                host_ram_total_bytes,
                gpu: if live { self.read_gpu() } else { None },
                ..MonitorSnapshot::default()
            };
        }

        // Ensure persistent helper matches current settings
        let need_spawn = match &self.helper {
            None => true,
            Some(h) => h.distro != settings.wsl_distro || h.music_root != settings.music_root,
        };
        if need_spawn {
            self.helper = PersistentHelper::spawn(&settings.wsl_distro, &settings.music_root).ok();
        }

        let helper_res = match self.helper.as_mut() {
            Some(h) => match h.query(live) {
                Ok(r) => Ok(r),
                Err(_) => {
                    // Retry once after respawning helper
                    self.helper =
                        PersistentHelper::spawn(&settings.wsl_distro, &settings.music_root).ok();
                    match self.helper.as_mut() {
                        Some(h2) => h2.query(live),
                        None => Err("WSL helper unavailable".to_string()),
                    }
                }
            },
            None => Err("Не удалось запустить helper в WSL2".to_string()),
        };

        let gpu = if live {
            self.last_gpu = read_nvidia_gpu();
            self.last_gpu.clone()
        } else {
            self.last_gpu.clone()
        };

        let hub = self.fetch_hub_summary().await;

        match helper_res {
            Ok(data) => {
                let (running_count, total_count) = count_active_containers(&data.containers);

                let disk_low = data.disk.as_ref().is_some_and(|d| {
                    settings.disk_warn_gb > 0
                        && d.free_bytes < settings.disk_warn_gb * 1024 * 1024 * 1024
                });

                let tray_status =
                    compute_status(true, data.docker_ok, &data.containers, hub.as_ref(), disk_low);

                MonitorSnapshot {
                    timestamp_ms: ts,
                    wsl_running: true,
                    docker_ok: data.docker_ok,
                    error: data.error,
                    status: status_str(tray_status).to_string(),
                    containers: data.containers,
                    running_count,
                    total_count,
                    total_cpu_pct: data.total_cpu_pct,
                    total_mem_bytes: data.total_mem_bytes,
                    total_net_rx_bps: data.total_net_rx_bps,
                    total_net_tx_bps: data.total_net_tx_bps,
                    vmmem_bytes,
                    host_ram_total_bytes,
                    linux_mem: data.linux_mem,
                    disk: data.disk,
                    gpu,
                    hub,
                    disk_low,
                }
            }
            Err(err) => MonitorSnapshot {
                timestamp_ms: ts,
                wsl_running: true,
                docker_ok: false,
                error: Some(err),
                status: "error".to_string(),
                vmmem_bytes,
                host_ram_total_bytes,
                gpu,
                hub,
                ..MonitorSnapshot::default()
            },
        }
    }

    fn read_vmmem(&mut self) -> (u64, u64) {
        self.sys.refresh_memory();
        self.sys.refresh_processes(ProcessesToUpdate::All, true);
        let total = self.sys.total_memory();
        let mut vmmem = 0u64;
        for proc_ in self.sys.processes().values() {
            let name = proc_.name().to_string_lossy().to_ascii_lowercase();
            if name == "vmmem" || name == "vmmem.exe" || name == "vmmemwsl" || name == "vmmemwsl.exe"
            {
                vmmem = vmmem.saturating_add(proc_.memory());
            }
        }
        (vmmem, total)
    }

    fn read_gpu(&mut self) -> Option<GpuInfo> {
        self.last_gpu = read_nvidia_gpu();
        self.last_gpu.clone()
    }

    async fn fetch_hub_summary(&self) -> Option<HubSummary> {
        // Fast path: new loopback-only endpoint on Hub's localhost-bound port 4381
        if let Ok(resp) = self
            .http
            .get("http://127.0.0.1:4381/api/system/tray-summary")
            .send()
            .await
        {
            if resp.status().is_success() {
                if let Ok(s) = resp.json::<RawTraySummary>().await {
                    return Some(HubSummary {
                        ok: s.ok,
                        navidrome: s.navidrome,
                        active_downloads: Some(s.active_downloads),
                        review_downloads: Some(s.review_downloads),
                        background_policy: Some(s.background_policy),
                        web_build: s.web_build,
                        now_playing: s.now_playing,
                    });
                }
            }
        }
        // Fallback for older Hub images before rebuild: /healthz
        if let Ok(resp) = self
            .http
            .get("http://127.0.0.1:4381/healthz")
            .send()
            .await
        {
            if resp.status().is_success() {
                if let Ok(h) = resp.json::<RawHealthz>().await {
                    return Some(HubSummary {
                        ok: h.ok,
                        navidrome: h.navidrome,
                        active_downloads: None,
                        review_downloads: None,
                        background_policy: None,
                        web_build: h.web_build,
                        now_playing: None,
                    });
                }
            }
        }
        None
    }
}

/// Optional compose-profile services that were intentionally stopped or never started
/// must not turn the tray status red or inflate the active service denominator.
pub fn is_cleanly_disabled_optional(c: &ContainerInfo) -> bool {
    if !OPTIONAL_PROFILE_SERVICES.contains(&c.service.as_str()) {
        return false;
    }
    if c.state == "created" {
        return true;
    }
    if c.state == "exited" {
        return match c.exit_code {
            Some(code) => code == 0 || code == 143,
            None => {
                let lower = c.status_text.to_ascii_lowercase();
                lower.starts_with("exited (0)") || lower.starts_with("exited (143)")
            }
        };
    }
    false
}

pub fn is_container_failed(c: &ContainerInfo, running_count: usize) -> bool {
    c.state == "restarting"
        || c.state == "dead"
        || c.health.as_deref() == Some("unhealthy")
        || (c.state != "running" && running_count > 0 && !is_cleanly_disabled_optional(c))
}

pub fn count_active_containers(containers: &[ContainerInfo]) -> (usize, usize) {
    let running_count = containers.iter().filter(|c| c.state == "running").count();
    let cleanly_disabled = containers
        .iter()
        .filter(|c| is_cleanly_disabled_optional(c))
        .count();
    let total_count = containers.len().saturating_sub(cleanly_disabled);
    (running_count, total_count)
}

pub fn compute_status(
    wsl_running: bool,
    docker_ok: bool,
    containers: &[ContainerInfo],
    hub: Option<&HubSummary>,
    disk_low: bool,
) -> TrayStatus {
    if !wsl_running {
        return TrayStatus::Off;
    }
    if !docker_ok {
        return TrayStatus::Error;
    }
    if containers.is_empty() {
        return TrayStatus::Off;
    }
    let running = containers.iter().filter(|c| c.state == "running").count();
    if running == 0 {
        return TrayStatus::Off;
    }
    let has_error = containers
        .iter()
        .any(|c| is_container_failed(c, running));
    if has_error {
        return TrayStatus::Error;
    }
    let starting = containers
        .iter()
        .any(|c| c.health.as_deref() == Some("starting"));
    let hub_degraded = hub.is_some_and(|h| !h.ok || !h.navidrome);
    if starting || hub_degraded || disk_low {
        return TrayStatus::Warn;
    }
    TrayStatus::Ok
}

pub fn status_str(status: TrayStatus) -> &'static str {
    match status {
        TrayStatus::Ok => "ok",
        TrayStatus::Warn => "warn",
        TrayStatus::Error => "error",
        TrayStatus::Off => "off",
    }
}

pub fn parse_status_str(s: &str) -> TrayStatus {
    match s {
        "ok" => TrayStatus::Ok,
        "warn" => TrayStatus::Warn,
        "error" => TrayStatus::Error,
        _ => TrayStatus::Off,
    }
}

/// Checks if a WSL2 distribution is currently running without waking it.
pub fn is_wsl_distro_running(distro: &str) -> bool {
    let output = Command::new("wsl.exe")
        .args(["--list", "--running", "--quiet"])
        .env("WSL_UTF8", "1")
        .creation_flags(CREATE_NO_WINDOW)
        .output();

    let Ok(out) = output else {
        return false;
    };
    if !out.status.success() {
        return false;
    }
    let text = decode_wsl_output(&out.stdout);
    let target = distro.trim();
    text.lines()
        .map(|l| l.trim().trim_start_matches('\u{feff}'))
        .any(|line| line.eq_ignore_ascii_case(target))
}

fn decode_wsl_output(bytes: &[u8]) -> String {
    if bytes.len() >= 2 && bytes.iter().skip(1).step_by(2).take(8).any(|&b| b == 0) {
        let u16s: Vec<u16> = bytes
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        String::from_utf16_lossy(&u16s)
    } else {
        String::from_utf8_lossy(bytes).into_owned()
    }
}

fn read_nvidia_gpu() -> Option<GpuInfo> {
    let out = Command::new("nvidia-smi")
        .args([
            "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let line = String::from_utf8_lossy(&out.stdout)
        .lines()
        .next()?
        .trim()
        .to_string();
    let parts: Vec<&str> = line.split(',').map(|s| s.trim()).collect();
    if parts.len() < 4 {
        return None;
    }
    let name = parts[0]
        .trim_start_matches("NVIDIA ")
        .trim_start_matches("GeForce ")
        .to_string();
    let util_pct = parts[1].parse::<f64>().ok()?;
    let vram_used_mb = parts[2].parse::<f64>().ok()? as u64;
    let vram_total_mb = parts[3].parse::<f64>().ok()? as u64;
    let temp_c = parts.get(4).and_then(|s| s.parse::<f64>().ok());
    Some(GpuInfo {
        name,
        util_pct,
        vram_used_mb,
        vram_total_mb,
        temp_c,
    })
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_container(
        service: &str,
        state: &str,
        status_text: &str,
        exit_code: Option<i32>,
        health: Option<&str>,
    ) -> ContainerInfo {
        ContainerInfo {
            id: format!("{service}_id"),
            name: format!("homemusic_{service}"),
            service: service.to_string(),
            state: state.to_string(),
            health: health.map(str::to_string),
            status_text: status_text.to_string(),
            exit_code,
            cpu_pct: None,
            mem_used_bytes: None,
            mem_limit_bytes: None,
            net_rx_bps: None,
            net_tx_bps: None,
        }
    }

    fn running_core_services() -> Vec<ContainerInfo> {
        vec![
            mk_container("hub", "running", "Up 2 hours (healthy)", None, Some("healthy")),
            mk_container("hub-worker", "running", "Up 2 hours (healthy)", None, Some("healthy")),
            mk_container("navidrome", "running", "Up 2 hours", None, None),
            mk_container("postgres", "running", "Up 2 hours (healthy)", None, Some("healthy")),
            mk_container("youtube-pot", "running", "Up 2 hours (healthy)", None, Some("healthy")),
            mk_container("embedder", "running", "Up 2 hours (healthy)", None, Some("healthy")),
            mk_container("caddy", "running", "Up 2 hours", None, None),
            mk_container("tunnel", "running", "Up 2 hours", None, None),
        ]
    }

    fn healthy_hub() -> HubSummary {
        HubSummary {
            ok: true,
            navidrome: true,
            active_downloads: Some(0),
            review_downloads: Some(0),
            background_policy: None,
            web_build: None,
            now_playing: None,
        }
    }

    #[test]
    fn cleanly_disabled_optional_service_exited_zero_is_ok() {
        let mut containers = running_core_services();
        containers.push(mk_container(
            "ollama",
            "exited",
            "Exited (0) 2 days ago",
            Some(0),
            None,
        ));
        let hub = healthy_hub();

        assert_eq!(count_active_containers(&containers), (8, 8));
        assert_eq!(
            compute_status(true, true, &containers, Some(&hub), false),
            TrayStatus::Ok
        );
    }

    #[test]
    fn cleanly_disabled_optional_services_via_status_text_and_created_are_ok() {
        let mut containers = running_core_services();
        containers.push(mk_container(
            "ollama",
            "exited",
            "Exited (0) 2 days ago",
            None,
            None,
        ));
        containers.push(mk_container(
            "proxy-bridge",
            "created",
            "Created",
            None,
            None,
        ));
        let hub = healthy_hub();

        assert_eq!(count_active_containers(&containers), (8, 8));
        assert_eq!(
            compute_status(true, true, &containers, Some(&hub), false),
            TrayStatus::Ok
        );
    }

    #[test]
    fn crashed_optional_service_is_error() {
        let mut containers = running_core_services();
        containers.push(mk_container(
            "ollama",
            "exited",
            "Exited (1) 5 minutes ago",
            Some(1),
            None,
        ));
        let hub = healthy_hub();

        assert_eq!(count_active_containers(&containers), (8, 9));
        assert_eq!(
            compute_status(true, true, &containers, Some(&hub), false),
            TrayStatus::Error
        );
    }

    #[test]
    fn restarting_or_unhealthy_optional_service_is_error() {
        let mut restarting = running_core_services();
        restarting.push(mk_container("tunnel", "restarting", "Restarting (1)", None, None));
        assert_eq!(
            compute_status(true, true, &restarting, None, false),
            TrayStatus::Error
        );

        let mut unhealthy = running_core_services();
        unhealthy.push(mk_container(
            "proxy-bridge",
            "running",
            "Up 1 minute (unhealthy)",
            None,
            Some("unhealthy"),
        ));
        assert_eq!(
            compute_status(true, true, &unhealthy, None, false),
            TrayStatus::Error
        );
    }

    #[test]
    fn stopped_core_service_even_exited_zero_is_error() {
        let mut containers = running_core_services();
        if let Some(worker) = containers.iter_mut().find(|c| c.service == "hub-worker") {
            worker.state = "exited".to_string();
            worker.status_text = "Exited (0) 1 minute ago".to_string();
            worker.exit_code = Some(0);
            worker.health = None;
        }
        let hub = healthy_hub();

        assert_eq!(count_active_containers(&containers), (7, 8));
        assert_eq!(
            compute_status(true, true, &containers, Some(&hub), false),
            TrayStatus::Error
        );
    }
}
