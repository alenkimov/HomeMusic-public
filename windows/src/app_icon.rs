use std::ffi::{c_void, OsStr};
use std::fs;
use std::mem::size_of;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::ptr::null_mut;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Manager, WebviewWindow};
use windows::core::{Interface, BOOL, PCWSTR};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateBitmap, CreateDIBSection, DeleteObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB,
    DIB_RGB_COLORS, HDC,
};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, IPersistFile, CLSCTX_INPROC_SERVER,
    COINIT_APARTMENTTHREADED, STGM_READWRITE,
};
use windows::Win32::UI::Shell::{
    IShellLinkW, SHChangeNotify, ShellLink, SHCNE_ASSOCCHANGED, SHCNF_IDLIST,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateIconIndirect, DestroyIcon, GetSystemMetrics, LoadImageW, SendMessageW, HICON, ICONINFO,
    ICON_BIG, ICON_SMALL, IMAGE_ICON, LR_LOADFROMFILE, SM_CXICON, SM_CXSMICON, SM_CYICON,
    SM_CYSMICON, WM_SETICON,
};

const PNG_MAGIC: &[u8; 8] = b"\x89PNG\r\n\x1a\n";
const MAX_ICON_PNG_BYTES: usize = 512 * 1024;
const MAX_KEY_LEN: usize = 32;

#[derive(Clone)]
struct CachedRgba {
    width: u32,
    height: u32,
    rgba: Vec<u8>,
}

static ACTIVE_HICONS: Mutex<(isize, isize)> = Mutex::new((0, 0));
static BEAT_HICONS: Mutex<(isize, isize)> = Mutex::new((0, 0));
static BEAT_ACTIVE: AtomicBool = AtomicBool::new(false);
static BEAT_SEQ: AtomicU64 = AtomicU64::new(0);
static CACHED_TRAY_IMAGE: Mutex<Option<CachedRgba>> = Mutex::new(None);
static CACHED_WINDOW_IMAGE: Mutex<Option<CachedRgba>> = Mutex::new(None);
static OUTER_MASK_CACHE: Mutex<Vec<((u8, usize), Arc<[u16]>)>> = Mutex::new(Vec::new());

pub(crate) struct IconFrames<'a> {
    pub png16: Option<&'a str>,
    pub png24: Option<&'a str>,
    pub png32: &'a str,
    pub png48: Option<&'a str>,
    pub png64: &'a str,
    pub png256: &'a str,
}

fn decode_b64_char(b: u8) -> Option<u8> {
    match b {
        b'A'..=b'Z' => Some(b - b'A'),
        b'a'..=b'z' => Some(b - b'a' + 26),
        b'0'..=b'9' => Some(b - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    }
}

pub(crate) fn decode_base64(input: &str) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity((input.len() / 4) * 3);
    let mut chunk = [0u8; 4];
    let mut len = 0usize;
    let mut finished = false;

    for &b in input.as_bytes() {
        if b.is_ascii_whitespace() {
            continue;
        }
        if finished {
            return Err("Некорректные данные после дополнения Base64".to_string());
        }
        chunk[len] = b;
        len += 1;
        if len < 4 {
            continue;
        }
        len = 0;

        let v0 = decode_b64_char(chunk[0])
            .ok_or_else(|| "Недопустимый символ Base64".to_string())?;
        let v1 = decode_b64_char(chunk[1])
            .ok_or_else(|| "Недопустимый символ Base64".to_string())?;

        if chunk[2] == b'=' {
            if chunk[3] != b'=' {
                return Err("Некорректное дополнение Base64".to_string());
            }
            out.push((v0 << 2) | (v1 >> 4));
            finished = true;
        } else if chunk[3] == b'=' {
            let v2 = decode_b64_char(chunk[2])
                .ok_or_else(|| "Недопустимый символ Base64".to_string())?;
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0F) << 4) | (v2 >> 2));
            finished = true;
        } else {
            let v2 = decode_b64_char(chunk[2])
                .ok_or_else(|| "Недопустимый символ Base64".to_string())?;
            let v3 = decode_b64_char(chunk[3])
                .ok_or_else(|| "Недопустимый символ Base64".to_string())?;
            out.push((v0 << 2) | (v1 >> 4));
            out.push(((v1 & 0x0F) << 4) | (v2 >> 2));
            out.push(((v2 & 0x03) << 6) | v3);
        }

        if out.len() > MAX_ICON_PNG_BYTES {
            return Err("Размер декодированных данных превышает 512 КБ".to_string());
        }
    }

    if len != 0 {
        return Err("Некорректная длина Base64".to_string());
    }

    Ok(out)
}

pub(crate) fn decode_png_base64(input: &str) -> Result<Vec<u8>, String> {
    let bytes = decode_base64(input)?;
    if bytes.len() > MAX_ICON_PNG_BYTES {
        return Err("Размер PNG-иконки превышает 512 КБ".to_string());
    }
    if !bytes.starts_with(PNG_MAGIC) {
        return Err("Некорректный заголовок PNG".to_string());
    }
    Ok(bytes)
}

pub(crate) fn pack_png_ico(frames: &[(u8, &[u8])]) -> Vec<u8> {
    let count = u16::try_from(frames.len()).unwrap_or(u16::MAX);
    let count_usize = usize::from(count);
    let header_bytes = 6usize + count_usize * 16usize;
    let payload_bytes: usize = frames.iter().take(count_usize).map(|(_, p)| p.len()).sum();

    let mut ico = Vec::with_capacity(header_bytes + payload_bytes);
    ico.extend_from_slice(&[0, 0, 1, 0]);
    ico.extend_from_slice(&count.to_le_bytes());

    let mut offset = u32::try_from(header_bytes).unwrap_or(u32::MAX);
    for &(size_byte, png) in frames.iter().take(count_usize) {
        let len_u32 = u32::try_from(png.len()).unwrap_or(u32::MAX);
        ico.extend_from_slice(&[size_byte, size_byte, 0, 0, 1, 0, 32, 0]);
        ico.extend_from_slice(&len_u32.to_le_bytes());
        ico.extend_from_slice(&offset.to_le_bytes());
        offset = offset.saturating_add(len_u32);
    }

    for &(_, png) in frames.iter().take(count_usize) {
        ico.extend_from_slice(png);
    }

    ico
}

pub(crate) fn app_data_dir() -> Option<PathBuf> {
    std::env::var_os("APPDATA")
        .or_else(|| std::env::var_os("LOCALAPPDATA"))
        .map(|b| PathBuf::from(b).join("HomeMusic"))
}

fn sanitize_icon_key(raw: &str) -> String {
    let cleaned: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-')
        .take(MAX_KEY_LEN)
        .collect();
    if cleaned.is_empty() {
        "custom".to_string()
    } else {
        cleaned
    }
}

fn load_saved_image(file_name: &str) -> Option<tauri::image::Image<'static>> {
    let path = app_data_dir()?.join(file_name);
    let bytes = fs::read(path).ok()?;
    tauri::image::Image::from_bytes(&bytes)
        .ok()
        .map(|img| img.to_owned())
}

