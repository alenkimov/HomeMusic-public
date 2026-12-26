use crate::config::extract_host;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::ffi::c_void;
use std::fs::{self, File};
use std::io::Write;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use windows::core::{w, PCWSTR};
use windows::Win32::Networking::WinHttp::{
    WinHttpCloseHandle, WinHttpConnect, WinHttpOpen, WinHttpOpenRequest, WinHttpQueryHeaders,
    WinHttpReadData, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetTimeouts,
    WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, WINHTTP_FLAG_SECURE, WINHTTP_OPEN_REQUEST_FLAGS,
    WINHTTP_QUERY_CONTENT_LENGTH, WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_QUERY_STATUS_CODE,
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const MIN_BINARY_BYTES: u64 = 200_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum InstallMode {
    Setup,
    Portable,
}

impl InstallMode {
    pub fn as_str(self) -> &'static str {
        match self {
            InstallMode::Setup => "setup",
            InstallMode::Portable => "portable",
        }
    }
}

pub fn detect_install_mode() -> InstallMode {
    let Ok(exe) = std::env::current_exe() else {
        return InstallMode::Setup;
    };
    let Some(dir) = exe.parent() else {
        return InstallMode::Setup;
    };
    if dir.join("uninstall.exe").is_file() {
        InstallMode::Setup
    } else {
        InstallMode::Portable
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct UpdateDownloadStatus {
    pub state: &'static str,
    pub version: String,
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
    pub error: Option<String>,
    #[serde(skip)]
    pub staged_path: Option<PathBuf>,
}

impl Default for UpdateDownloadStatus {
    fn default() -> Self {
        Self {
            state: "idle",
            version: String::new(),
            downloaded_bytes: 0,
            total_bytes: 0,
            error: None,
            staged_path: None,
        }
    }
}

pub struct UpdaterState {
    inner: Mutex<UpdateDownloadStatus>,
}

impl Default for UpdaterState {
    fn default() -> Self {
        Self {
            inner: Mutex::new(UpdateDownloadStatus::default()),
        }
    }
}

impl UpdaterState {
    pub fn snapshot(&self) -> UpdateDownloadStatus {
        self.inner
            .lock()
            .map(|g| g.clone())
            .unwrap_or_default()
    }

    pub fn start_download(
        self: &Arc<Self>,
        server_url: &str,
        raw_url: &str,
        version: &str,
        expected_sha256: Option<String>,
    ) -> Result<UpdateDownloadStatus, String> {
        let clean_ver = sanitize_version(version);
        if clean_ver.is_empty() {
            return Err("Не указана версия обновления".to_string());
        }

        let resolved = resolve_allowed_update_url(server_url, raw_url)?;

        {
            let mut guard = self
                .inner
                .lock()
                .map_err(|_| "Не удалось заблокировать состояние обновления".to_string())?;
            if guard.state == "downloading" && guard.version == clean_ver {
                return Ok(guard.clone());
            }
            if guard.state == "ready" && guard.version == clean_ver {
                if let Some(ref p) = guard.staged_path {
                    if p.is_file() {
                        return Ok(guard.clone());
                    }
                }
            }
            *guard = UpdateDownloadStatus {
                state: "downloading",
                version: clean_ver.clone(),
                downloaded_bytes: 0,
                total_bytes: 0,
                error: None,
                staged_path: None,
            };
        }

        let this = Arc::clone(self);
        let expected = expected_sha256
            .map(|s| s.trim().to_ascii_lowercase())
            .filter(|s| !s.is_empty());
        std::thread::spawn(move || {
            let result = download_and_verify(&this, &resolved, &clean_ver, expected.as_deref());
            if let Ok(mut guard) = this.inner.lock() {
                if guard.version == clean_ver {
                    match result {
                        Ok((final_path, size)) => {
                            guard.state = "ready";
                            guard.downloaded_bytes = size;
                            guard.total_bytes = size;
                            guard.error = None;
                            guard.staged_path = Some(final_path);
                        }
                        Err(err_msg) => {
                            guard.state = "error";
                            guard.error = Some(err_msg);
                            guard.staged_path = None;
                        }
                    }
                }
            }
        });

        Ok(self.snapshot())
    }

    pub fn spawn_apply_and_relaunch(&self) -> Result<(), String> {
        let staged = {
            let guard = self
                .inner
                .lock()
                .map_err(|_| "Не удалось прочитать состояние обновления".to_string())?;
            if guard.state != "ready" {
                return Err("Файл обновления ещё не скачан".to_string());
            }
            guard
                .staged_path
                .clone()
                .filter(|p| p.is_file())
                .ok_or_else(|| "Скачанный файл обновления не найден на диске".to_string())?
        };

        let current_exe = std::env::current_exe()
            .map_err(|_| "Не удалось определить путь к текущему HomeMusic.exe".to_string())?;
        let mode = detect_install_mode();
        let pid = std::process::id();

        let ps_script = r#"
$ErrorActionPreference = 'SilentlyContinue'
$oldPid = [int]$env:HM_UPD_PID
$staged = $env:HM_UPD_STAGED
$target = $env:HM_UPD_TARGET
$mode = $env:HM_UPD_MODE

if ($oldPid -gt 0) {
    Wait-Process -Id $oldPid -Timeout 12 -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 250

if ($mode -eq 'portable') {
    $copied = $false
    for ($i = 0; $i -lt 20; $i++) {
        try {
            Copy-Item -LiteralPath $staged -Destination $target -Force -ErrorAction Stop
            $copied = $true
            break
        } catch {
            Start-Sleep -Milliseconds 300
        }
    }
    if ($copied) {
        Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $target) {
        Start-Process -FilePath $target
    }
} else {
    $proc = Start-Process -FilePath $staged -ArgumentList '/S','/UPDATE','/R' -PassThru -Wait
    Start-Sleep -Milliseconds 700
    Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    $running = Get-Process -Name 'HomeMusic' -ErrorAction SilentlyContinue
    if (-not $running -and (Test-Path -LiteralPath $target)) {
        Start-Process -FilePath $target
    }
}
"#;

        let mut cmd = Command::new("powershell.exe");
        cmd.args([
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-Command",
            ps_script,
        ])
        .env("HM_UPD_PID", pid.to_string())
        .env("HM_UPD_STAGED", &staged)
        .env("HM_UPD_TARGET", &current_exe)
        .env("HM_UPD_MODE", mode.as_str())
        .creation_flags(CREATE_NO_WINDOW);

        cmd.spawn()
            .map_err(|e| format!("Не удалось запустить установщик обновления: {e}"))?;
        Ok(())
    }
}

fn sanitize_version(raw: &str) -> String {
    raw.trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '.' || *c == '-')
        .take(32)
        .collect()
}

pub fn resolve_allowed_update_url(server_url: &str, raw_url: &str) -> Result<tauri::Url, String> {
    let trimmed = raw_url.trim();
    if trimmed.is_empty() {
        return Err("Не указана ссылка на файл обновления".to_string());
    }

    let base = server_url.trim().trim_end_matches('/');
    let full = if trimmed.starts_with("https://") || trimmed.starts_with("http://") {
        trimmed.to_string()
    } else if trimmed.starts_with('/') && !base.is_empty() {
        format!("{base}{trimmed}")
    } else {
        return Err("Некорректная ссылка на обновление".to_string());
    };

    let parsed = tauri::Url::parse(&full)
        .map_err(|_| "Некорректный адрес файла обновления".to_string())?;
    let scheme = parsed.scheme();
    if scheme != "https" && scheme != "http" {
        return Err("Поддерживаются только http/https адреса обновлений".to_string());
    }

    let url_host = parsed
        .host_str()
        .map(|h| h.to_ascii_lowercase())
        .unwrap_or_default();
    let srv_host = extract_host(base).unwrap_or_default();
    let allowed = (!srv_host.is_empty() && url_host == srv_host)
        || url_host == "github.com"
        || url_host.ends_with(".githubusercontent.com");
    if !allowed {
        return Err("Скачивание обновления разрешено только с вашего сервера HomeMusic или GitHub".to_string());
    }

    Ok(parsed)
}

struct WinHttpGuard(*mut c_void);

impl Drop for WinHttpGuard {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                let _ = WinHttpCloseHandle(self.0);
            }
        }
    }
}

