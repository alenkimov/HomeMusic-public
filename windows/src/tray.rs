use crate::app_icon;
use crate::{
    dispatch_js_action, open_web_route, persist_window_geometry, show_and_focus_main,
    sync_discord_state, PlaybackSnapshot, PlayerState,
};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};

pub const TRAY_ID: &str = "homemusic-player-tray";

pub struct TrayHandles {
    now_playing: MenuItem<tauri::Wry>,
    play_pause: MenuItem<tauri::Wry>,
    next_track: MenuItem<tauri::Wry>,
    prev_track: MenuItem<tauri::Wry>,
    like_toggle: MenuItem<tauri::Wry>,
    close_to_tray: CheckMenuItem<tauri::Wry>,
    discord_rpc: CheckMenuItem<tauri::Wry>,
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    if s.chars().count() <= max_chars {
        s.to_string()
    } else {
        let mut out: String = s.chars().take(max_chars.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

fn play_pause_label(playing: bool, has_track: bool) -> &'static str {
    if playing {
        "Пауза"
    } else if has_track {
        "Продолжить"
    } else {
        "Воспроизвести"
    }
}

pub(crate) fn sync_tray_items(
    app: &AppHandle,
    state: &PlayerState,
    snap: &PlaybackSnapshot,
    tooltip: &str,
) {
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        let _ = tray.set_tooltip(Some(tooltip));
    }

    if let Ok(guard) = state.tray_items.lock() {
        if let Some(items) = guard.as_ref() {
            let np_label = if snap.has_track && !snap.title.is_empty() {
                let raw = if snap.artist.is_empty() {
                    snap.title.clone()
                } else {
                    format!("{} — {}", snap.artist, snap.title)
                };
                truncate_chars(&raw, 48)
            } else {
                "HomeMusic — ничего не играет".to_string()
            };
            let _ = items.now_playing.set_text(np_label);
            let _ = items
                .play_pause
                .set_text(play_pause_label(snap.playing, snap.has_track));
            let _ = items.play_pause.set_enabled(snap.has_track);
            let _ = items.next_track.set_enabled(snap.has_track);
            let _ = items.prev_track.set_enabled(snap.has_track);
            let _ = items.like_toggle.set_enabled(snap.has_track);
            let _ = items.like_toggle.set_text(if snap.liked {
                "Убрать из «Любимого»"
            } else {
                "Добавить в «Любимое»"
            });
        }
    }
}

fn build_appearance_submenus(app: &AppHandle) -> tauri::Result<(Submenu<tauri::Wry>, Submenu<tauri::Wry>)> {
    let icon_plectrum = MenuItem::with_id(app, "icon:plectrum", "Медиатор", true, None::<&str>)?;
    let icon_crystal = MenuItem::with_id(app, "icon:crystal", "Кристалл", true, None::<&str>)?;
    let icon_spirit = MenuItem::with_id(app, "icon:spirit", "Аудио-кот", true, None::<&str>)?;
    let icon_sep = PredefinedMenuItem::separator(app)?;
    let icon_custom = MenuItem::with_id(app, "icon_custom", "Своя иконка…", true, None::<&str>)?;
    let icon_submenu = Submenu::with_items(
        app,
        "Иконка приложения",
        true,
        &[
            &icon_plectrum,
            &icon_crystal,
            &icon_spirit,
            &icon_sep,
            &icon_custom,
        ],
    )?;

    let accent_green = MenuItem::with_id(app, "accent:green", "Зелёный", true, None::<&str>)?;
    let accent_blue = MenuItem::with_id(app, "accent:blue", "Голубой", true, None::<&str>)?;
    let accent_orange = MenuItem::with_id(app, "accent:orange", "Мандарин", true, None::<&str>)?;
    let accent_lavender = MenuItem::with_id(app, "accent:lavender", "Лаванда", true, None::<&str>)?;
    let accent_pink = MenuItem::with_id(app, "accent:pink", "Розовый", true, None::<&str>)?;
    let accent_mono = MenuItem::with_id(app, "accent:mono", "Монохром", true, None::<&str>)?;
    let accent_sep = PredefinedMenuItem::separator(app)?;
    let accent_custom = MenuItem::with_id(app, "accent_custom", "Свой цвет…", true, None::<&str>)?;
    let accent_submenu = Submenu::with_items(
        app,
        "Цвет оформления",
        true,
        &[
            &accent_green,
            &accent_blue,
            &accent_orange,
            &accent_lavender,
            &accent_pink,
            &accent_mono,
            &accent_sep,
            &accent_custom,
        ],
    )?;

    Ok((icon_submenu, accent_submenu))
}

fn handle_tray_appearance_event(app: &AppHandle, state: &PlayerState, id: &str) -> bool {
    if let Some(icon_id) = id.strip_prefix("icon:") {
        if let Some(win) = app.get_webview_window("main") {
            dispatch_js_action(&win, "setIcon", Some(icon_id));
        }
        return true;
    }
    if let Some(accent_id) = id.strip_prefix("accent:") {
        if let Some(win) = app.get_webview_window("main") {
            dispatch_js_action(&win, "setAccent", Some(accent_id));
        }
        return true;
    }
    if id == "icon_custom" {
        show_and_focus_main(app, state);
        if let Some(win) = app.get_webview_window("main") {
            dispatch_js_action(&win, "openCustomIconDialog", None);
        }
        return true;
    }
    if id == "accent_custom" {
        show_and_focus_main(app, state);
        if let Some(win) = app.get_webview_window("main") {
            dispatch_js_action(&win, "openCustomAccentDialog", None);
        }
        return true;
    }
    false
}

fn handle_tray_menu_event(app: &AppHandle, state: &PlayerState, id: &str) {
    match id {
        "open" => show_and_focus_main(app, state),
        "play_pause" => {
            if let Some(win) = app.get_webview_window("main") {
                let playing = state.playback.lock().map(|p| p.playing).unwrap_or(false);
                dispatch_js_action(&win, if playing { "pause" } else { "play" }, None);
            }
        }
        "next" => {
            if let Some(win) = app.get_webview_window("main") {
                dispatch_js_action(&win, "next", None);
            }
        }
        "prev" => {
            if let Some(win) = app.get_webview_window("main") {
                dispatch_js_action(&win, "prev", None);
            }
        }
        "like" => {
            if let Some(win) = app.get_webview_window("main") {
                dispatch_js_action(&win, "toggleLike", None);
            }
        }
        "close_to_tray" => {
            let checked = state
                .tray_items
                .lock()
                .ok()
                .and_then(|g| g.as_ref().and_then(|h| h.close_to_tray.is_checked().ok()))
                .unwrap_or(true);
            if let Ok(mut cfg) = state.config.lock() {
                cfg.close_to_tray = checked;
                cfg.save();
            }
        }
        "discord_rpc" => {
            let checked = state
                .tray_items
                .lock()
                .ok()
                .and_then(|g| g.as_ref().and_then(|h| h.discord_rpc.is_checked().ok()))
                .unwrap_or(true);
            if let Ok(mut cfg) = state.config.lock() {
                cfg.discord_rpc_enabled = checked;
                cfg.save();
            }
            if let Ok(snap) = state.playback.lock() {
                sync_discord_state(state, &snap);
            }
        }
        "open_settings" => {
            open_web_route(app, state, "/settings");
        }
        "server" => {
            show_and_focus_main(app, state);
            if let Some(win) = app.get_webview_window("main") {
                if let Ok(url) = tauri::Url::parse("https://tauri.localhost/index.html") {
                    let _ = win.navigate(url);
                }
            }
        }
        "check_update" => {
            show_and_focus_main(app, state);
            if let Some(win) = app.get_webview_window("main") {
                dispatch_js_action(&win, "checkUpdate", None);
            }
        }
        "reload" => {
            show_and_focus_main(app, state);
            if let Some(win) = app.get_webview_window("main") {
                let _ = win.eval("window.location.reload();");
            }
        }
        "quit" => {
            state.quitting.store(true, Ordering::SeqCst);
            state.discord.clear_async();
            if let Some(win) = app.get_webview_window("main") {
                persist_window_geometry(&win, state);
            }
            app.exit(0);
        }
        _ => {}
    }
}

pub(crate) fn build_tray(app: &AppHandle, state: &Arc<PlayerState>) -> tauri::Result<()> {
    let (close_checked, discord_checked, has_discord_id) = state
        .config
        .lock()
        .map(|c| {
            let has_id = !crate::discord_rpc::sanitize_client_id(&c.discord_client_id).is_empty();
            (c.close_to_tray, c.discord_rpc_enabled && has_id, has_id)
        })
        .unwrap_or((true, false, false));

    let open_item = MenuItem::with_id(app, "open", "Открыть HomeMusic", true, None::<&str>)?;
    let now_playing = MenuItem::with_id(app, "np", "HomeMusic — ничего не играет", false, None::<&str>)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let play_pause = MenuItem::with_id(
        app,
        "play_pause",
        play_pause_label(false, false),
        false,
        None::<&str>,
    )?;
    let next_track = MenuItem::with_id(app, "next", "Следующий трек", false, None::<&str>)?;
    let prev_track = MenuItem::with_id(app, "prev", "Предыдущий трек", false, None::<&str>)?;
    let like_toggle = MenuItem::with_id(app, "like", "Добавить в «Любимое»", false, None::<&str>)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let (icon_submenu, accent_submenu) = build_appearance_submenus(app)?;
    let close_to_tray = CheckMenuItem::with_id(
        app,
        "close_to_tray",
        "Сворачивать в трей при закрытии",
        true,
        close_checked,
        None::<&str>,
    )?;
    let discord_rpc = CheckMenuItem::with_id(
        app,
        "discord_rpc",
        "Статус в Discord (Rich Presence)",
        has_discord_id,
        discord_checked,
        None::<&str>,
    )?;
    let settings_item = MenuItem::with_id(app, "open_settings", "Настройки…", true, None::<&str>)?;
    let change_srv = MenuItem::with_id(app, "server", "Адрес сервера…", true, None::<&str>)?;
    let check_upd = MenuItem::with_id(app, "check_update", "Проверить обновления…", true, None::<&str>)?;
    let reload_item = MenuItem::with_id(app, "reload", "Обновить окно", true, None::<&str>)?;
    let sep3 = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "Выход", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &open_item,
            &now_playing,
            &sep1,
            &play_pause,
            &next_track,
            &prev_track,
            &like_toggle,
            &sep2,
            &icon_submenu,
            &accent_submenu,
            &close_to_tray,
            &discord_rpc,
            &settings_item,
            &change_srv,
            &check_upd,
            &reload_item,
            &sep3,
            &quit_item,
        ],
    )?;

    if let Ok(mut guard) = state.tray_items.lock() {
        *guard = Some(TrayHandles {
            now_playing,
            play_pause,
            next_track,
            prev_track,
            like_toggle,
            close_to_tray,
            discord_rpc,
        });
    }

    let state_for_menu = Arc::clone(state);
    let state_for_click = Arc::clone(state);
    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .tooltip("HomeMusic")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| {
            if handle_tray_appearance_event(app, &state_for_menu, event.id.as_ref()) {
                return;
            }
            handle_tray_menu_event(app, &state_for_menu, event.id.as_ref());
        })
        .on_tray_icon_event(move |tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_and_focus_main(tray.app_handle(), &state_for_click);
            }
        });

    if let Some(icon) = app_icon::load_saved_tray_icon().or_else(|| {
        let def = app.default_window_icon().cloned()?;
        app_icon::cache_fallback_tray_icon(&def);
        Some(def)
    }) {
        builder = builder.icon(icon);
    }
    builder.build(app)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::play_pause_label;

    #[test]
    fn play_pause_label_reflects_track_and_playback_state() {
        assert_eq!(play_pause_label(false, false), "Воспроизвести");
        assert_eq!(play_pause_label(false, true), "Продолжить");
        assert_eq!(play_pause_label(true, true), "Пауза");
        assert_eq!(play_pause_label(true, false), "Пауза");
    }
}