fn cache_rgba(slot: &Mutex<Option<CachedRgba>>, img: &tauri::image::Image<'_>) {
    if let Ok(mut guard) = slot.lock() {
        *guard = Some(CachedRgba {
            width: img.width(),
            height: img.height(),
            rgba: img.rgba().to_vec(),
        });
    }
}

pub(crate) fn cache_fallback_tray_icon(img: &tauri::image::Image<'_>) {
    if let Ok(guard) = CACHED_TRAY_IMAGE.lock() {
        if guard.is_some() {
            return;
        }
    }
    cache_rgba(&CACHED_TRAY_IMAGE, img);
}

pub(crate) fn cache_fallback_window_icon(img: &tauri::image::Image<'_>) {
    if let Ok(guard) = CACHED_WINDOW_IMAGE.lock() {
        if guard.is_some() {
            return;
        }
    }
    cache_rgba(&CACHED_WINDOW_IMAGE, img);
}

pub(crate) fn load_saved_tray_icon() -> Option<tauri::image::Image<'static>> {
    let img = load_saved_image("active-tray.png")?;
    cache_rgba(&CACHED_TRAY_IMAGE, &img);
    Some(img)
}

pub(crate) fn load_saved_window_icon() -> Option<tauri::image::Image<'static>> {
    let img = load_saved_image("active-window.png")?;
    cache_rgba(&CACHED_WINDOW_IMAGE, &img);
    Some(img)
}

fn select_tray_png<'a>(
    cx_sm: i32,
    png16: Option<&'a [u8]>,
    png24: Option<&'a [u8]>,
    png32: &'a [u8],
    png48: Option<&'a [u8]>,
) -> &'a [u8] {
    if cx_sm <= 18 {
        if let Some(p) = png16 {
            return p;
        }
    } else if cx_sm <= 26 {
        if let Some(p) = png24 {
            return p;
        }
    } else if cx_sm > 36 {
        if let Some(p) = png48 {
            return p;
        }
    }
    png32
}

fn write_persisted_icons(
    safe_key: &str,
    tray_png: &[u8],
    png256: &[u8],
    ico_bytes: &[u8],
) -> Result<PathBuf, String> {
    let dir = app_data_dir().ok_or_else(|| "Не найдена папка AppData".to_string())?;
    fs::create_dir_all(&dir).map_err(|e| format!("Не удалось создать папку данных: {e}"))?;

    fs::write(dir.join("active-tray.png"), tray_png)
        .map_err(|e| format!("Не удалось сохранить active-tray.png: {e}"))?;
    fs::write(dir.join("active-window.png"), png256)
        .map_err(|e| format!("Не удалось сохранить active-window.png: {e}"))?;
    fs::write(dir.join("active-app.ico"), ico_bytes)
        .map_err(|e| format!("Не удалось сохранить active-app.ico: {e}"))?;

    let icons_dir = dir.join("icons");
    fs::create_dir_all(&icons_dir)
        .map_err(|e| format!("Не удалось создать папку icons: {e}"))?;

    let target_name = format!("hm-{safe_key}.ico");
    let ico_path = icons_dir.join(&target_name);
    fs::write(&ico_path, ico_bytes)
        .map_err(|e| format!("Не удалось сохранить файл иконки: {e}"))?;

    if let Ok(entries) = fs::read_dir(&icons_dir) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            let Some(name_str) = name.to_str() else {
                continue;
            };
            if name_str.starts_with("hm-") && name_str.ends_with(".ico") && name_str != target_name {
                let _ = fs::remove_file(entry.path());
            }
        }
    }

    Ok(ico_path)
}

fn to_wide_null(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain(std::iter::once(0)).collect()
}

fn load_ico_hicon(ico_wide: &[u16], cx: i32, cy: i32) -> Option<HICON> {
    let handle = unsafe {
        LoadImageW(
            None,
            PCWSTR(ico_wide.as_ptr()),
            IMAGE_ICON,
            cx,
            cy,
            LR_LOADFROMFILE,
        )
    }
    .ok()?;
    let hicon = HICON(handle.0);
    if hicon.is_invalid() {
        None
    } else {
        Some(hicon)
    }
}

fn apply_native_win32_hicons(win: &WebviewWindow, ico_path: &Path) {
    if !ico_path.is_file() {
        return;
    }
    let Ok(raw_hwnd) = win.hwnd() else {
        return;
    };
    let hwnd = HWND(raw_hwnd.0);
    let ico_wide = to_wide_null(ico_path.as_os_str());

    let cx_big = unsafe { GetSystemMetrics(SM_CXICON) }.max(32);
    let cy_big = unsafe { GetSystemMetrics(SM_CYICON) }.max(32);
    let cx_sm = unsafe { GetSystemMetrics(SM_CXSMICON) }.max(16);
    let cy_sm = unsafe { GetSystemMetrics(SM_CYSMICON) }.max(16);

    let big = load_ico_hicon(&ico_wide, cx_big, cy_big);
    let sm = load_ico_hicon(&ico_wide, cx_sm, cy_sm);

    if let Some(h_big) = big {
        unsafe {
            SendMessageW(
                hwnd,
                WM_SETICON,
                Some(WPARAM(ICON_BIG as usize)),
                Some(LPARAM(h_big.0 as isize)),
            );
        }
    }
    if let Some(h_sm) = sm {
        unsafe {
            SendMessageW(
                hwnd,
                WM_SETICON,
                Some(WPARAM(ICON_SMALL as usize)),
                Some(LPARAM(h_sm.0 as isize)),
            );
        }
    }

    let mut old_handles = Vec::with_capacity(2);
    if let Ok(mut guard) = ACTIVE_HICONS.lock() {
        if let Some(h_big) = big {
            let new_raw = h_big.0 as isize;
            if guard.0 != 0 && guard.0 != new_raw {
                old_handles.push(guard.0);
            }
            guard.0 = new_raw;
        }
        if let Some(h_sm) = sm {
            let new_raw = h_sm.0 as isize;
            if guard.1 != 0 && guard.1 != new_raw {
                old_handles.push(guard.1);
            }
            guard.1 = new_raw;
        }
    }
    for prev in old_handles {
        unsafe {
            let _ = DestroyIcon(HICON(prev as *mut _));
        }
    }
}

pub(crate) fn restore_saved_win32_hicons(win: &WebviewWindow) {
    let Some(dir) = app_data_dir() else {
        return;
    };
    let ico_path = dir.join("active-app.ico");
    apply_native_win32_hicons(win, &ico_path);
}

struct ComApartmentGuard {
    should_uninit: bool,
}

impl ComApartmentGuard {
    fn init() -> Self {
        let hr = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
        Self {
            should_uninit: hr.is_ok(),
        }
    }
}

impl Drop for ComApartmentGuard {
    fn drop(&mut self) {
        if self.should_uninit {
            unsafe {
                CoUninitialize();
            }
        }
    }
}

fn shortcut_candidates() -> Vec<PathBuf> {
    let mut paths = Vec::new();
    if let Some(appdata) = std::env::var_os("APPDATA").map(PathBuf::from) {
        let programs = appdata.join("Microsoft\\Windows\\Start Menu\\Programs");
        paths.push(programs.join("HomeMusic.lnk"));
        paths.push(programs.join("HomeMusic\\HomeMusic.lnk"));
        paths.push(
            appdata
                .join("Microsoft\\Internet Explorer\\Quick Launch\\User Pinned\\TaskBar\\HomeMusic.lnk"),
        );
    }
    if let Some(profile) = std::env::var_os("USERPROFILE").map(PathBuf::from) {
        paths.push(profile.join("Desktop\\HomeMusic.lnk"));
    }
    paths
}

