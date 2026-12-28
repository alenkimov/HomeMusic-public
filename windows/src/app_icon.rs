use std::ffi::OsStr;
use std::fs;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use tauri::{AppHandle, Manager, WebviewWindow};
use windows::core::{Interface, PCWSTR};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, IPersistFile, CLSCTX_INPROC_SERVER,
    COINIT_APARTMENTTHREADED, STGM_READWRITE,
};
use windows::Win32::UI::Shell::{
    IShellLinkW, SHChangeNotify, ShellLink, SHCNE_ASSOCCHANGED, SHCNF_IDLIST,
};
use windows::Win32::UI::WindowsAndMessaging::{
    DestroyIcon, GetSystemMetrics, LoadImageW, SendMessageW, HICON, ICON_BIG, ICON_SMALL,
    IMAGE_ICON, LR_LOADFROMFILE, SM_CXICON, SM_CXSMICON, SM_CYICON, SM_CYSMICON, WM_SETICON,
};

const PNG_MAGIC: &[u8; 8] = b"\x89PNG\r\n\x1a\n";
const MAX_ICON_PNG_BYTES: usize = 512 * 1024;
const MAX_KEY_LEN: usize = 32;

static ACTIVE_HICONS: Mutex<(isize, isize)> = Mutex::new((0, 0));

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

pub(crate) fn load_saved_tray_icon() -> Option<tauri::image::Image<'static>> {
    load_saved_image("active-tray.png")
}

pub(crate) fn load_saved_window_icon() -> Option<tauri::image::Image<'static>> {
    load_saved_image("active-window.png")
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
        if let Some(tray) = app_main.tray_by_id(crate::TRAY_ID) {
            let _ = tray.set_icon(Some(tray_img));
        }
        if let Some(win) = app_main.get_webview_window("main") {
            let _ = win.set_icon(win_img);
            apply_native_win32_hicons(&win, &ico_for_main);
        }
    });

    std::thread::spawn(move || {
        refresh_shortcuts(&ico_path);
    });

    Ok(())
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
}
