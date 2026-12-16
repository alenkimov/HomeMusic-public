mod actions;
mod collector;
mod config;
mod discord_rpc;
mod tray_icon;

use collector::{parse_status_str, Collector, MonitorSnapshot};
use config::MonitorSettings;
use discord_rpc::DiscordRpc;
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, State, WindowEvent};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt as AutostartExt};
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;
use tokio::sync::Notify;
use tray_icon::{render_tray_icon, TrayStatus};

const TRAY_ID: &str = "homemusic-tray";

struct AppState {
    latest: Mutex<MonitorSnapshot>,
    settings: Mutex<MonitorSettings>,
    window_visible: AtomicBool,
    busy_action: AtomicBool,
    user_stopped: AtomicBool,
    last_toggle_ms: AtomicU64,
    wake: Notify,
}

impl AppState {
    fn new(settings: MonitorSettings) -> Self {
        Self {
            latest: Mutex::new(MonitorSnapshot::default()),
            settings: Mutex::new(settings),
            window_visible: AtomicBool::new(false),
            busy_action: AtomicBool::new(false),
            user_stopped: AtomicBool::new(false),
            last_toggle_ms: AtomicU64::new(0),
            wake: Notify::new(),
        }
    }
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn position_flyout(app: &AppHandle, tray_rect: Option<tauri::Rect>) {
    let Some(win) = app.get_webview_window("main") else {
        return;
    };

    // Find monitor containing the tray icon (or fallback to primary monitor)
    let monitor = tray_rect
        .as_ref()
        .and_then(|r| {
            let (rx, ry) = match r.position {
                tauri::Position::Physical(p) => (p.x, p.y),
                tauri::Position::Logical(p) => (p.x as i32, p.y as i32),
            };
            win.available_monitors().ok().and_then(|list| {
                list.into_iter().find(|m| {
                    let pos = m.position();
                    let sz = m.size();
                    rx >= pos.x
                        && rx < pos.x + sz.width as i32
                        && ry >= pos.y
                        && ry < pos.y + sz.height as i32
                })
            })
        })
        .or_else(|| win.primary_monitor().ok().flatten());

    let Some(mon) = monitor else {
        return;
    };

    let scale = mon.scale_factor();
    let wa = mon.work_area();
    let margin = (12.0 * scale).round() as i32;

    let desired_w = (416.0 * scale).round() as u32;
    let desired_h = (644.0 * scale).round() as u32;
    let max_h = (wa.size.height as i32 - margin * 2).max(360) as u32;
    let final_h = desired_h.min(max_h);

    let _ = win.set_size(PhysicalSize::new(desired_w, final_h));

    let x = wa.position.x + wa.size.width as i32 - desired_w as i32 - margin;
    let y = wa.position.y + wa.size.height as i32 - final_h as i32 - margin;
    let _ = win.set_position(PhysicalPosition::new(x.max(wa.position.x), y.max(wa.position.y)));
}

fn toggle_flyout(app: &AppHandle, tray_rect: Option<tauri::Rect>) {
    let state = app.state::<Arc<AppState>>();
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    state.last_toggle_ms.store(now_ms(), Ordering::SeqCst);

    if win.is_visible().unwrap_or(false) {
        let _ = win.hide();
        state.window_visible.store(false, Ordering::SeqCst);
    } else {
        position_flyout(app, tray_rect);
        let _ = win.show();
        let _ = win.set_focus();
        state.window_visible.store(true, Ordering::SeqCst);
        // Push latest snapshot immediately and trigger a fresh live poll
        if let Ok(snap) = state.latest.lock() {
            let _ = app.emit("snapshot", &*snap);
        }
        state.wake.notify_one();
    }
}

fn show_flyout(app: &AppHandle) {
    let state = app.state::<Arc<AppState>>();
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    state.last_toggle_ms.store(now_ms(), Ordering::SeqCst);
    position_flyout(app, None);
    let _ = win.show();
    let _ = win.set_focus();
    state.window_visible.store(true, Ordering::SeqCst);
    if let Ok(snap) = state.latest.lock() {
        let _ = app.emit("snapshot", &*snap);
    }
    state.wake.notify_one();
}

fn format_bytes_short(bytes: u64) -> String {
    const GB: f64 = 1024.0 * 1024.0 * 1024.0;
    const MB: f64 = 1024.0 * 1024.0;
    if bytes as f64 >= GB {
        format!("{:.1} ГБ", bytes as f64 / GB)
    } else {
        format!("{} МБ", (bytes as f64 / MB).round() as u64)
    }
}

fn build_tooltip(snap: &MonitorSnapshot) -> String {
    if !snap.wsl_running {
        return "HomeMusic · Выключен (WSL2 спит)".to_string();
    }
    if !snap.docker_ok {
        return "HomeMusic · Docker не отвечает".to_string();
    }
    if snap.running_count == 0 {
        return "HomeMusic · Остановлен".to_string();
    }
    let state_word = match snap.status.as_str() {
        "ok" => "Работает",
        "warn" => "Внимание",
        "error" => "Есть сбой",
        _ => "Остановлен",
    };
    let mut parts = vec![format!(
        "HomeMusic · {state_word} ({}/{})",
        snap.running_count, snap.total_count
    )];
    if snap.vmmem_bytes > 0 {
        parts.push(format!("WSL {}", format_bytes_short(snap.vmmem_bytes)));
    }
    if let Some(hub) = &snap.hub {
        if let Some(dl) = hub.active_downloads {
            if dl > 0 {
                parts.push(format!("загрузок: {dl}"));
            }
        }
    }
    parts.join(" · ")
}

#[derive(Default)]
struct AlertTracker {
    failed_services: HashSet<String>,
    disk_alerted: bool,
}

impl AlertTracker {
    fn check(&mut self, app: &AppHandle, state: &AppState, snap: &MonitorSnapshot, warn_gb: u64) {
        if state.busy_action.load(Ordering::SeqCst) {
            return;
        }
        if !snap.wsl_running || snap.running_count == 0 {
            if state.user_stopped.load(Ordering::SeqCst) {
                self.failed_services.clear();
            }
            return;
        }

        // If stack is running again, clear user_stopped flag
        state.user_stopped.store(false, Ordering::SeqCst);

        let mut newly_failed = Vec::new();
        let mut current_failed = HashSet::new();
        for c in &snap.containers {
            let bad = c.state == "restarting"
                || c.state == "dead"
                || c.health.as_deref() == Some("unhealthy")
                || (c.state != "running" && snap.running_count > 0);
            if bad {
                current_failed.insert(c.service.clone());
                if !self.failed_services.contains(&c.service) {
                    newly_failed.push(c.service.clone());
                }
            }
        }
        self.failed_services = current_failed;

        if !newly_failed.is_empty() {
            let body = if newly_failed.len() == 1 {
                format!("Сервис {} перешёл в состояние сбоя.", newly_failed[0])
            } else {
                format!("Проблема с сервисами: {}", newly_failed.join(", "))
            };
            let _ = app
                .notification()
                .builder()
                .title("HomeMusic — сбой сервиса")
                .body(body)
                .show();
        }

        if let Some(disk) = &snap.disk {
            let threshold = warn_gb.saturating_mul(1024 * 1024 * 1024);
            let clear_threshold = warn_gb.saturating_add(2).saturating_mul(1024 * 1024 * 1024);
            if warn_gb > 0 && disk.free_bytes < threshold && !self.disk_alerted {
                self.disk_alerted = true;
                let _ = app
                    .notification()
                    .builder()
                    .title("HomeMusic — мало места на диске")
                    .body(format!(
                        "На диске с музыкой ({}) осталось {}.",
                        disk.path,
                        format_bytes_short(disk.free_bytes)
                    ))
                    .show();
            } else if disk.free_bytes >= clear_threshold {
                self.disk_alerted = false;
            }
        }
    }
}

fn spawn_polling_loop(app: AppHandle, state: Arc<AppState>) {
    tauri::async_runtime::spawn(async move {
        let mut collector = Collector::new();
        let mut last_status: Option<TrayStatus> = None;
        let mut alerts = AlertTracker::default();
        let mut rpc = DiscordRpc::default();

        loop {
            let settings = state.settings.lock().unwrap().clone();
            let live = state.window_visible.load(Ordering::SeqCst);

            let snap = collector.collect(&settings, live).await;
            let status = parse_status_str(&snap.status);

            if let Ok(mut guard) = state.latest.lock() {
                *guard = snap.clone();
            }

            // Update tray icon (only redraw on state change) and tooltip
            if let Some(tray) = app.tray_by_id(TRAY_ID) {
                if last_status != Some(status) {
                    let _ = tray.set_icon(Some(render_tray_icon(status)));
                    last_status = Some(status);
                }
                let _ = tray.set_tooltip(Some(build_tooltip(&snap)));
            }

            if live {
                let _ = app.emit("snapshot", &snap);
            }

            alerts.check(&app, &state, &snap, settings.disk_warn_gb);
            let np = snap.hub.as_ref().and_then(|h| h.now_playing.as_ref());
            rpc.sync(&settings, np);

            if !snap.wsl_running {
                collector.drop_helper();
            }

            let wait = if state.window_visible.load(Ordering::SeqCst) {
                Duration::from_secs(2)
            } else {
                Duration::from_secs(12)
            };

            tokio::select! {
                _ = tokio::time::sleep(wait) => {}
                _ = state.wake.notified() => {}
            }
        }
    });
}

// --- Tauri IPC commands --------------------------------------------------------------------------

#[tauri::command]
fn get_snapshot(state: State<'_, Arc<AppState>>) -> MonitorSnapshot {
    state.latest.lock().unwrap().clone()
}

#[tauri::command]
fn refresh_now(state: State<'_, Arc<AppState>>) {
    state.wake.notify_one();
}

#[tauri::command]
fn get_settings(state: State<'_, Arc<AppState>>) -> MonitorSettings {
    state.settings.lock().unwrap().clone()
}

#[tauri::command]
fn update_settings(
    state: State<'_, Arc<AppState>>,
    next: MonitorSettings,
) -> Result<MonitorSettings, String> {
    config::save_settings(&next)?;
    *state.settings.lock().unwrap() = next.clone();
    state.wake.notify_one();
    Ok(next)
}

#[tauri::command]
fn get_autostart(app: AppHandle) -> bool {
    app.autolaunch().is_enabled().unwrap_or(false)
}

#[tauri::command]
fn set_autostart(app: AppHandle, enabled: bool) -> Result<bool, String> {
    let mgr = app.autolaunch();
    if enabled {
        mgr.enable().map_err(|e| e.to_string())?;
    } else {
        mgr.disable().map_err(|e| e.to_string())?;
    }
    Ok(mgr.is_enabled().unwrap_or(enabled))
}

#[tauri::command]
async fn stack_start(state: State<'_, Arc<AppState>>) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    state.busy_action.store(true, Ordering::SeqCst);
    state.user_stopped.store(false, Ordering::SeqCst);
    let res = tokio::task::spawn_blocking(move || actions::start_stack(&settings))
        .await
        .map_err(|e| e.to_string())?;
    state.busy_action.store(false, Ordering::SeqCst);
    state.wake.notify_one();
    res
}

#[tauri::command]
async fn stack_stop(state: State<'_, Arc<AppState>>) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    state.busy_action.store(true, Ordering::SeqCst);
    state.user_stopped.store(true, Ordering::SeqCst);
    let res = tokio::task::spawn_blocking(move || actions::stop_stack(&settings))
        .await
        .map_err(|e| e.to_string())?;
    state.busy_action.store(false, Ordering::SeqCst);
    state.wake.notify_one();
    res
}

#[tauri::command]
async fn service_action(
    state: State<'_, Arc<AppState>>,
    service: String,
    action: String,
) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    state.busy_action.store(true, Ordering::SeqCst);
    let res = tokio::task::spawn_blocking(move || {
        actions::container_action(&settings, &service, &action)
    })
    .await
    .map_err(|e| e.to_string())?;
    state.busy_action.store(false, Ordering::SeqCst);
    state.wake.notify_one();
    res
}