fn update_shortcut_icon(lnk_path: &Path, ico_wide: &[u16]) {
    let is_homemusic_lnk = lnk_path
        .file_name()
        .and_then(|n| n.to_str())
        .is_some_and(|n| n.eq_ignore_ascii_case("HomeMusic.lnk"));
    if !is_homemusic_lnk || !lnk_path.is_file() {
        return;
    }

    let Ok(link) =
        (unsafe { CoCreateInstance::<_, IShellLinkW>(&ShellLink, None, CLSCTX_INPROC_SERVER) })
    else {
        return;
    };
    let Ok(persist) = link.cast::<IPersistFile>() else {
        return;
    };

    let lnk_wide = to_wide_null(lnk_path.as_os_str());
    if unsafe { persist.Load(PCWSTR(lnk_wide.as_ptr()), STGM_READWRITE) }.is_err() {
        return;
    }
    if unsafe { link.SetIconLocation(PCWSTR(ico_wide.as_ptr()), 0) }.is_err() {
        return;
    }
    let _ = unsafe { persist.Save(PCWSTR::null(), true) };
}

fn refresh_shortcuts(ico_path: &Path) {
    let _com = ComApartmentGuard::init();
    let ico_wide = to_wide_null(ico_path.as_os_str());
    for lnk in shortcut_candidates() {
        update_shortcut_icon(&lnk, &ico_wide);
    }
    notify_shell_icon_refresh_once();
}

pub(crate) fn notify_shell_icon_refresh_once() {
    unsafe {
        SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None);
    }
}

fn build_ico_frames<'a>(
    png16: Option<&'a [u8]>,
    png24: Option<&'a [u8]>,
    png32: &'a [u8],
    png48: Option<&'a [u8]>,
    png64: &'a [u8],
    png256: &'a [u8],
) -> Vec<(u8, &'a [u8])> {
    let mut frames = Vec::with_capacity(6);
    if let Some(p) = png16 {
        frames.push((16, p));
    }
    if let Some(p) = png24 {
        frames.push((24, p));
    }
    frames.push((32, png32));
    if let Some(p) = png48 {
        frames.push((48, p));
    }
    frames.push((64, png64));
    frames.push((0, png256));
    frames
}

pub(crate) fn apply_app_icon(
    app: &AppHandle,
    key: Option<&str>,
    frames: IconFrames<'_>,
) -> Result<(), String> {
    let png16 = frames.png16.map(decode_png_base64).transpose()?;
    let png24 = frames.png24.map(decode_png_base64).transpose()?;
    let png32 = decode_png_base64(frames.png32)?;
    let png48 = frames.png48.map(decode_png_base64).transpose()?;
    let png64 = decode_png_base64(frames.png64)?;
    let png256 = decode_png_base64(frames.png256)?;

    let cx_sm = unsafe { GetSystemMetrics(SM_CXSMICON) };
    let tray_bytes = select_tray_png(
        cx_sm,
        png16.as_deref(),
        png24.as_deref(),
        &png32,
        png48.as_deref(),
    );

    let tray_img = tauri::image::Image::from_bytes(tray_bytes)
        .map_err(|e| format!("Не удалось загрузить иконку трея: {e}"))?
        .to_owned();
    let win_img = tauri::image::Image::from_bytes(&png256)
        .map_err(|e| format!("Не удалось загрузить иконку окна: {e}"))?
        .to_owned();
    cache_rgba(&CACHED_TRAY_IMAGE, &tray_img);
    cache_rgba(&CACHED_WINDOW_IMAGE, &win_img);

    let safe_key = sanitize_icon_key(key.unwrap_or("custom"));
    let ico_frames = build_ico_frames(
        png16.as_deref(),
        png24.as_deref(),
        &png32,
        png48.as_deref(),
        &png64,
        &png256,
    );
    let ico_bytes = pack_png_ico(&ico_frames);
    let ico_path = write_persisted_icons(&safe_key, tray_bytes, &png256, &ico_bytes)?;

    let ico_for_main = ico_path.clone();
    let app_main = app.clone();
    let _ = app.run_on_main_thread(move || {
        BEAT_SEQ.fetch_add(1, Ordering::AcqRel);
        BEAT_ACTIVE.store(false, Ordering::Release);
        if let Some(tray) = app_main.tray_by_id(crate::TRAY_ID) {
            let _ = tray.set_icon(Some(tray_img));
        }
        if let Some(win) = app_main.get_webview_window("main") {
            let _ = win.set_icon(win_img);
            apply_native_win32_hicons(&win, &ico_for_main);
        }
        destroy_beat_hicons();
    });

    std::thread::spawn(move || {
        refresh_shortcuts(&ico_path);
    });

    Ok(())
}

const KIND_PLECTRUM: u8 = 0;
const KIND_SPIRIT: u8 = 1;

fn parse_hex_rgb(raw: Option<&str>) -> (u8, u8, u8) {
    let default = (66, 214, 117);
    let Some(s) = raw.map(str::trim) else {
        return default;
    };
    let hex = s.strip_prefix('#').unwrap_or(s);
    if hex.len() == 6 {
        let r = u8::from_str_radix(&hex[0..2], 16);
        let g = u8::from_str_radix(&hex[2..4], 16);
        let b = u8::from_str_radix(&hex[4..6], 16);
        if let (Ok(r), Ok(g), Ok(b)) = (r, g, b) {
            return (r, g, b);
        }
    } else if hex.len() == 3 {
        let r = u8::from_str_radix(&hex[0..1], 16);
        let g = u8::from_str_radix(&hex[1..2], 16);
        let b = u8::from_str_radix(&hex[2..3], 16);
        if let (Ok(r), Ok(g), Ok(b)) = (r, g, b) {
            return (r * 17, g * 17, b * 17);
        }
    }
    default
}

fn linearize_srgb(channel: u8) -> f32 {
    let c = (channel as f32) / 255.0;
    if c <= 0.04045 {
        c / 12.92
    } else {
        ((c + 0.055) / 1.055).powf(2.4)
    }
}

fn cutout_color(accent: (u8, u8, u8)) -> (u8, u8, u8) {
    let lum = 0.2126 * linearize_srgb(accent.0)
        + 0.7152 * linearize_srgb(accent.1)
        + 0.0722 * linearize_srgb(accent.2);
    if lum < 0.04 {
        (242, 242, 242)
    } else {
        (18, 18, 20)
    }
}

fn push_cubic(
    out: &mut Vec<(f32, f32)>,
    p0: (f32, f32),
    p1: (f32, f32),
    p2: (f32, f32),
    p3: (f32, f32),
    steps: usize,
) {
    for i in 1..=steps {
        let t = (i as f32) / (steps as f32);
        let u = 1.0 - t;
        let u2 = u * u;
        let t2 = t * t;
        let x = u2 * u * p0.0 + 3.0 * u2 * t * p1.0 + 3.0 * u * t2 * p2.0 + t2 * t * p3.0;
        let y = u2 * u * p0.1 + 3.0 * u2 * t * p1.1 + 3.0 * u * t2 * p2.1 + t2 * t * p3.1;
        out.push((x, y));
    }
}

