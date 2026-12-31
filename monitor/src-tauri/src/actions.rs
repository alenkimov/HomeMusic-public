use crate::config::MonitorSettings;
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn to_wsl_path(win_path: &str) -> String {
    let normalized = win_path.replace('\\', "/");
    let bytes = normalized.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() {
        let drive = (bytes[0] as char).to_ascii_lowercase();
        let rest = &normalized[2..];
        format!("/mnt/{drive}{rest}")
    } else {
        normalized
    }
}

fn sh_quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}

fn run_wsl_compose(settings: &MonitorSettings, subcmd: &str) -> Result<String, String> {
    let wsl_dir = to_wsl_path(&settings.project_dir);
    let script = format!("cd {} && docker compose {subcmd}", sh_quote(&wsl_dir));
    let out = Command::new("wsl.exe")
        .args(["-d", &settings.wsl_distro, "--", "bash", "-lc", &script])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("Не удалось запустить wsl.exe: {e}"))?;
    if out.status.success() {
        Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
    } else {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        let fallback = String::from_utf8_lossy(&out.stdout).trim().to_string();
        Err(if err.is_empty() { fallback } else { err })
    }
}

pub fn start_stack(settings: &MonitorSettings) -> Result<(), String> {
    // Wake WSL2 Ubuntu if asleep and keep a lightweight anchor process so Docker Engine stays awake
    let _ = Command::new("wsl.exe")
        .args(["-d", &settings.wsl_distro, "--", "true"])
        .creation_flags(CREATE_NO_WINDOW)
        .status();

    let _ = Command::new("wsl.exe")
        .args(["-d", &settings.wsl_distro, "--exec", "sleep", "infinity"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .spawn();

    run_wsl_compose(settings, "up -d")?;
    Ok(())
}

pub fn stop_stack(settings: &MonitorSettings) -> Result<(), String> {
    run_wsl_compose(settings, "stop")?;
    Ok(())
}

pub fn container_action(
    settings: &MonitorSettings,
    service: &str,
    action: &str,
) -> Result<(), String> {
    if !matches!(action, "start" | "stop" | "restart") {
        return Err(format!("Неизвестное действие: {action}"));
    }
    if service.is_empty()
        || !service
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    {
        return Err(format!("Некорректное имя сервиса: {service}"));
    }
    run_wsl_compose(settings, &format!("{action} {}", sh_quote(service)))?;
    Ok(())
}

pub fn drop_wsl_caches(settings: &MonitorSettings) -> Result<(), String> {
    let out = Command::new("wsl.exe")
        .args([
            "-d",
            &settings.wsl_distro,
            "-u",
            "root",
            "--",
            "sh",
            "-c",
            "sync && echo 3 > /proc/sys/vm/drop_caches",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("Не удалось сбросить кеш WSL2: {e}"))?;
    if out.status.success() {
        Ok(())
    } else {
        Err(String::from_utf8_lossy(&out.stderr).trim().to_string())
    }
}

pub fn open_container_logs(settings: &MonitorSettings, container_name: &str) -> Result<(), String> {
    if container_name.is_empty()
        || !container_name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
    {
        return Err("Некорректное имя контейнера".to_string());
    }

    // Prefer Windows Terminal if installed, fallback to PowerShell
    let wt = Command::new("wt.exe")
        .args([
            "new-tab",
            "--title",
            &format!("Журнал · {container_name}"),
            "wsl.exe",
            "-d",
            &settings.wsl_distro,
            "--",
            "docker",
            "logs",
            "-f",
            "--tail",
            "200",
            container_name,
        ])
        .spawn();

    if wt.is_ok() {
        return Ok(());
    }

    Command::new("powershell.exe")
        .args([
            "-NoExit",
            "-Command",
            &format!(
                "wsl -d {} -- docker logs -f --tail 200 {}",
                settings.wsl_distro, container_name
            ),
        ])
        .spawn()
        .map_err(|e| format!("Не удалось открыть окно логов: {e}"))?;
    Ok(())
}

pub fn run_update_server(settings: &MonitorSettings) -> Result<(), String> {
    let script_path = Path::new(&settings.project_dir)
        .join("scripts")
        .join("update-server.ps1");
    if !script_path.is_file() {
        return Err(format!("Скрипт не найден: {}", script_path.display()));
    }
    let script_str = script_path.to_string_lossy().to_string();

    let wt = Command::new("wt.exe")
        .args([
            "new-tab",
            "--title",
            "HomeMusic · Обновление сервера",
            "-d",
            &settings.project_dir,
            "powershell.exe",
            "-NoExit",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            &script_str,
        ])
        .spawn();

    if wt.is_ok() {
        return Ok(());
    }

    Command::new("powershell.exe")
        .args([
            "-NoExit",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            &script_str,
        ])
        .current_dir(&settings.project_dir)
        .spawn()
        .map_err(|e| format!("Не удалось запустить обновление: {e}"))?;
    Ok(())
}
