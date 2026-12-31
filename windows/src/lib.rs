mod app_icon;
mod config;
mod discord_rpc;
mod taskbar;
mod tray;
mod updater;

use config::{baked_server_url, extract_host, normalize_server_url, version_code, version_name, DesktopConfig};
use discord_rpc::{DiscordWorker, NowPlayingTrack};
use taskbar::ThumbState;
use tray::TrayHandles;
pub(crate) use tray::TRAY_ID;
use updater::{detect_install_mode, UpdaterState};
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::http::{header, Method, Response, StatusCode};
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_opener::OpenerExt;

const BROWSER_ARGS: &str = "--unlimited-storage --disable-background-timer-throttling --disable-renderer-backgrounding --autoplay-policy=no-user-gesture-required";

#[derive(Debug, Clone, Default)]
pub(crate) struct PlaybackSnapshot {
    pub(crate) title: String,
    pub(crate) artist: String,
    pub(crate) album: String,
    pub(crate) playing: bool,
    pub(crate) liked: bool,
    pub(crate) has_track: bool,
    pub(crate) position_ms: u64,
    pub(crate) duration_ms: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct UiChromeSnapshot {
    pub(crate) window_title: String,
    pub(crate) has_track: bool,
    pub(crate) playing: bool,
    pub(crate) liked: bool,
}

pub(crate) struct PlayerState {
    pub(crate) config: Mutex<DesktopConfig>,
    pub(crate) playback: Mutex<PlaybackSnapshot>,
    pub(crate) last_ui: Mutex<Option<UiChromeSnapshot>>,
    pub(crate) discord: DiscordWorker,
    pub(crate) tray_items: Mutex<Option<TrayHandles>>,
    pub(crate) updater: Arc<UpdaterState>,
    pub(crate) quitting: AtomicBool,
    pub(crate) pending_route: Mutex<Option<String>>,
    pub(crate) bridge_token: String,
}

fn generate_bridge_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id() as u128;
    let stack_addr = (&nanos as *const u128 as usize) as u128;
    let a = nanos ^ (pid.rotate_left(37)) ^ (stack_addr.rotate_left(19));
    let b = a.wrapping_mul(0x9E3779B97F4A7C15_u128).rotate_left(29) ^ 0xD1B54A32D192ED03_u128;
    format!("{a:032x}{b:032x}")
}

fn make_boot_script(cfg: &DesktopConfig, token: &str) -> String {
    let v_name = json!(version_name());
    let v_code = version_code();
    let mode = json!(detect_install_mode().as_str());
    let srv = json!(cfg.effective_server_url());
    let baked = json!(baked_server_url());
    let custom = json!(cfg.custom_server_url);
    let tok = json!(token);

    format!(
        r#"(function() {{
  const TOKEN = {tok};
  let serverUrl = {srv};
  let customUrl = {custom};
  const bakedUrl = {baked};
  const vName = {v_name};
  const vCode = {v_code};
  const installMode = {mode};

  async function send(cmd, payload) {{
    try {{
      const body = Object.assign({{ cmd: cmd }}, payload || {{}});
      const res = await fetch('https://hmipc.localhost/rpc', {{
        method: 'POST',
        headers: {{
          'Content-Type': 'application/json',
          'X-HM-Token': TOKEN
        }},
        body: JSON.stringify(body)
      }});
      return await res.json();
    }} catch (_err) {{
      return {{ ok: false }};
    }}
  }}

  const bridge = {{
    get versionName() {{ return vName; }},
    get versionCode() {{ return vCode; }},
    get installMode() {{ return installMode; }},
    get serverUrl() {{ return serverUrl; }},
    get bakedServerUrl() {{ return bakedUrl; }},
    get customServerUrl() {{ return customUrl; }},
    get frameless() {{ return true; }},
    getVersionName: function() {{ return vName; }},
    getVersionCode: function() {{ return vCode; }},
    getInstallMode: function() {{ return installMode; }},
    send: send
  }};

  Object.defineProperty(window, 'HomeMusicWindows', {{
    value: bridge,
    configurable: false,
    writable: false
  }});

  window.__hmWinSetServerState = function(nextServer, nextCustom) {{
    serverUrl = nextServer || '';
    customUrl = nextCustom || '';
  }};

  window.addEventListener('keydown', function(e) {{
    if (e.ctrlKey && e.shiftKey && (e.key === 'S' || e.key === 's' || e.key === 'Ы' || e.key === 'ы')) {{
      e.preventDefault();
      void send('openServerSetup');
    }}
  }});
}})();"#
    )
}