fn push_quad(
    out: &mut Vec<(f32, f32)>,
    p0: (f32, f32),
    p1: (f32, f32),
    p2: (f32, f32),
    steps: usize,
) {
    for i in 1..=steps {
        let t = (i as f32) / (steps as f32);
        let u = 1.0 - t;
        let x = u * u * p0.0 + 2.0 * u * t * p1.0 + t * t * p2.0;
        let y = u * u * p0.1 + 2.0 * u * t * p1.1 + t * t * p2.1;
        out.push((x, y));
    }
}

fn push_circle_arc(
    out: &mut Vec<(f32, f32)>,
    p1: (f32, f32),
    p2: (f32, f32),
    r: f32,
    large_arc: bool,
    sweep: bool,
    steps: usize,
) {
    let dx = (p2.0 - p1.0) * 0.5;
    let dy = (p2.1 - p1.1) * 0.5;
    let d2 = dx * dx + dy * dy;
    if d2 <= 1e-6 {
        out.push(p2);
        return;
    }
    let d = d2.sqrt();
    let rad = r.max(d);
    let h = (rad * rad - d2).max(0.0).sqrt();
    let sign = if large_arc != sweep { 1.0 } else { -1.0 };
    let cx = (p1.0 + p2.0) * 0.5 + sign * h * (-dy / d);
    let cy = (p1.1 + p2.1) * 0.5 + sign * h * (dx / d);

    let a1 = (p1.1 - cy).atan2(p1.0 - cx);
    let a2 = (p2.1 - cy).atan2(p2.0 - cx);
    let mut da = a2 - a1;
    let tau = std::f32::consts::TAU;
    if sweep && da < 0.0 {
        da += tau;
    } else if !sweep && da > 0.0 {
        da -= tau;
    }

    for i in 1..=steps {
        let ang = a1 + da * ((i as f32) / (steps as f32));
        out.push((cx + rad * ang.cos(), cy + rad * ang.sin()));
    }
}

fn build_plectrum_polygon() -> Vec<(f32, f32)> {
    let mut pts = Vec::with_capacity(64);
    push_cubic(&mut pts, (240.0, 128.0), (240.0, 154.0), (168.0, 224.0), (98.0, 224.0), 16);
    push_cubic(&mut pts, (98.0, 224.0), (50.0, 224.0), (28.0, 186.0), (28.0, 128.0), 16);
    push_cubic(&mut pts, (28.0, 128.0), (28.0, 70.0), (50.0, 32.0), (98.0, 32.0), 16);
    push_cubic(&mut pts, (98.0, 32.0), (168.0, 32.0), (240.0, 102.0), (240.0, 128.0), 16);
    pts
}

fn build_spirit_polygon() -> Vec<(f32, f32)> {
    let mut pts = Vec::with_capacity(72);
    pts.push((26.0, 138.0));
    pts.push((26.0, 58.0));
    push_circle_arc(&mut pts, (26.0, 58.0), (60.0, 44.0), 20.0, false, true, 12);
    pts.push((92.0, 76.0));
    push_quad(&mut pts, (92.0, 76.0), (128.0, 86.0), (164.0, 76.0), 10);
    pts.push((196.0, 44.0));
    push_circle_arc(&mut pts, (196.0, 44.0), (230.0, 58.0), 20.0, false, true, 12);
    pts.push((230.0, 138.0));
    push_cubic(&mut pts, (230.0, 138.0), (230.0, 198.0), (188.0, 228.0), (128.0, 228.0), 16);
    push_cubic(&mut pts, (128.0, 228.0), (68.0, 228.0), (26.0, 198.0), (26.0, 138.0), 16);
    pts
}

fn point_in_polygon(x: f32, y: f32, poly: &[(f32, f32)]) -> bool {
    let n = poly.len();
    if n < 3 {
        return false;
    }
    let mut inside = false;
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi) = poly[i];
        let (xj, yj) = poly[j];
        if ((yi > y) != (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi) {
            inside = !inside;
        }
        j = i;
    }
    inside
}

fn icon_to_path_coords(kind: u8, u: f32, v: f32) -> (f32, f32) {
    if kind == KIND_SPIRIT {
        ((u - 128.0) / 1.12 + 128.0, (v - 128.0) / 1.12 + 134.0)
    } else {
        ((u - 128.0) / 1.09 + 134.0, (v - 128.0) / 1.09 + 128.0)
    }
}

fn get_outer_mask(kind: u8, size: usize) -> Arc<[u16]> {
    if let Ok(guard) = OUTER_MASK_CACHE.lock() {
        if let Some((_, mask)) = guard.iter().find(|(k, _)| *k == (kind, size)) {
            return Arc::clone(mask);
        }
    }

    let poly = if kind == KIND_SPIRIT {
        build_spirit_polygon()
    } else {
        build_plectrum_polygon()
    };
    let inv_size = 256.0 / (size.max(1) as f32);
    let mut masks = vec![0u16; size * size];
    for py in 0..size {
        for px in 0..size {
            let mut m = 0u16;
            for sy in 0..4usize {
                let v = ((py as f32) + ((sy as f32) + 0.5) * 0.25) * inv_size;
                for sx in 0..4usize {
                    let u = ((px as f32) + ((sx as f32) + 0.5) * 0.25) * inv_size;
                    let (x, y) = icon_to_path_coords(kind, u, v);
                    if point_in_polygon(x, y, &poly) {
                        m |= 1u16 << (sy * 4 + sx);
                    }
                }
            }
            masks[py * size + px] = m;
        }
    }

    let arc: Arc<[u16]> = Arc::from(masks);
    if let Ok(mut guard) = OUTER_MASK_CACHE.lock() {
        if !guard.iter().any(|(k, _)| *k == (kind, size)) {
            guard.push(((kind, size), Arc::clone(&arc)));
        }
    }
    arc
}

#[inline]
fn blend_subpixel_counts(
    accent: (u8, u8, u8),
    cutout: (u8, u8, u8),
    total: u32,
    cutout_hits: u32,
) -> [u8; 4] {
    if total == 0 {
        return [0, 0, 0, 0];
    }
    let accent_hits = total - cutout_hits;
    let half = total / 2;
    let r = ((accent_hits * (accent.0 as u32) + cutout_hits * (cutout.0 as u32) + half) / total) as u8;
    let g = ((accent_hits * (accent.1 as u32) + cutout_hits * (cutout.1 as u32) + half) / total) as u8;
    let b = ((accent_hits * (accent.2 as u32) + cutout_hits * (cutout.2 as u32) + half) / total) as u8;
    let a = ((total * 255 + 8) / 16).min(255) as u8;
    [r, g, b, a]
}

#[inline]
fn in_capsule(x: f32, y: f32, cx: f32, y1: f32, y2: f32, r2: f32) -> bool {
    let dx = x - cx;
    let dy = y.clamp(y1, y2) - y;
    dx * dx + dy * dy <= r2
}