#[tauri::command]
fn open_logs(state: State<'_, Arc<AppState>>, container_name: String) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    actions::open_container_logs(&settings, &container_name)
}

#[tauri::command]
async fn drop_caches(state: State<'_, Arc<AppState>>) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    let res = tokio::task::spawn_blocking(move || actions::drop_wsl_caches(&settings))
        .await
        .map_err(|e| e.to_string())?;
    state.wake.notify_one();
    res
}

#[tauri::command]
fn update_server(state: State<'_, Arc<AppState>>) -> Result<(), String> {
    let settings = state.settings.lock().unwrap().clone();
    actions::run_update_server(&settings)
}

#[tauri::command]
fn open_url(app: AppHandle, url: String) -> Result<(), String> {
    if !(url.starts_with("http://") || url.starts_with("https://")) {
        return Err("Некорректная ссылка".to_string());
    }
    app.opener()
        .open_url(url, None::<&str>)
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn hide_window(app: AppHandle, state: State<'_, Arc<AppState>>) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.hide();
    }
    state.window_visible.store(false, Ordering::SeqCst);
}

pub fn run() {
    let settings = config::load_settings();
    let state = Arc::new(AppState::new(settings));

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_flyout(app);
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            None,
        ))
        .manage(state.clone())
        .invoke_handler(tauri::generate_handler![
            get_snapshot,
            refresh_now,
            get_settings,
            update_settings,
            get_autostart,
            set_autostart,
            stack_start,
            stack_stop,
            service_action,
            open_logs,
            drop_caches,
            update_server,
            open_url,
            hide_window,
        ])
        .setup(move |app| {
            let toggle_i = MenuItem::with_id(app, "toggle", "Открыть панель", true, None::<&str>)?;
            let hub_i = MenuItem::with_id(app, "open_hub", "Открыть HomeMusic", true, None::<&str>)?;
            let nd_i = MenuItem::with_id(app, "open_nd", "Открыть Navidrome", true, None::<&str>)?;
            let sep1 = PredefinedMenuItem::separator(app)?;
            let start_i = MenuItem::with_id(app, "start_stack", "Включить сервер", true, None::<&str>)?;
            let stop_i = MenuItem::with_id(app, "stop_stack", "Выключить сервер", true, None::<&str>)?;
            let upd_i = MenuItem::with_id(app, "update_server", "Обновить сервер…", true, None::<&str>)?;
            let sep2 = PredefinedMenuItem::separator(app)?;
            let quit_i = MenuItem::with_id(app, "quit", "Выход", true, None::<&str>)?;

            let menu = Menu::with_items(
                app,
                &[&toggle_i, &hub_i, &nd_i, &sep1, &start_i, &stop_i, &upd_i, &sep2, &quit_i],
            )?;

            let _tray = TrayIconBuilder::with_id(TRAY_ID)
                .icon(render_tray_icon(TrayStatus::Off))
                .tooltip("HomeMusic · Проверка…")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| {
                    let st = app.state::<Arc<AppState>>().inner().clone();
                    match event.id.as_ref() {
                        "toggle" => show_flyout(app),
                        "open_hub" => {
                            let url = st.settings.lock().unwrap().hub_url.clone();
                            let _ = app.opener().open_url(url, None::<&str>);
                        }
                        "open_nd" => {
                            let url = st.settings.lock().unwrap().navidrome_url.clone();
                            let _ = app.opener().open_url(url, None::<&str>);
                        }
                        "start_stack" => {
                            let settings = st.settings.lock().unwrap().clone();
                            st.busy_action.store(true, Ordering::SeqCst);
                            st.user_stopped.store(false, Ordering::SeqCst);
                            tauri::async_runtime::spawn(async move {
                                let _ = tokio::task::spawn_blocking(move || actions::start_stack(&settings)).await;
                                st.busy_action.store(false, Ordering::SeqCst);
                                st.wake.notify_one();
                            });
                        }
                        "stop_stack" => {
                            let settings = st.settings.lock().unwrap().clone();
                            st.busy_action.store(true, Ordering::SeqCst);
                            st.user_stopped.store(true, Ordering::SeqCst);
                            tauri::async_runtime::spawn(async move {
                                let _ = tokio::task::spawn_blocking(move || actions::stop_stack(&settings)).await;
                                st.busy_action.store(false, Ordering::SeqCst);
                                st.wake.notify_one();
                            });
                        }
                        "update_server" => {
                            let settings = st.settings.lock().unwrap().clone();
                            let _ = actions::run_update_server(&settings);
                        }
                        "quit" => {
                            app.exit(0);
                        }
                        _ => {}
                    }
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        rect,
                        ..
                    } = event
                    {
                        toggle_flyout(tray.app_handle(), Some(rect));
                    }
                })
                .build(app)?;

            // Auto-hide flyout on focus loss (with debounce so tray click toggles cleanly)
            if let Some(win) = app.get_webview_window("main") {
                let win_clone = win.clone();
                let st_clone = state.clone();
                win.on_window_event(move |event| match event {
                    WindowEvent::Focused(false) => {
                        let elapsed = now_ms().saturating_sub(st_clone.last_toggle_ms.load(Ordering::SeqCst));
                        if elapsed > 240 {
                            let _ = win_clone.hide();
                            st_clone.window_visible.store(false, Ordering::SeqCst);
                        }
                    }
                    WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        let _ = win_clone.hide();
                        st_clone.window_visible.store(false, Ordering::SeqCst);
                    }
                    _ => {}
                });
            }

            spawn_polling_loop(app.handle().clone(), state.clone());
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running HomeMusic Monitor");
}