fn extract_route_from_arg(raw: &str, server_host: Option<&str>) -> Option<String> {
    let trimmed = raw.trim().trim_matches('"');
    let parsed = tauri::Url::parse(trimmed).ok()?;
    if parsed.scheme().eq_ignore_ascii_case("homemusic") {
        let host = parsed.host_str().unwrap_or("");
        if host.eq_ignore_ascii_case("open") {
            if let Some(q) = parsed.query() {
                if !q.is_empty() {
                    return Some(format!("/open?{q}"));
                }
            }
        }
        let path_part = parsed.path().trim_matches('/');
        let mut combined = String::from("/");
        if !host.is_empty() {
            combined.push_str(host);
            if !path_part.is_empty() {
                combined.push('/');
                combined.push_str(path_part);
            }
        } else if !path_part.is_empty() {
            combined.push_str(path_part);
        }
        if let Some(q) = parsed.query() {
            if !q.is_empty() {
                combined.push('?');
                combined.push_str(q);
            }
        }
        return Some(if combined == "/" { "/home".to_string() } else { combined });
    }
    if let (Some(srv_host), Some(url_host)) = (server_host, parsed.host_str()) {
        if url_host.eq_ignore_ascii_case(srv_host) {
            if let Some(frag) = parsed.fragment() {
                if !frag.is_empty() {
                    return Some(if frag.starts_with('/') {
                        frag.to_string()
                    } else {
                        format!("/{frag}")
                    });
                }
            }
        }
    }
    None
}

pub(crate) fn dispatch_js_action(win: &WebviewWindow, action: &str, arg: Option<&str>) {
    let act_json = serde_json::to_string(action).unwrap_or_else(|_| "\"\"".to_string());
    let arg_json = match arg {
        Some(a) => serde_json::to_string(a).unwrap_or_else(|_| "undefined".to_string()),
        None => "undefined".to_string(),
    };
    let script = format!("window.__hmNativeAction && window.__hmNativeAction({act_json}, {arg_json});");
    let _ = win.eval(&script);
}

pub(crate) fn show_and_focus_main(app: &AppHandle, state: &PlayerState) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
    let thumb = current_thumb_state(state);
    taskbar::notify_window_shown(app, thumb);
}

pub(crate) fn open_web_route(app: &AppHandle, state: &PlayerState, route: &str) {
    show_and_focus_main(app, state);
    let clean = if route.starts_with('/') {
        route.to_string()
    } else {
        format!("/{route}")
    };
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    let on_setup = win
        .url()
        .ok()
        .and_then(|u| u.host_str().map(|h| h.eq_ignore_ascii_case("tauri.localhost")))
        .unwrap_or(false);
    if on_setup {
        let srv = state
            .config
            .lock()
            .map(|c| c.effective_server_url())
            .unwrap_or_default();
        if !srv.is_empty() {
            if let Ok(url) = tauri::Url::parse(&format!("{srv}/#{clean}")) {
                let _ = win.navigate(url);
            }
        }
        return;
    }
    dispatch_js_action(&win, "openRoute", Some(&clean));
}

fn current_thumb_state(state: &PlayerState) -> ThumbState {
    state
        .playback
        .lock()
        .map(|s| ThumbState {
            has_track: s.has_track,
            playing: s.playing,
            liked: s.liked,
        })
        .unwrap_or_default()
}

fn refresh_tray_and_title(app: &AppHandle, state: &Arc<PlayerState>) {
    let snap = state
        .playback
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default();

    sync_discord_state(state, &snap);

    let window_title = if snap.has_track && !snap.title.is_empty() {
        if snap.artist.is_empty() {
            format!("{} · HomeMusic", snap.title)
        } else {
            format!("{} — {} · HomeMusic", snap.artist, snap.title)
        }
    } else {
        "HomeMusic".to_string()
    };

    let next_ui = UiChromeSnapshot {
        window_title: window_title.clone(),
        has_track: snap.has_track,
        playing: snap.playing,
        liked: snap.liked,
    };
    if let Ok(mut last_guard) = state.last_ui.lock() {
        if last_guard.as_ref() == Some(&next_ui) {
            return;
        }
        *last_guard = Some(next_ui);
    }

    let thumb = ThumbState {
        has_track: snap.has_track,
        playing: snap.playing,
        liked: snap.liked,
    };
    let app_main = app.clone();
    let state_main = Arc::clone(state);
    let _ = app.run_on_main_thread(move || {
        if let Some(win) = app_main.get_webview_window("main") {
            let _ = win.set_title(&window_title);
        }
        tray::sync_tray_items(&app_main, &state_main, &snap, &window_title);
    });

    taskbar::update(app, thumb);
}