pub(crate) fn render_beat_plectrum_rgba(
    size: usize,
    accent: (u8, u8, u8),
    bass: f32,
    mid: f32,
) -> Vec<u8> {
    if size == 0 {
        return Vec::new();
    }
    let mask_buf = get_outer_mask(KIND_PLECTRUM, size);
    let cutout = cutout_color(accent);
    let half_l = 18.0 + bass.clamp(0.0, 1.0) * 42.0;
    let half_r = 8.0 + mid.clamp(0.0, 1.0) * 28.0;
    let (ly1, ly2) = (128.0 - half_l, 128.0 + half_l);
    let (ry1, ry2) = (128.0 - half_r, 128.0 + half_r);
    let r = 14.0f32;
    let r2 = r * r;
    let inv_size = 256.0 / (size as f32);
    let mut out = vec![0u8; size * size * 4];

    for py in 0..size {
        let (x_junk, y_top) = icon_to_path_coords(KIND_PLECTRUM, 0.0, (py as f32) * inv_size);
        let (_, y_bot) = icon_to_path_coords(KIND_PLECTRUM, 0.0, ((py + 1) as f32) * inv_size);
        let _ = x_junk;
        let row_hits_l = y_bot >= ly1 - r && y_top <= ly2 + r;
        let row_hits_r = y_bot >= ry1 - r && y_top <= ry2 + r;

        for px in 0..size {
            let m = mask_buf[py * size + px];
            let idx = (py * size + px) * 4;
            if m == 0 {
                continue;
            }
            let (x_left, _) = icon_to_path_coords(KIND_PLECTRUM, (px as f32) * inv_size, 0.0);
            let (x_right, _) = icon_to_path_coords(KIND_PLECTRUM, ((px + 1) as f32) * inv_size, 0.0);
            let may_hit_l = row_hits_l && x_right >= 88.0 - r && x_left <= 88.0 + r;
            let may_hit_r = row_hits_r && x_right >= 140.0 - r && x_left <= 140.0 + r;

            if m == 0xFFFF && !may_hit_l && !may_hit_r {
                out[idx..idx + 4].copy_from_slice(&[accent.0, accent.1, accent.2, 255]);
                continue;
            }

            let mut cutout_hits = 0u32;
            if may_hit_l || may_hit_r {
                for sy in 0..4usize {
                    let v = ((py as f32) + ((sy as f32) + 0.5) * 0.25) * inv_size;
                    for sx in 0..4usize {
                        if (m & (1u16 << (sy * 4 + sx))) == 0 {
                            continue;
                        }
                        let u = ((px as f32) + ((sx as f32) + 0.5) * 0.25) * inv_size;
                        let (x, y) = icon_to_path_coords(KIND_PLECTRUM, u, v);
                        if (may_hit_l && in_capsule(x, y, 88.0, ly1, ly2, r2))
                            || (may_hit_r && in_capsule(x, y, 140.0, ry1, ry2, r2))
                        {
                            cutout_hits += 1;
                        }
                    }
                }
            }

            let rgba = blend_subpixel_counts(accent, cutout, m.count_ones(), cutout_hits);
            out[idx..idx + 4].copy_from_slice(&rgba);
        }
    }
    out
}

pub(crate) fn render_beat_spirit_rgba(
    size: usize,
    accent: (u8, u8, u8),
    bass: f32,
    mid: f32,
) -> Vec<u8> {
    if size == 0 {
        return Vec::new();
    }
    let mask_buf = get_outer_mask(KIND_SPIRIT, size);
    let cutout = cutout_color(accent);
    let rl = 22.0 + bass.clamp(0.0, 1.0) * 6.0;
    let rr = 22.0 + mid.clamp(0.0, 1.0) * 6.0;
    let (rl2, rr2) = (rl * rl, rr * rr);
    let max_r = rl.max(rr);
    let inv_size = 256.0 / (size as f32);
    let mut out = vec![0u8; size * size * 4];

    for py in 0..size {
        let (_, y_top) = icon_to_path_coords(KIND_SPIRIT, 0.0, (py as f32) * inv_size);
        let (_, y_bot) = icon_to_path_coords(KIND_SPIRIT, 0.0, ((py + 1) as f32) * inv_size);
        let row_hits_eyes = y_bot >= 144.0 - max_r && y_top <= 144.0 + max_r;

        for px in 0..size {
            let m = mask_buf[py * size + px];
            let idx = (py * size + px) * 4;
            if m == 0 {
                continue;
            }
            let (x_left, _) = icon_to_path_coords(KIND_SPIRIT, (px as f32) * inv_size, 0.0);
            let (x_right, _) = icon_to_path_coords(KIND_SPIRIT, ((px + 1) as f32) * inv_size, 0.0);
            let may_hit_l = row_hits_eyes && x_right >= 86.0 - rl && x_left <= 86.0 + rl;
            let may_hit_r = row_hits_eyes && x_right >= 170.0 - rr && x_left <= 170.0 + rr;

            if m == 0xFFFF && !may_hit_l && !may_hit_r {
                out[idx..idx + 4].copy_from_slice(&[accent.0, accent.1, accent.2, 255]);
                continue;
            }

            let mut cutout_hits = 0u32;
            if may_hit_l || may_hit_r {
                for sy in 0..4usize {
                    let v = ((py as f32) + ((sy as f32) + 0.5) * 0.25) * inv_size;
                    for sx in 0..4usize {
                        if (m & (1u16 << (sy * 4 + sx))) == 0 {
                            continue;
                        }
                        let u = ((px as f32) + ((sx as f32) + 0.5) * 0.25) * inv_size;
                        let (x, y) = icon_to_path_coords(KIND_SPIRIT, u, v);
                        let dy = y - 144.0;
                        let dyl2 = dy * dy;
                        if (may_hit_l && (x - 86.0) * (x - 86.0) + dyl2 <= rl2)
                            || (may_hit_r && (x - 170.0) * (x - 170.0) + dyl2 <= rr2)
                        {
                            cutout_hits += 1;
                        }
                    }
                }
            }

            let rgba = blend_subpixel_counts(accent, cutout, m.count_ones(), cutout_hits);
            out[idx..idx + 4].copy_from_slice(&rgba);
        }
    }
    out
}

#[inline]
fn in_diag_capsule(x: f32, y: f32, cx: f32, cy: f32, half_len: f32, r2: f32) -> bool {
    let s = std::f32::consts::FRAC_1_SQRT_2;
    let px = x - cx;
    let py = y - cy;
    let proj = ((px - py) * s).clamp(-half_len, half_len);
    let dx = px - proj * s;
    let dy = py + proj * s;
    dx * dx + dy * dy <= r2
}