fn to_wide_null(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

fn download_and_verify(
    state: &UpdaterState,
    url: &tauri::Url,
    version: &str,
    expected_sha256: Option<&str>,
) -> Result<(PathBuf, u64), String> {
    let mode_suffix = match detect_install_mode() {
        InstallMode::Setup => "Setup",
        InstallMode::Portable => "Portable",
    };
    let temp_dir = std::env::temp_dir();
    let part_path = temp_dir.join(format!(
        "HomeMusic-{mode_suffix}-{version}-{}.part",
        std::process::id()
    ));
    let final_path = temp_dir.join(format!("HomeMusic-{mode_suffix}-{version}.exe"));

    let res = stream_url_to_part(state, url, version, &part_path, expected_sha256);
    if let Err(err) = res {
        let _ = fs::remove_file(&part_path);
        return Err(err);
    }
    let total = res?;

    if final_path.exists() {
        let _ = fs::remove_file(&final_path);
    }
    fs::rename(&part_path, &final_path).map_err(|e| {
        let _ = fs::remove_file(&part_path);
        format!("Не удалось подготовить файл обновления: {e}")
    })?;

    Ok((final_path, total))
}

fn stream_url_to_part(
    state: &UpdaterState,
    url: &tauri::Url,
    version: &str,
    part_path: &Path,
    expected_sha256: Option<&str>,
) -> Result<u64, String> {
    let is_https = url.scheme() == "https";
    let host = url
        .host_str()
        .ok_or_else(|| "Не указан хост сервера обновления".to_string())?;
    let port = url
        .port_or_known_default()
        .unwrap_or(if is_https { 443 } else { 80 });
    let mut path_and_query = url.path().to_string();
    if path_and_query.is_empty() {
        path_and_query.push('/');
    }
    if let Some(q) = url.query() {
        if !q.is_empty() {
            path_and_query.push('?');
            path_and_query.push_str(q);
        }
    }

    let host_w = to_wide_null(host);
    let path_w = to_wide_null(&path_and_query);

    unsafe {
        let h_session = WinHttpOpen(
            w!("HomeMusicWindowsUpdater/1.0"),
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            PCWSTR::null(),
            PCWSTR::null(),
            0,
        );
        if h_session.is_null() {
            return Err("Не удалось инициализировать сетевой клиент Windows (WinHTTP)".to_string());
        }
        let _g_session = WinHttpGuard(h_session);

        let _ = WinHttpSetTimeouts(h_session, 15_000, 15_000, 30_000, 60_000);

        let h_connect = WinHttpConnect(h_session, PCWSTR(host_w.as_ptr()), port, 0);
        if h_connect.is_null() {
            return Err("Не удалось подключиться к серверу для скачивания обновления".to_string());
        }
        let _g_connect = WinHttpGuard(h_connect);

        let flags = if is_https {
            WINHTTP_FLAG_SECURE
        } else {
            WINHTTP_OPEN_REQUEST_FLAGS(0)
        };
        let h_req = WinHttpOpenRequest(
            h_connect,
            w!("GET"),
            PCWSTR(path_w.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            std::ptr::null(),
            flags,
        );
        if h_req.is_null() {
            return Err("Не удалось создать запрос на скачивание обновления".to_string());
        }
        let _g_req = WinHttpGuard(h_req);

        WinHttpSendRequest(h_req, None, None, 0, 0, 0)
            .map_err(|_| "Сервер недоступен — не удалось отправить запрос на обновление".to_string())?;
        WinHttpReceiveResponse(h_req, std::ptr::null_mut())
            .map_err(|_| "Сервер оборвал соединение при скачивании обновления".to_string())?;

        let mut status_code: u32 = 0;
        let mut status_len = std::mem::size_of::<u32>() as u32;
        WinHttpQueryHeaders(
            h_req,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some(&mut status_code as *mut u32 as *mut c_void),
            &mut status_len,
            std::ptr::null_mut(),
        )
        .map_err(|_| "Не удалось прочитать статус ответа сервера".to_string())?;

        if status_code != 200 {
            return Err(format!(
                "Сервер вернул ошибку HTTP {status_code} при скачивании обновления"
            ));
        }

        let total_bytes = query_content_length(h_req).unwrap_or(0);
        if let Ok(mut g) = state.inner.lock() {
            if g.version == version {
                g.total_bytes = total_bytes;
            }
        }

        let mut out_file = File::create(part_path)
            .map_err(|e| format!("Не удалось создать временный файл обновления: {e}"))?;
        let mut hasher = Sha256::new();
        let mut buf = vec![0u8; 64 * 1024];
        let mut downloaded: u64 = 0;
        let mut header_prefix = [0u8; 2];
        let mut prefix_filled = 0usize;

        loop {
            let mut read_now: u32 = 0;
            WinHttpReadData(
                h_req,
                buf.as_mut_ptr() as *mut c_void,
                buf.len() as u32,
                &mut read_now,
            )
            .map_err(|_| "Соединение прервалось во время загрузки обновления".to_string())?;

            if read_now == 0 {
                break;
            }
            let chunk = &buf[..read_now as usize];
            while prefix_filled < 2 && prefix_filled < chunk.len() {
                header_prefix[prefix_filled] = chunk[prefix_filled];
                prefix_filled += 1;
            }
            out_file
                .write_all(chunk)
                .map_err(|e| format!("Ошибка записи файла обновления на диск: {e}"))?;
            hasher.update(chunk);
            downloaded += read_now as u64;

            if let Ok(mut g) = state.inner.lock() {
                if g.version == version {
                    g.downloaded_bytes = downloaded;
                    if total_bytes > 0 {
                        g.total_bytes = total_bytes;
                    }
                }
            }
        }

        out_file
            .flush()
            .map_err(|e| format!("Не удалось сохранить файл обновления: {e}"))?;

        if downloaded < MIN_BINARY_BYTES || prefix_filled < 2 || &header_prefix != b"MZ" {
            return Err("Скачанный файл повреждён или не является приложением Windows".to_string());
        }

        if total_bytes > 0 && downloaded != total_bytes {
            return Err("Файл обновления скачался не полностью — попробуйте ещё раз".to_string());
        }

        if let Some(exp) = expected_sha256 {
            let clean_exp = exp.trim().to_ascii_lowercase();
            if clean_exp.len() == 64 && clean_exp.chars().all(|c| c.is_ascii_hexdigit()) {
                let actual_hex = to_lower_hex(&hasher.finalize());
                if actual_hex != clean_exp {
                    return Err(
                        "Контрольная сумма файла обновления не совпала — скачайте обновление повторно"
                            .to_string(),
                    );
                }
            }
        }

        Ok(downloaded)
    }
}

unsafe fn query_content_length(h_req: *mut c_void) -> Option<u64> {
    let mut wide_buf = [0u16; 32];
    let mut byte_len = (wide_buf.len() * std::mem::size_of::<u16>()) as u32;
    WinHttpQueryHeaders(
        h_req,
        WINHTTP_QUERY_CONTENT_LENGTH,
        PCWSTR::null(),
        Some(wide_buf.as_mut_ptr() as *mut c_void),
        &mut byte_len,
        std::ptr::null_mut(),
    )
    .ok()?;
    let char_len = (byte_len as usize) / std::mem::size_of::<u16>();
    let text = String::from_utf16_lossy(&wide_buf[..char_len.min(wide_buf.len())]);
    text.trim_matches('\0').trim().parse::<u64>().ok()
}

fn to_lower_hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_allowed_update_urls() {
        let srv = "https://music.pleasedonthackme.ru";
        let rel = resolve_allowed_update_url(srv, "/api/windows/HomeMusic-Setup.exe").unwrap();
        assert_eq!(
            rel.as_str(),
            "https://music.pleasedonthackme.ru/api/windows/HomeMusic-Setup.exe"
        );

        let gh = resolve_allowed_update_url(
            srv,
            "https://github.com/alenkimov/HomeMusic-public/releases/latest/download/HomeMusic-Setup.exe",
        )
        .unwrap();
        assert_eq!(gh.host_str(), Some("github.com"));

        assert!(resolve_allowed_update_url(srv, "https://evil.example.com/payload.exe").is_err());
        assert!(resolve_allowed_update_url(srv, "file:///C:/Windows/System32/calc.exe").is_err());
    }

    #[test]
    fn sanitizes_version_strings() {
        assert_eq!(sanitize_version(" 2026.12.73 "), "2026.12.73");
        assert_eq!(sanitize_version("../../2026.12.73;calc"), "....2026.12.73calc");
    }
}