pub(crate) fn sync_discord_state(state: &PlayerState, snap: &PlaybackSnapshot) {
    let (enabled, client_id) = state
        .config
        .lock()
        .map(|c| (c.discord_rpc_enabled, c.discord_client_id.clone()))
        .unwrap_or((false, String::new()));
    let track = if snap.has_track {
        Some(NowPlayingTrack {
            playing: snap.playing,
            title: snap.title.clone(),
            artist: snap.artist.clone(),
            album: snap.album.clone(),
            position_ms: snap.position_ms,
            duration_ms: snap.duration_ms,
        })
    } else {
        None
    };
    state.discord.sync(enabled, &client_id, track);
}

pub(crate) fn persist_window_geometry(win: &WebviewWindow, state: &PlayerState) {
    let maximized = win.is_maximized().unwrap_or(false);
    let minimized = win.is_minimized().unwrap_or(false);
    if minimized {
        return;
    }
    let scale = win.scale_factor().unwrap_or(1.0).max(0.5);
    let Ok(mut cfg) = state.config.lock() else {
        return;
    };
    cfg.maximized = maximized;
    if !maximized {
        if let Ok(size) = win.inner_size() {
            let w = (size.width as f64 / scale).round();
            let h = (size.height as f64 / scale).round();
            if w >= 640.0 && h >= 480.0 {
                cfg.window_width = w;
                cfg.window_height = h;
            }
        }
        if let Ok(pos) = win.outer_position() {
            if pos.x > -16_000 && pos.y > -16_000 {
                cfg.window_x = Some(pos.x);
                cfg.window_y = Some(pos.y);
            }
        }
    }
    cfg.save();
}

#[derive(Debug, Deserialize)]
#[serde(default)]
struct RpcRequest {
    cmd: String,
    url: Option<String>,
    version: Option<String>,
    sha256: Option<String>,
    title: Option<String>,
    artist: Option<String>,
    album: Option<String>,
    playing: Option<bool>,
    liked: Option<bool>,
    position_ms: Option<u64>,
    duration_ms: Option<u64>,
    key: Option<String>,
    png16: Option<String>,
    png24: Option<String>,
    png32: Option<String>,
    png48: Option<String>,
    png64: Option<String>,
    png256: Option<String>,
    bass: Option<f32>,
    mid: Option<f32>,
    active: Option<bool>,
    icon: Option<String>,
    accent: Option<String>,
}

impl Default for RpcRequest {
    fn default() -> Self {
        Self {
            cmd: String::new(),
            url: None,
            version: None,
            sha256: None,
            title: None,
            artist: None,
            album: None,
            playing: None,
            liked: None,
            position_ms: None,
            duration_ms: None,
            key: None,
            png16: None,
            png24: None,
            png32: None,
            png48: None,
            png64: None,
            png256: None,
            bass: None,
            mid: None,
            active: None,
            icon: None,
            accent: None,
        }
    }
}

fn cors_json_response(status: StatusCode, body: Value) -> Response<Vec<u8>> {
    let bytes = serde_json::to_vec(&body).unwrap_or_else(|_| b"{}".to_vec());
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, "application/json")
        .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
        .header(header::ACCESS_CONTROL_ALLOW_METHODS, "POST, OPTIONS")
        .header(header::ACCESS_CONTROL_ALLOW_HEADERS, "Content-Type, X-HM-Token")
        .header("Access-Control-Allow-Private-Network", "true")
        .body(bytes)
        .unwrap_or_else(|_| Response::new(Vec::new()))
}

fn run_on_main_window(app: &AppHandle, f: impl FnOnce(WebviewWindow) + Send + 'static) {
    let app_clone = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(win) = app_clone.get_webview_window("main") {
            f(win);
        }
    });
}

fn handle_window_rpc(app: &AppHandle, cmd: &str) -> Option<Value> {
    match cmd {
        "winMinimize" => {
            run_on_main_window(app, |win| {
                let _ = win.minimize();
            });
            Some(json!({ "ok": true }))
        }
        "winToggleMaximize" => {
            run_on_main_window(app, |win| {
                let is_max = win.is_maximized().unwrap_or(false);
                if is_max {
                    let _ = win.unmaximize();
                } else {
                    let _ = win.maximize();
                }
            });
            Some(json!({ "ok": true }))
        }
        "winClose" => {
            run_on_main_window(app, |win| {
                let _ = win.close();
            });
            Some(json!({ "ok": true }))
        }
        "winStartDrag" => {
            run_on_main_window(app, |win| {
                let _ = win.start_dragging();
            });
            Some(json!({ "ok": true }))
        }
        "winIsMaximized" => {
            let maximized = app
                .get_webview_window("main")
                .and_then(|w| w.is_maximized().ok())
                .unwrap_or(false);
            Some(json!({ "ok": true, "maximized": maximized }))
        }
        _ => None,
    }
}