pub(crate) fn render_beat_crystal_rgba(
    size: usize,
    accent: (u8, u8, u8),
    bass: f32,
    mid: f32,
) -> Vec<u8> {
    if size == 0 {
        return Vec::new();
    }
    let b = bass.clamp(0.0, 1.0);
    let m = mid.clamp(0.0, 1.0);
    let t = (b.max(m) * 1.15).clamp(0.0, 1.0);
    let r = 19.0 + t * 2.0;
    let r2 = r * r;

    let cx1 = 66.0 + t * 18.16;
    let cy1 = 128.0 - t * 43.84;
    let cx3 = 190.0 - t * 18.16;
    let cy3 = 128.0 + t * 43.84;
    let h1 = m * 31.11 * std::f32::consts::SQRT_2;
    let h2 = b * 62.22 * std::f32::consts::SQRT_2;

    let inv_size = 256.0 / (size as f32);
    let mut out = vec![0u8; size * size * 4];

    for py in 0..size {
        for px in 0..size {
            let mut hits = 0u32;
            for sy in 0..4usize {
                let v = ((py as f32) + ((sy as f32) + 0.5) * 0.25) * inv_size;
                let y = (v - 128.0) / 1.08 + 128.0;
                for sx in 0..4usize {
                    let u = ((px as f32) + ((sx as f32) + 0.5) * 0.25) * inv_size;
                    let x = (u - 128.0) / 1.08 + 128.0;
                    if in_diag_capsule(x, y, cx1, cy1, h1, r2)
                        || in_diag_capsule(x, y, 128.0, 128.0, h2, r2)
                        || in_diag_capsule(x, y, cx3, cy3, h1, r2)
                    {
                        hits += 1;
                    }
                }
            }
            if hits > 0 {
                let idx = (py * size + px) * 4;
                let a = ((hits * 255 + 8) / 16).min(255) as u8;
                out[idx..idx + 4].copy_from_slice(&[accent.0, accent.1, accent.2, a]);
            }
        }
    }
    out
}

fn render_beat_cached_pulse_rgba(size: usize, bass: f32, mid: f32) -> Option<Vec<u8>> {
    if size == 0 {
        return None;
    }
    let cached = CACHED_WINDOW_IMAGE
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .or_else(|| CACHED_TRAY_IMAGE.lock().ok().and_then(|g| g.clone()))?;
    if cached.width == 0 || cached.height == 0 {
        return None;
    }

    let sw = cached.width as usize;
    let sh = cached.height as usize;
    let scale = 1.0 + bass.clamp(0.0, 1.0) * 0.08;
    let gain = 1.0 + mid.clamp(0.0, 1.0) * 0.14;
    let mut out = vec![0u8; size * size * 4];

    for py in 0..size {
        let ny = (((py as f32) + 0.5) / (size as f32) - 0.5) / scale + 0.5;
        if !(0.0..=1.0).contains(&ny) {
            continue;
        }
        let fy = ny * ((sh - 1) as f32);
        let y0 = (fy.floor() as usize).min(sh - 1);
        let y1 = (y0 + 1).min(sh - 1);
        let ty = fy - (y0 as f32);

        for px in 0..size {
            let nx = (((px as f32) + 0.5) / (size as f32) - 0.5) / scale + 0.5;
            if !(0.0..=1.0).contains(&nx) {
                continue;
            }
            let fx = nx * ((sw - 1) as f32);
            let x0 = (fx.floor() as usize).min(sw - 1);
            let x1 = (x0 + 1).min(sw - 1);
            let tx = fx - (x0 as f32);

            let p00 = &cached.rgba[(y0 * sw + x0) * 4..][..4];
            let p10 = &cached.rgba[(y0 * sw + x1) * 4..][..4];
            let p01 = &cached.rgba[(y1 * sw + x0) * 4..][..4];
            let p11 = &cached.rgba[(y1 * sw + x1) * 4..][..4];

            let w00 = (1.0 - tx) * (1.0 - ty);
            let w10 = tx * (1.0 - ty);
            let w01 = (1.0 - tx) * ty;
            let w11 = tx * ty;

            let a = (p00[3] as f32) * w00
                + (p10[3] as f32) * w10
                + (p01[3] as f32) * w01
                + (p11[3] as f32) * w11;
            if a <= 0.5 {
                continue;
            }

            let idx = (py * size + px) * 4;
            for ch in 0..3 {
                let c = ((p00[ch] as f32) * (p00[3] as f32) * w00
                    + (p10[ch] as f32) * (p10[3] as f32) * w10
                    + (p01[ch] as f32) * (p01[3] as f32) * w01
                    + (p11[ch] as f32) * (p11[3] as f32) * w11)
                    / a;
                out[idx + ch] = (c * gain).round().clamp(0.0, 255.0) as u8;
            }
            out[idx + 3] = a.round().clamp(0.0, 255.0) as u8;
        }
    }
    Some(out)
}

fn render_beat_frame(
    icon: &str,
    size: usize,
    accent: (u8, u8, u8),
    bass: f32,
    mid: f32,
) -> Vec<u8> {
    match icon {
        "plectrum" => render_beat_plectrum_rgba(size, accent, bass, mid),
        "crystal" => render_beat_crystal_rgba(size, accent, bass, mid),
        "spirit" => render_beat_spirit_rgba(size, accent, bass, mid),
        _ => render_beat_cached_pulse_rgba(size, bass, mid)
            .unwrap_or_else(|| render_beat_plectrum_rgba(size, accent, bass, mid)),
    }
}

fn create_hicon_from_rgba(size: usize, rgba: &[u8]) -> Option<HICON> {
    if size == 0 || rgba.len() != size * size * 4 {
        return None;
    }
    let bmi = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: size as i32,
            biHeight: -(size as i32),
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };

    let mut bits_ptr: *mut c_void = null_mut();
    let hbm_color = unsafe {
        CreateDIBSection(Some(HDC(null_mut())), &bmi, DIB_RGB_COLORS, &mut bits_ptr, None, 0)
    }
    .ok()?;
    if hbm_color.is_invalid() || bits_ptr.is_null() {
        return None;
    }

    let dst = unsafe { std::slice::from_raw_parts_mut(bits_ptr as *mut u8, size * size * 4) };
    for (src_px, dst_px) in rgba.chunks_exact(4).zip(dst.chunks_exact_mut(4)) {
        dst_px[0] = src_px[2];
        dst_px[1] = src_px[1];
        dst_px[2] = src_px[0];
        dst_px[3] = src_px[3];
    }

    let mask_stride = size.div_ceil(16) * 2;
    let mask_bytes = vec![0u8; mask_stride * size];
    let hbm_mask = unsafe {
        CreateBitmap(
            size as i32,
            size as i32,
            1,
            1,
            Some(mask_bytes.as_ptr() as *const c_void),
        )
    };
    if hbm_mask.is_invalid() {
        unsafe {
            let _ = DeleteObject(hbm_color.into());
        }
        return None;
    }

    let info = ICONINFO {
        fIcon: BOOL(1),
        xHotspot: 0,
        yHotspot: 0,
        hbmMask: hbm_mask,
        hbmColor: hbm_color,
    };
    let hicon = unsafe { CreateIconIndirect(&info as *const ICONINFO) }.ok();
    unsafe {
        let _ = DeleteObject(hbm_mask.into());
        let _ = DeleteObject(hbm_color.into());
    }
    hicon.filter(|h| !h.is_invalid())
}

fn destroy_hicon_raw(raw: isize) {
    if raw != 0 {
        unsafe {
            let _ = DestroyIcon(HICON(raw as *mut _));
        }
    }
}

fn destroy_beat_hicons() {
    let (old_big, old_sm) = if let Ok(mut guard) = BEAT_HICONS.lock() {
        let prev = *guard;
        *guard = (0, 0);
        prev
    } else {
        (0, 0)
    };
    destroy_hicon_raw(old_big);
    destroy_hicon_raw(old_sm);
}