fn handle_updater_rpc(app: &AppHandle, state: &Arc<PlayerState>, req: &RpcRequest) -> Option<Value> {
    match req.cmd.as_str() {
        "startUpdateDownload" => {
            let server_url = state
                .config
                .lock()
                .map(|c| c.effective_server_url())
                .unwrap_or_default();
            let raw_url = req.url.as_deref().unwrap_or_default();
            let ver = req.version.as_deref().unwrap_or_default();
            let res = match state
                .updater
                .start_download(&server_url, raw_url, ver, req.sha256.clone())
            {
                Ok(status) => json!({ "ok": true, "status": status }),
                Err(err) => json!({ "ok": false, "error": err }),
            };
            Some(res)
        }
        "getUpdateStatus" => Some(json!({ "ok": true, "status": state.updater.snapshot() })),
        "applyDownloadedUpdate" => {
            if let Err(err) = state.updater.spawn_apply_and_relaunch() {
                return Some(json!({ "ok": false, "error": err }));
            }
            state.quitting.store(true, Ordering::SeqCst);
            state.discord.clear_async();
            if let Some(win) = app.get_webview_window("main") {
                persist_window_geometry(&win, state);
            }
            let app_exit = app.clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_millis(90));
                app_exit.exit(0);
            });
            Some(json!({ "ok": true }))
        }
        _ => None,
    }
}

fn handle_appearance_rpc(app: &AppHandle, req: &RpcRequest) -> Option<Value> {
    match req.cmd.as_str() {
        "setAppIcon" => {
            let Some(p32) = req.png32.as_deref() else {
                return Some(json!({ "ok": false, "error": "Не передана иконка 32x32" }));
            };
            let Some(p64) = req.png64.as_deref() else {
                return Some(json!({ "ok": false, "error": "Не передана иконка 64x64" }));
            };
            let Some(p256) = req.png256.as_deref() else {
                return Some(json!({ "ok": false, "error": "Не передана иконка 256x256" }));
            };
            let res = match app_icon::apply_app_icon(
                app,
                req.key.as_deref(),
                app_icon::IconFrames {
                    png16: req.png16.as_deref(),
                    png24: req.png24.as_deref(),
                    png32: p32,
                    png48: req.png48.as_deref(),
                    png64: p64,
                    png256: p256,
                },
            ) {
                Ok(()) => json!({ "ok": true }),
                Err(err) => json!({ "ok": false, "error": err }),
            };
            Some(res)
        }
        "setBeatLevels" => {
            app_icon::set_beat_levels(
                app,
                req.active.unwrap_or(false),
                req.bass.unwrap_or(0.0),
                req.mid.unwrap_or(0.0),
                req.icon.as_deref(),
                req.accent.as_deref(),
            );
            Some(json!({ "ok": true }))
        }
        _ => None,
    }
}

fn handle_rpc(app: &AppHandle, state: &Arc<PlayerState>, req: RpcRequest) -> Value {
    if let Some(res) = handle_window_rpc(app, &req.cmd) {
        return res;
    }
    if let Some(res) = handle_updater_rpc(app, state, &req) {
        return res;
    }
    if let Some(res) = handle_appearance_rpc(app, &req) {
        return res;
    }
    match req.cmd.as_str() {
        "setMetadata" => {
            if let Ok(mut pb) = state.playback.lock() {
                let title = req.title.unwrap_or_default();
                pb.has_track = !title.trim().is_empty();
                pb.title = title;
                pb.artist = req.artist.unwrap_or_default();
                pb.album = req.album.unwrap_or_default();
                if let Some(dur) = req.duration_ms {
                    pb.duration_ms = dur;
                }
                if let Some(liked) = req.liked {
                    pb.liked = liked;
                }
            }
            refresh_tray_and_title(app, state);
            json!({ "ok": true })
        }
        "setPlaybackState" => {
            if let Ok(mut pb) = state.playback.lock() {
                if let Some(playing) = req.playing {
                    pb.playing = playing;
                }
                if let Some(pos) = req.position_ms {
                    pb.position_ms = pos;
                }
            }
            refresh_tray_and_title(app, state);
            json!({ "ok": true })
        }
        "setLiked" => {
            if let Ok(mut pb) = state.playback.lock() {
                if let Some(liked) = req.liked {
                    pb.liked = liked;
                }
            }
            refresh_tray_and_title(app, state);
            json!({ "ok": true })
        }
        "clearSession" => {
            if let Ok(mut pb) = state.playback.lock() {
                *pb = PlaybackSnapshot::default();
            }
            refresh_tray_and_title(app, state);
            json!({ "ok": true })
        }
        "openServerSetup" => {
            run_on_main_window(app, |win| {
                if let Ok(url) = tauri::Url::parse("https://tauri.localhost/index.html") {
                    let _ = win.navigate(url);
                }
            });
            json!({ "ok": true })
        }
        "openCurrentServer" => {
            let target = state
                .config
                .lock()
                .map(|c| c.effective_server_url())
                .unwrap_or_default();
            if let Ok(parsed) = tauri::Url::parse(&target) {
                run_on_main_window(app, move |win| {
                    let _ = win.navigate(parsed);
                });
                json!({ "ok": true })
            } else {
                json!({ "ok": false, "error": "Адрес сервера ещё не настроен" })
            }
        }
        "setServerUrl" => {
            let raw = req.url.unwrap_or_default();
            let trimmed = raw.trim();
            let next_custom = if trimmed.is_empty() {
                if baked_server_url().is_empty() {
                    return json!({ "ok": false, "error": "Введите корректный http:// или https:// адрес сервера" });
                }
                String::new()
            } else {
                let Some(norm) = normalize_server_url(trimmed) else {
                    return json!({ "ok": false, "error": "Некорректный адрес сервера (пример: https://music.example.com)" });
                };
                norm
            };

            let effective = {
                let Ok(mut cfg) = state.config.lock() else {
                    return json!({ "ok": false, "error": "Не удалось сохранить настройки" });
                };
                cfg.custom_server_url = next_custom.clone();
                cfg.save();
                cfg.effective_server_url()
            };

            let Ok(parsed) = tauri::Url::parse(&effective) else {
                return json!({ "ok": false, "error": "Некорректный адрес сервера" });
            };

            let eff_js = serde_json::to_string(&effective).unwrap_or_else(|_| "\"\"".to_string());
            let cust_js = serde_json::to_string(&next_custom).unwrap_or_else(|_| "\"\"".to_string());
            run_on_main_window(app, move |win| {
                let _ = win.eval(&format!(
                    "window.__hmWinSetServerState && window.__hmWinSetServerState({eff_js}, {cust_js});"
                ));
                let _ = win.navigate(parsed);
            });
            json!({ "ok": true, "server_url": effective })
        }
        "openExternal" => {
            let Some(raw) = req.url else {
                return json!({ "ok": false, "error": "Неподдерживаемый адрес ссылки" });
            };
            let Ok(parsed) = tauri::Url::parse(&raw) else {
                return json!({ "ok": false, "error": "Неподдерживаемый адрес ссылки" });
            };
            if !matches!(parsed.scheme(), "http" | "https") {
                return json!({ "ok": false, "error": "Неподдерживаемый адрес ссылки" });
            }
            match app.opener().open_url(parsed.as_str(), None::<&str>) {
                Ok(()) => json!({ "ok": true }),
                Err(e) => json!({ "ok": false, "error": e.to_string() }),
            }
        }
        _ => json!({ "ok": false, "error": "Неизвестная команда" }),
    }
}

fn is_download_installer_path(path: &str) -> bool {
    matches!(
        path,
        "/api/windows/exe"
            | "/api/windows/HomeMusic-Setup.exe"
            | "/api/windows/portable"
            | "/api/windows/HomeMusic-Portable.exe"
            | "/api/android/apk"
            | "/api/ios/ipa"
            | "/api/ios/HomeMusic.ipa"
    )
}

fn restore_window_bounds(win: &WebviewWindow, cfg: &DesktopConfig) {
    if let (Some(x), Some(y)) = (cfg.window_x, cfg.window_y) {
        let on_any_monitor = win
            .available_monitors()
            .ok()
            .map(|mons| {
                mons.into_iter().any(|m| {
                    let mp = m.position();
                    let ms = m.size();
                    x + 120 >= mp.x
                        && x < mp.x + ms.width as i32 - 80
                        && y + 80 >= mp.y
                        && y < mp.y + ms.height as i32 - 80
                })
            })
            .unwrap_or(true);
        if on_any_monitor {
            let _ = win.set_position(PhysicalPosition::new(x, y));
        } else {
            let _ = win.center();
        }
    }
    if cfg.maximized {
        let _ = win.maximize();
    } else {
        let scale = win.scale_factor().unwrap_or(1.0).max(0.5);
        let _ = win.set_size(PhysicalSize::new(
            (cfg.window_width.max(780.0) * scale).round() as u32,
            (cfg.window_height.max(540.0) * scale).round() as u32,
        ));
    }
}