fn send_wm_seticon(hwnd: HWND, big: isize, sm: isize) {
    if big != 0 {
        unsafe {
            SendMessageW(
                hwnd,
                WM_SETICON,
                Some(WPARAM(ICON_BIG as usize)),
                Some(LPARAM(big)),
            );
        }
    }
    if sm != 0 {
        unsafe {
            SendMessageW(
                hwnd,
                WM_SETICON,
                Some(WPARAM(ICON_SMALL as usize)),
                Some(LPARAM(sm)),
            );
        }
    }
}

fn restore_static_icons_on_main(app: &AppHandle) {
    if let Some(tray) = app.tray_by_id(crate::TRAY_ID) {
        if let Ok(guard) = CACHED_TRAY_IMAGE.lock() {
            if let Some(cached) = guard.as_ref() {
                let img = tauri::image::Image::new(&cached.rgba, cached.width, cached.height);
                let _ = tray.set_icon(Some(img));
            }
        }
    }

    if let Some(win) = app.get_webview_window("main") {
        let (active_big, active_sm) = ACTIVE_HICONS.lock().map(|g| *g).unwrap_or((0, 0));
        if active_big != 0 && active_sm != 0 {
            if let Ok(raw_hwnd) = win.hwnd() {
                send_wm_seticon(HWND(raw_hwnd.0), active_big, active_sm);
            }
        } else if let Ok(guard) = CACHED_WINDOW_IMAGE.lock() {
            if let Some(cached) = guard.as_ref() {
                let img = tauri::image::Image::new(&cached.rgba, cached.width, cached.height);
                let _ = win.set_icon(img);
            }
        }
    }

    destroy_beat_hicons();
}