fn is_same_server_origin(url: &tauri::Url, server_url_str: &str) -> bool {
    let Ok(srv) = tauri::Url::parse(server_url_str) else {
        return false;
    };
    let (Some(u_host), Some(s_host)) = (url.host_str(), srv.host_str()) else {
        return false;
    };
    url.scheme().eq_ignore_ascii_case(srv.scheme())
        && u_host.eq_ignore_ascii_case(s_host)
        && url.port_or_known_default() == srv.port_or_known_default()
}

#[derive(Debug, PartialEq, Eq)]
enum NewWindowDecision {
    Allow,
    OpenRoute(String),
    OpenExternal,
    Deny,
}

fn decide_new_window(url: &tauri::Url, server_url: &str) -> NewWindowDecision {
    if url.as_str() == "about:blank" {
        return NewWindowDecision::Allow;
    }
    let scheme = url.scheme();
    if scheme == "https" || scheme == "http" {
        if is_same_server_origin(url, server_url) && !is_download_installer_path(url.path()) {
            if let Some(frag) = url.fragment().filter(|f| f.starts_with('/')) {
                return NewWindowDecision::OpenRoute(frag.to_string());
            }
        }
        return NewWindowDecision::OpenExternal;
    }
    NewWindowDecision::Deny
}

fn handle_new_window_request(
    app: &AppHandle,
    state: &PlayerState,
    url: tauri::Url,
) -> NewWindowResponse<tauri::Wry> {
    let server_url = state
        .config
        .lock()
        .map(|c| c.effective_server_url())
        .unwrap_or_default();
    match decide_new_window(&url, &server_url) {
        NewWindowDecision::Allow => NewWindowResponse::Allow,
        NewWindowDecision::OpenRoute(route) => {
            if let Some(win) = app.get_webview_window("main") {
                dispatch_js_action(&win, "openRoute", Some(&route));
            }
            NewWindowResponse::Deny
        }
        NewWindowDecision::OpenExternal => {
            if let Err(e) = app.opener().open_url(url.as_str(), None::<&str>) {
                eprintln!("failed to open external URL: {e}");
            }
            NewWindowResponse::Deny
        }
        NewWindowDecision::Deny => NewWindowResponse::Deny,
    }
}