pub(crate) fn set_beat_levels(
    app: &AppHandle,
    active: bool,
    bass: f32,
    mid: f32,
    icon: Option<&str>,
    accent: Option<&str>,
) {
    if !active {
        let seq = BEAT_SEQ.fetch_add(1, Ordering::AcqRel).wrapping_add(1);
        if !BEAT_ACTIVE.swap(false, Ordering::AcqRel) {
            return;
        }
        let app_main = app.clone();
        let _ = app.run_on_main_thread(move || {
            if BEAT_SEQ.load(Ordering::Acquire) != seq {
                return;
            }
            restore_static_icons_on_main(&app_main);
        });
        return;
    }

    BEAT_ACTIVE.store(true, Ordering::Release);
    let seq = BEAT_SEQ.fetch_add(1, Ordering::AcqRel).wrapping_add(1);

    let sm_px = (unsafe { GetSystemMetrics(SM_CXSMICON) }).clamp(16, 64) as usize;
    let big_px = (unsafe { GetSystemMetrics(SM_CXICON) }).clamp(32, 64) as usize;
    let tray_px = sm_px;

    let icon_id = icon.unwrap_or("plectrum");
    let accent_rgb = parse_hex_rgb(accent);
    let sm_rgba = render_beat_frame(icon_id, sm_px, accent_rgb, bass, mid);
    let big_rgba = if big_px == sm_px {
        sm_rgba.clone()
    } else {
        render_beat_frame(icon_id, big_px, accent_rgb, bass, mid)
    };
    let tray_rgba = if tray_px == sm_px {
        sm_rgba.clone()
    } else if tray_px == big_px {
        big_rgba.clone()
    } else {
        render_beat_frame(icon_id, tray_px, accent_rgb, bass, mid)
    };

    let app_main = app.clone();
    let _ = app.run_on_main_thread(move || {
        if BEAT_SEQ.load(Ordering::Acquire) != seq {
            return;
        }
        if let Some(tray) = app_main.tray_by_id(crate::TRAY_ID) {
            let img = tauri::image::Image::new(&tray_rgba, tray_px as u32, tray_px as u32);
            let _ = tray.set_icon(Some(img));
        }

        if let Some(win) = app_main.get_webview_window("main") {
            if let Ok(raw_hwnd) = win.hwnd() {
                let new_big = create_hicon_from_rgba(big_px, &big_rgba);
                let new_sm = create_hicon_from_rgba(sm_px, &sm_rgba);
                let big_raw = new_big.map_or(0, |h| h.0 as isize);
                let sm_raw = new_sm.map_or(0, |h| h.0 as isize);
                send_wm_seticon(HWND(raw_hwnd.0), big_raw, sm_raw);

                let (old_big, old_sm) = if let Ok(mut guard) = BEAT_HICONS.lock() {
                    let prev = *guard;
                    if big_raw != 0 {
                        guard.0 = big_raw;
                    }
                    if sm_raw != 0 {
                        guard.1 = sm_raw;
                    }
                    prev
                } else {
                    (0, 0)
                };
                if big_raw != 0 && old_big != big_raw {
                    destroy_hicon_raw(old_big);
                }
                if sm_raw != 0 && old_sm != sm_raw {
                    destroy_hicon_raw(old_sm);
                }
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decode_base64_handles_standard_padding_and_whitespace() {
        assert_eq!(decode_base64("").unwrap(), b"");
        assert_eq!(decode_base64("Zg==").unwrap(), b"f");
        assert_eq!(decode_base64("Zm8=").unwrap(), b"fo");
        assert_eq!(decode_base64("Zm9v").unwrap(), b"foo");
        assert_eq!(decode_base64("SGVs\r\n bG8s\tIFdvcmxkIQ==").unwrap(), b"Hello, World!");
    }

    #[test]
    fn decode_base64_rejects_malformed_input() {
        assert!(decode_base64("abc").is_err());
        assert!(decode_base64("ab=c").is_err());
        assert!(decode_base64("Zg==Zg==").is_err());
        assert!(decode_base64("@@@@").is_err());
    }

    #[test]
    fn decode_png_base64_validates_png_header() {
        // "\x89PNG\r\n\x1a\ntest"
        let valid_b64 = "iVBORw0KGgp0ZXN0";
        let decoded = decode_png_base64(valid_b64).unwrap();
        assert!(decoded.starts_with(PNG_MAGIC));
        assert_eq!(&decoded[8..], b"test");

        // "\x89PNG\r\n\x1a\n!!" (with '=' padding)
        let padded_b64 = "iVBORw0KGgohIQ==";
        let padded = decode_png_base64(padded_b64).unwrap();
        assert!(padded.starts_with(PNG_MAGIC));
        assert_eq!(&padded[8..], b"!!");

        // "Hello!" is valid base64 but not PNG
        assert!(decode_png_base64("SGVsbG8h").is_err());
    }

    #[test]
    fn pack_png_ico_writes_valid_header_and_offsets() {
        let f16 = vec![0u8; 6];
        let f24 = vec![4u8; 8];
        let f32 = vec![1u8; 10];
        let f48 = vec![5u8; 12];
        let f64 = vec![2u8; 20];
        let f256 = vec![3u8; 30];

        let frames = build_ico_frames(
            Some(&f16),
            Some(&f24),
            &f32,
            Some(&f48),
            &f64,
            &f256,
        );
        let ico = pack_png_ico(&frames);
        // Header: 6 bytes + 6 * 16 bytes = 102 bytes
        assert_eq!(&ico[0..6], &[0, 0, 1, 0, 6, 0]);

        let expected_sizes = [16u8, 24, 32, 48, 64, 0];
        let expected_lens = [6u32, 8, 10, 12, 20, 30];
        let mut offset = 102u32;
        for idx in 0..6 {
            let entry = &ico[6 + idx * 16..6 + (idx + 1) * 16];
            assert_eq!(entry[0], expected_sizes[idx]);
            assert_eq!(entry[1], expected_sizes[idx]);
            assert_eq!(&entry[2..8], &[0, 0, 1, 0, 32, 0]);
            assert_eq!(u32::from_le_bytes([entry[8], entry[9], entry[10], entry[11]]), expected_lens[idx]);
            assert_eq!(u32::from_le_bytes([entry[12], entry[13], entry[14], entry[15]]), offset);
            offset += expected_lens[idx];
        }

        assert_eq!(ico.len(), 102 + 6 + 8 + 10 + 12 + 20 + 30);
        assert_eq!(&ico[102..108], f16.as_slice());
        assert_eq!(&ico[108..116], f24.as_slice());
        assert_eq!(&ico[116..126], f32.as_slice());
        assert_eq!(&ico[126..138], f48.as_slice());
        assert_eq!(&ico[138..158], f64.as_slice());
        assert_eq!(&ico[158..188], f256.as_slice());
    }

    #[test]
    fn select_tray_png_picks_dpi_exact_size_with_fallback() {
        let p16 = [16u8];
        let p24 = [24u8];
        let p32 = [32u8];
        let p48 = [48u8];

        assert_eq!(select_tray_png(16, Some(&p16), Some(&p24), &p32, Some(&p48)), &p16);
        assert_eq!(select_tray_png(24, Some(&p16), Some(&p24), &p32, Some(&p48)), &p24);
        assert_eq!(select_tray_png(32, Some(&p16), Some(&p24), &p32, Some(&p48)), &p32);
        assert_eq!(select_tray_png(48, Some(&p16), Some(&p24), &p32, Some(&p48)), &p48);
        assert_eq!(select_tray_png(16, None, Some(&p24), &p32, Some(&p48)), &p32);
        assert_eq!(select_tray_png(48, Some(&p16), Some(&p24), &p32, None), &p32);
    }

    #[test]
    fn render_beat_plectrum_rgba_animates_cutout_bars_with_aa() {
        let accent = (66, 214, 117);
        let idle = render_beat_plectrum_rgba(32, accent, 0.0, 0.0);
        let loud = render_beat_plectrum_rgba(32, accent, 0.9, 0.8);

        assert_eq!(idle.len(), 32 * 32 * 4);
        assert_eq!(loud.len(), 32 * 32 * 4);

        let px_at = |buf: &[u8], x: usize, y: usize| -> [u8; 4] {
            let idx = (y * 32 + x) * 4;
            [buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3]]
        };

        // Transparent corners
        assert_eq!(px_at(&idle, 0, 0), [0, 0, 0, 0]);
        assert_eq!(px_at(&idle, 31, 0), [0, 0, 0, 0]);
        assert_eq!(px_at(&idle, 0, 31), [0, 0, 0, 0]);
        assert_eq!(px_at(&idle, 31, 31), [0, 0, 0, 0]);

        // Solid accent inside plectrum body (between the two bars: x=114, y=128 -> px=14, py=16)
        assert_eq!(px_at(&idle, 14, 16), [66, 214, 117, 255]);
        assert_eq!(px_at(&loud, 14, 16), [66, 214, 117, 255]);

        // Dark cutout at left bar center (path 88, 128 -> viewBox 77.86, 128 -> px=9, py=16)
        assert_eq!(px_at(&idle, 9, 16), [18, 18, 20, 255]);
        assert_eq!(px_at(&loud, 9, 16), [18, 18, 20, 255]);

        // Taller left cutout when bass=0.9 vs bass=0.0 (px=9, py=8 is accent at 0.0 and dark at 0.9)
        assert_eq!(px_at(&idle, 9, 8), [66, 214, 117, 255]);
        assert_eq!(px_at(&loud, 9, 8), [18, 18, 20, 255]);
    }

    #[test]
    fn render_beat_spirit_rgba_animates_eyes_and_handles_dark_accent_cutout() {
        let dark_accent = (10, 12, 14);
        let idle = render_beat_spirit_rgba(32, dark_accent, 0.0, 0.0);
        let loud = render_beat_spirit_rgba(32, dark_accent, 1.0, 1.0);

        assert_eq!(idle.len(), 32 * 32 * 4);
        let px_at = |buf: &[u8], x: usize, y: usize| -> [u8; 4] {
            let idx = (y * 32 + x) * 4;
            [buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3]]
        };

        // Top-middle V-notch between ears is transparent
        assert_eq!(px_at(&idle, 16, 4), [0, 0, 0, 0]);
        // Dark accent uses light (#f2f2f2) cutout in left eye center (path 86, 144 -> px=10, py=17)
        assert_eq!(px_at(&idle, 10, 17), [242, 242, 242, 255]);
        assert_eq!(px_at(&loud, 10, 17), [242, 242, 242, 255]);
        // Center nose bridge (path 128, 144 -> px=16, py=17) stays dark accent
        assert_eq!(px_at(&idle, 16, 17), [10, 12, 14, 255]);
    }

    #[test]
    fn render_beat_crystal_rgba_morphs_three_dots_into_diagonal_diamond() {
        let accent = (101, 174, 255);
        let idle = render_beat_crystal_rgba(32, accent, 0.0, 0.0);
        let loud = render_beat_crystal_rgba(32, accent, 1.0, 1.0);

        assert_eq!(idle.len(), 32 * 32 * 4);
        assert_eq!(loud.len(), 32 * 32 * 4);

        let px_at = |buf: &[u8], x: usize, y: usize| -> [u8; 4] {
            let idx = (y * 32 + x) * 4;
            [buf[idx], buf[idx + 1], buf[idx + 2], buf[idx + 3]]
        };

        // At rest: 3 horizontal dots at (66, 128), (128, 128), (190, 128) -> px = 7, 16, 24 at py = 16
        assert_eq!(px_at(&idle, 7, 16), [101, 174, 255, 255]);
        assert_eq!(px_at(&idle, 16, 16), [101, 174, 255, 255]);
        assert_eq!(px_at(&idle, 24, 16), [101, 174, 255, 255]);
        // Clear gaps between horizontal dots at rest (97, 128 -> px=12; 159, 128 -> px=20)
        assert_eq!(px_at(&idle, 12, 16), [0, 0, 0, 0]);
        assert_eq!(px_at(&idle, 20, 16), [0, 0, 0, 0]);
        // Diagonal middle-bar tip (path 190.2, 65.8 -> viewBox 195.2, 60.8 -> px=24, py=7) is empty at rest
        assert_eq!(px_at(&idle, 24, 7), [0, 0, 0, 0]);

        // At full beat: diagonal middle-bar tip and center are solid accent
        assert_eq!(px_at(&loud, 16, 16), [101, 174, 255, 255]);
        assert_eq!(px_at(&loud, 24, 7), [101, 174, 255, 255]);
        // Bottom-left / top-right gap stays transparent
        assert_eq!(px_at(&loud, 24, 24), [0, 0, 0, 0]);
    }
}