fn build_main_window(app: &tauri::App, state: &Arc<PlayerState>) -> tauri::Result<()> {
    let cfg = state
        .config
        .lock()
        .map(|c| c.clone())
        .unwrap_or_default();
    let mut target_str = cfg.effective_server_url();
    if let Ok(mut pending) = state.pending_route.lock() {
        if let Some(route) = pending.take() {
            if !target_str.is_empty() {
                let clean = if route.starts_with('/') {
                    route
                } else {
                    format!("/{route}")
                };
                target_str = format!("{target_str}/#{clean}");
            }
        }
    }

    let initial_url = match tauri::Url::parse(&target_str) {
        Ok(u) if !target_str.is_empty() => WebviewUrl::External(u),
        _ => WebviewUrl::App("index.html".into()),
    };

    let boot_js = make_boot_script(&cfg, &state.bridge_token);
    let ua = format!(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 HomeMusicWindows/{}",
        version_name()
    );

    let state_nav = Arc::clone(state);
    let app_nav = app.handle().clone();
    let state_new_win = Arc::clone(state);
    let app_new_win = app.handle().clone();

    let mut win_builder = WebviewWindowBuilder::new(app, "main", initial_url)
        .title("HomeMusic")
        .decorations(false)
        .resizable(true)
        .shadow(true)
        .inner_size(cfg.window_width.max(800.0), cfg.window_height.max(540.0))
        .min_inner_size(800.0, 540.0)
        .theme(Some(tauri::Theme::Dark))
        .background_color(tauri::window::Color(0, 0, 0, 255))
        .use_https_scheme(true)
        .additional_browser_args(BROWSER_ARGS)
        .user_agent(&ua)
        .initialization_script(&boot_js)
        .on_navigation(move |url| {
            let scheme = url.scheme();
            if matches!(scheme, "tauri" | "about" | "blob" | "data" | "hmipc") {
                return true;
            }
            let host = url.host_str().unwrap_or("").to_ascii_lowercase();
            if host == "tauri.localhost" || host == "hmipc.localhost" {
                return true;
            }
            if scheme == "http" || scheme == "https" {
                let server_url = state_nav
                    .config
                    .lock()
                    .map(|c| c.effective_server_url())
                    .unwrap_or_default();
                if is_same_server_origin(&url, &server_url) && !is_download_installer_path(url.path()) {
                    return true;
                }
                if let Err(e) = app_nav.opener().open_url(url.as_str(), None::<&str>) {
                    eprintln!("failed to open external URL: {e}");
                }
                return false;
            }
            false
        })
        .on_new_window(move |url, _features| {
            handle_new_window_request(&app_new_win, &state_new_win, url)
        });

    if let (Some(x), Some(y)) = (cfg.window_x, cfg.window_y) {
        win_builder = win_builder.position(x as f64, y as f64);
    } else {
        win_builder = win_builder.center();
    }

    let win = win_builder.build()?;
    if let Some(icon) = app_icon::load_saved_window_icon().or_else(|| {
        let def = app.default_window_icon().cloned()?;
        app_icon::cache_fallback_window_icon(&def);
        Some(def)
    }) {
        let _ = win.set_icon(icon);
    }
    app_icon::restore_saved_win32_hicons(&win);
    restore_window_bounds(&win, &cfg);

    let app_tb = app.handle().clone();
    let state_tb = Arc::clone(state);
    taskbar::install(
        &win,
        Arc::new(move |btn_id| {
            let Some(wv) = app_tb.get_webview_window("main") else {
                return;
            };
            match btn_id {
                taskbar::ID_LIKE => dispatch_js_action(&wv, "toggleLike", None),
                taskbar::ID_PREV => dispatch_js_action(&wv, "prev", None),
                taskbar::ID_PLAY_PAUSE => {
                    let playing = state_tb
                        .playback
                        .lock()
                        .map(|p| p.playing)
                        .unwrap_or(false);
                    dispatch_js_action(&wv, if playing { "pause" } else { "play" }, None);
                }
                taskbar::ID_NEXT => dispatch_js_action(&wv, "next", None),
                _ => {}
            }
        }),
    );

    let app_delayed = app.handle().clone();
    let state_delayed = Arc::clone(state);
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(350));
        let thumb = current_thumb_state(&state_delayed);
        taskbar::notify_window_shown(&app_delayed, thumb);
    });
    std::thread::spawn(app_icon::notify_shell_icon_refresh_once);

    Ok(())
}

pub fn run() {
    let initial_cfg = DesktopConfig::load();
    let srv_host = extract_host(&initial_cfg.effective_server_url());
    let mut launch_route: Option<String> = None;
    for arg in std::env::args().skip(1) {
        if let Some(r) = extract_route_from_arg(&arg, srv_host.as_deref()) {
            launch_route = Some(r);
            break;
        }
    }

    let state = Arc::new(PlayerState {
        config: Mutex::new(initial_cfg),
        playback: Mutex::new(PlaybackSnapshot::default()),
        last_ui: Mutex::new(None),
        discord: DiscordWorker::new(),
        tray_items: Mutex::new(None),
        updater: Arc::new(UpdaterState::default()),
        quitting: AtomicBool::new(false),
        pending_route: Mutex::new(launch_route),
        bridge_token: generate_bridge_token(),
    });

    let state_for_single = Arc::clone(&state);
    let state_for_proto = Arc::clone(&state);
    let state_for_setup = Arc::clone(&state);
    let state_for_events = Arc::clone(&state);

    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_single_instance::init(move |app, argv, _cwd| {
            show_and_focus_main(app, &state_for_single);
            let cur_host = state_for_single
                .config
                .lock()
                .ok()
                .and_then(|c| extract_host(&c.effective_server_url()));
            for arg in argv.iter().skip(1) {
                if let Some(route) = extract_route_from_arg(arg, cur_host.as_deref()) {
                    if let Some(win) = app.get_webview_window("main") {
                        dispatch_js_action(&win, "openRoute", Some(&route));
                    }
                    break;
                }
            }
        }))
        .register_asynchronous_uri_scheme_protocol("hmipc", move |ctx, request, responder| {
            if request.method() == Method::OPTIONS {
                responder.respond(cors_json_response(StatusCode::NO_CONTENT, json!({})));
                return;
            }
            if request.method() != Method::POST {
                responder.respond(cors_json_response(StatusCode::METHOD_NOT_ALLOWED, json!({ "ok": false })));
                return;
            }
            let provided = request
                .headers()
                .get("x-hm-token")
                .and_then(|v| v.to_str().ok())
                .unwrap_or("");
            if provided != state_for_proto.bridge_token {
                responder.respond(cors_json_response(StatusCode::FORBIDDEN, json!({ "ok": false })));
                return;
            }
            let parsed: RpcRequest = serde_json::from_slice(request.body()).unwrap_or_default();
            if parsed.cmd == "setAppIcon" {
                let app_bg = ctx.app_handle().clone();
                std::thread::spawn(move || {
                    let out = handle_appearance_rpc(&app_bg, &parsed)
                        .unwrap_or_else(|| json!({ "ok": false }));
                    responder.respond(cors_json_response(StatusCode::OK, out));
                });
                return;
            }
            let out = handle_rpc(ctx.app_handle(), &state_for_proto, parsed);
            responder.respond(cors_json_response(StatusCode::OK, out));
        })
        .setup(move |app| {
            tray::build_tray(app.handle(), &state_for_setup)?;
            build_main_window(app, &state_for_setup)?;
            Ok(())
        })
        .on_window_event(move |window, event| {
            if window.label() != "main" {
                return;
            }
            match event {
                WindowEvent::Resized(_) => {
                    if let Some(wv) = window.app_handle().get_webview_window("main") {
                        let is_max = wv.is_maximized().unwrap_or(false);
                        let _ = wv.eval(&format!(
                            "window.__hmWinMaximized && window.__hmWinMaximized({});",
                            is_max
                        ));
                    }
                }
                WindowEvent::CloseRequested { api, .. } => {
                    if let Some(wv) = window.app_handle().get_webview_window("main") {
                        persist_window_geometry(&wv, &state_for_events);
                    }
                    let should_hide = !state_for_events.quitting.load(Ordering::SeqCst)
                        && state_for_events
                            .config
                            .lock()
                            .map(|c| c.close_to_tray)
                            .unwrap_or(true);
                    if should_hide {
                        api.prevent_close();
                        let _ = window.hide();
                    }
                }
                WindowEvent::Destroyed => {
                    if let Some(wv) = window.app_handle().get_webview_window("main") {
                        persist_window_geometry(&wv, &state_for_events);
                    }
                }
                _ => {}
            }
        })
        .run(tauri::generate_context!())
        .expect("failed to run HomeMusic desktop player");
}

#[cfg(test)]
mod tests {
    use super::{decide_new_window, is_same_server_origin, NewWindowDecision};

    fn parse(raw: &str) -> tauri::Url {
        tauri::Url::parse(raw).expect("valid test url")
    }

    #[test]
    fn server_origin_matches_case_and_default_port() {
        assert!(is_same_server_origin(
            &parse("HTTPS://Music.Example.com:443/#/album/1"),
            "https://music.example.com"
        ));
        assert!(is_same_server_origin(
            &parse("http://localhost:8080/api/health"),
            "http://localhost:8080"
        ));
    }

    #[test]
    fn server_origin_rejects_mismatched_port_scheme_or_host() {
        assert!(!is_same_server_origin(
            &parse("https://music.example.com:8443/#/album/1"),
            "https://music.example.com"
        ));
        assert!(!is_same_server_origin(
            &parse("http://music.example.com/#/album/1"),
            "https://music.example.com"
        ));
        assert!(!is_same_server_origin(
            &parse("https://evil.example.com/#/album/1"),
            "https://music.example.com"
        ));
        assert!(!is_same_server_origin(
            &parse("https://music.example.com/#/album/1"),
            ""
        ));
    }

    #[test]
    fn new_window_allows_only_about_blank() {
        let srv = "https://music.example.com";
        assert_eq!(decide_new_window(&parse("about:blank"), srv), NewWindowDecision::Allow);
        assert_eq!(decide_new_window(&parse("about:srcdoc"), srv), NewWindowDecision::Deny);
        assert_eq!(decide_new_window(&parse("about:config"), srv), NewWindowDecision::Deny);
        assert_eq!(decide_new_window(&parse("javascript:alert(1)"), srv), NewWindowDecision::Deny);
    }

    #[test]
    fn new_window_routes_only_spa_hash_paths_internally() {
        let srv = "https://music.example.com";
        assert_eq!(
            decide_new_window(&parse("https://music.example.com/#/album/123"), srv),
            NewWindowDecision::OpenRoute("/album/123".to_string())
        );
        assert_eq!(
            decide_new_window(&parse("https://music.example.com/#section"), srv),
            NewWindowDecision::OpenExternal
        );
        assert_eq!(
            decide_new_window(&parse("https://music.example.com/api/windows/exe"), srv),
            NewWindowDecision::OpenExternal
        );
        assert_eq!(
            decide_new_window(&parse("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), srv),
            NewWindowDecision::OpenExternal
        );
    }
}
