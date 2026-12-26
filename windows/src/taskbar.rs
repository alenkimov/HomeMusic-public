//! Windows 10/11 Taskbar Thumbnail Toolbar (`ITaskbarList3`) matching Spotify Desktop:
//! `[ ⊕ / ✓ Любимое ]  [ |◀ Предыдущий ]  [ ▶ / || Пауза ]  [ ▶| Следующий ]`

use std::cell::RefCell;
use std::ffi::c_void;
use std::mem::size_of;
use std::ptr::null_mut;
use std::sync::Arc;
use tauri::{AppHandle, WebviewWindow};
use windows::core::{w, BOOL};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    CreateBitmap, CreateDIBSection, DeleteObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HDC,
};
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER};
use windows::Win32::UI::HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi};
use windows::Win32::UI::Shell::{
    DefSubclassProc, ITaskbarList3, RemoveWindowSubclass, SetWindowSubclass, TaskbarList, THBF_DISABLED, THBF_ENABLED,
    THBN_CLICKED, THB_FLAGS, THB_ICON, THB_TOOLTIP, THUMBBUTTON, THUMBBUTTONFLAGS,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateIconIndirect, DestroyIcon, IsWindowVisible, RegisterWindowMessageW, HICON, ICONINFO, SM_CXSMICON, WM_COMMAND,
    WM_DPICHANGED, WM_NCDESTROY,
};

const SUBCLASS_ID: usize = 0x484D_5442;
const BTN_LIKE: u32 = 1001;
const BTN_PREV: u32 = 1002;
const BTN_PLAY_PAUSE: u32 = 1003;
const BTN_NEXT: u32 = 1004;

#[derive(Clone, Copy, Default)]
pub struct ThumbState {
    pub has_track: bool,
    pub playing: bool,
    pub liked: bool,
}

struct IconSet {
    dpi: u32,
    like_add: HICON,
    like_saved: HICON,
    prev: HICON,
    play: HICON,
    pause: HICON,
    next: HICON,
}

impl IconSet {
    fn build(dpi: u32) -> Option<Self> {
        let px = unsafe { GetSystemMetricsForDpi(SM_CXSMICON, dpi) }.clamp(16, 64) as usize;
        Some(Self {
            dpi,
            like_add: render_icon(px, Glyph::LikeAdd)?,
            like_saved: render_icon(px, Glyph::LikeSaved)?,
            prev: render_icon(px, Glyph::Prev)?,
            play: render_icon(px, Glyph::Play)?,
            pause: render_icon(px, Glyph::Pause)?,
            next: render_icon(px, Glyph::Next)?,
        })
    }
}

impl Drop for IconSet {
    fn drop(&mut self) {
        unsafe {
            for icon in [
                self.like_add,
                self.like_saved,
                self.prev,
                self.play,
                self.pause,
                self.next,
            ] {
                if !icon.is_invalid() {
                    let _ = DestroyIcon(icon);
                }
            }
        }
    }
}

struct TaskbarUi {
    hwnd: HWND,
    list: ITaskbarList3,
    icons: IconSet,
    added: bool,
    last: ThumbState,
}

thread_local! {
    static TASKBAR_UI: RefCell<Option<TaskbarUi>> = const { RefCell::new(None) };
}

pub type ButtonCallback = Arc<dyn Fn(u32) + Send + Sync + 'static>;

struct SubclassCtx {
    wm_taskbar_created: u32,
    on_click: ButtonCallback,
}

pub const ID_LIKE: u32 = BTN_LIKE;
pub const ID_PREV: u32 = BTN_PREV;
pub const ID_PLAY_PAUSE: u32 = BTN_PLAY_PAUSE;
pub const ID_NEXT: u32 = BTN_NEXT;

pub fn install(win: &WebviewWindow, on_click: ButtonCallback) {
    let Ok(raw) = win.hwnd() else {
        return;
    };
    let hwnd = HWND(raw.0);
    let wm_taskbar_created = unsafe { RegisterWindowMessageW(w!("TaskbarButtonCreated")) };

    let list: ITaskbarList3 = match unsafe { CoCreateInstance(&TaskbarList, None, CLSCTX_INPROC_SERVER) } {
        Ok(l) => l,
        Err(_) => return,
    };
    if unsafe { list.HrInit() }.is_err() {
        return;
    }

    let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96);
    let Some(icons) = IconSet::build(dpi) else {
        return;
    };

    TASKBAR_UI.with(|slot| {
        *slot.borrow_mut() = Some(TaskbarUi {
            hwnd,
            list,
            icons,
            added: false,
            last: ThumbState::default(),
        });
    });

    let ctx = Box::new(SubclassCtx {
        wm_taskbar_created,
        on_click,
    });
    let ctx_ptr = Box::into_raw(ctx) as usize;
    let ok = unsafe { SetWindowSubclass(hwnd, Some(subclass_proc), SUBCLASS_ID, ctx_ptr) };
    if !ok.as_bool() {
        unsafe {
            drop(Box::from_raw(ctx_ptr as *mut SubclassCtx));
        }
        return;
    }

    sync_on_main_thread(ThumbState::default(), false);
}

pub fn notify_window_shown(app: &AppHandle, state: ThumbState) {
    let _ = app.run_on_main_thread(move || {
        sync_on_main_thread(state, false);
    });
}

pub fn update(app: &AppHandle, state: ThumbState) {
    let _ = app.run_on_main_thread(move || {
        sync_on_main_thread(state, false);
    });
}

fn sync_on_main_thread(state: ThumbState, force_readd: bool) {
    TASKBAR_UI.with(|slot| {
        let mut borrow = slot.borrow_mut();
        let Some(ui) = borrow.as_mut() else {
            return;
        };
        ui.last = state;
        if force_readd {
            ui.added = false;
        }
        let visible = unsafe { IsWindowVisible(ui.hwnd) }.as_bool();
        if !visible && !ui.added {
            return;
        }

        let dpi = unsafe { GetDpiForWindow(ui.hwnd) }.max(96);
        if ui.icons.dpi != dpi {
            if let Some(fresh) = IconSet::build(dpi) {
                ui.icons = fresh;
            }
        }

        let flags: THUMBBUTTONFLAGS = if state.has_track {
            THBF_ENABLED
        } else {
            THBF_DISABLED
        };

        let mut buttons = [
            make_button(
                BTN_LIKE,
                if state.liked {
                    ui.icons.like_saved
                } else {
                    ui.icons.like_add
                },
                if state.liked {
                    "Убрать из «Любимого»"
                } else {
                    "Добавить в «Любимое»"
                },
                flags,
            ),
            make_button(BTN_PREV, ui.icons.prev, "Предыдущий трек", flags),
            make_button(
                BTN_PLAY_PAUSE,
                if state.playing {
                    ui.icons.pause
                } else {
                    ui.icons.play
                },
                if state.playing { "Пауза" } else { "Продолжить" },
                flags,
            ),
            make_button(BTN_NEXT, ui.icons.next, "Следующий трек", flags),
        ];

        if !ui.added {
            if unsafe { ui.list.ThumbBarAddButtons(ui.hwnd, &buttons) }.is_ok() {
                ui.added = true;
            }
        } else {
            let _ = unsafe { ui.list.ThumbBarUpdateButtons(ui.hwnd, &mut buttons) };
        }
    });
}

fn make_button(id: u32, icon: HICON, tip: &str, flags: THUMBBUTTONFLAGS) -> THUMBBUTTON {
    let mut sz_tip = [0u16; 260];
    for (i, ch) in tip.encode_utf16().take(259).enumerate() {
        sz_tip[i] = ch;
    }
    THUMBBUTTON {
        dwMask: THB_ICON | THB_TOOLTIP | THB_FLAGS,
        iId: id,
        iBitmap: 0,
        hIcon: icon,
        szTip: sz_tip,
        dwFlags: flags,
    }
}

unsafe extern "system" fn subclass_proc(
    hwnd: HWND,
    umsg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    uidsubclass: usize,
    dwrefdata: usize,
) -> LRESULT {
    if dwrefdata != 0 {
        let ctx = unsafe { &*(dwrefdata as *const SubclassCtx) };
        if ctx.wm_taskbar_created != 0 && umsg == ctx.wm_taskbar_created {
            let cur = TASKBAR_UI.with(|slot| slot.borrow().as_ref().map(|u| u.last).unwrap_or_default());
            sync_on_main_thread(cur, true);
        } else if umsg == WM_DPICHANGED {
            let cur = TASKBAR_UI.with(|slot| slot.borrow().as_ref().map(|u| u.last).unwrap_or_default());
            sync_on_main_thread(cur, false);
        } else if umsg == WM_COMMAND {
            let code = ((wparam.0 >> 16) & 0xffff) as u32;
            let btn_id = (wparam.0 & 0xffff) as u32;
            if code == THBN_CLICKED
                && matches!(btn_id, BTN_LIKE | BTN_PREV | BTN_PLAY_PAUSE | BTN_NEXT)
            {
                (ctx.on_click)(btn_id);
                return LRESULT(0);
            }
        } else if umsg == WM_NCDESTROY {
            let _ = unsafe { RemoveWindowSubclass(hwnd, Some(subclass_proc), uidsubclass) };
            TASKBAR_UI.with(|slot| {
                *slot.borrow_mut() = None;
            });
            unsafe {
                drop(Box::from_raw(dwrefdata as *mut SubclassCtx));
            }
        }
    }
    unsafe { DefSubclassProc(hwnd, umsg, wparam, lparam) }
}

#[derive(Clone, Copy)]
enum Glyph {
    LikeAdd,
    LikeSaved,
    Prev,
    Play,
    Pause,
    Next,
}

fn dist_segment(px: f32, py: f32, ax: f32, ay: f32, bx: f32, by: f32) -> f32 {
    let vx = bx - ax;
    let vy = by - ay;
    let wx = px - ax;
    let wy = py - ay;
    let len_sq = vx * vx + vy * vy;
    let t = if len_sq > 1e-6 {
        ((wx * vx + wy * vy) / len_sq).clamp(0.0, 1.0)
    } else {
        0.0
    };
    let dx = px - (ax + t * vx);
    let dy = py - (ay + t * vy);
    (dx * dx + dy * dy).sqrt()
}

fn in_triangle(px: f32, py: f32, ax: f32, ay: f32, bx: f32, by: f32, cx: f32, cy: f32) -> bool {
    let d1 = (px - bx) * (ay - by) - (ax - bx) * (py - by);
    let d2 = (px - cx) * (by - cy) - (bx - cx) * (py - cy);
    let d3 = (px - ax) * (cy - ay) - (cx - ax) * (py - ay);
    let has_neg = (d1 < 0.0) || (d2 < 0.0) || (d3 < 0.0);
    let has_pos = (d1 > 0.0) || (d2 > 0.0) || (d3 > 0.0);
    !(has_neg && has_pos)
}

fn in_rounded_box(px: f32, py: f32, cx: f32, cy: f32, hw: f32, hh: f32, r: f32) -> bool {
    let qx = (px - cx).abs() - (hw - r);
    let qy = (py - cy).abs() - (hh - r);
    let ox = qx.max(0.0);
    let oy = qy.max(0.0);
    (ox * ox + oy * oy).sqrt() + qx.max(qy).min(0.0) <= r
}

/// Evaluates one sub-pixel sample in normalized `[-0.5, 0.5]` coordinates, returning `(r, g, b, alpha_0_1)`.
fn sample_glyph(glyph: Glyph, x: f32, y: f32) -> (u8, u8, u8, f32) {
    match glyph {
        Glyph::LikeAdd => {
            let d = (x * x + y * y).sqrt();
            let ring = (d - 0.37).abs() <= 0.044;
            let plus = dist_segment(x, y, -0.17, 0.0, 0.17, 0.0) <= 0.044
                || dist_segment(x, y, 0.0, -0.17, 0.0, 0.17) <= 0.044;
            if ring || plus {
                (255, 255, 255, 1.0)
            } else {
                (0, 0, 0, 0.0)
            }
        }
        Glyph::LikeSaved => {
            let d = (x * x + y * y).sqrt();
            if d > 0.42 {
                return (0, 0, 0, 0.0);
            }
            let check = dist_segment(x, y, -0.16, 0.01, -0.04, 0.13) <= 0.052
                || dist_segment(x, y, -0.04, 0.13, 0.18, -0.11) <= 0.052;
            if check {
                (11, 11, 12, 1.0)
            } else {
                (66, 214, 117, 1.0)
            }
        }
        Glyph::Prev => {
            let bar = in_rounded_box(x, y, -0.25, 0.0, 0.048, 0.28, 0.02);
            let tri = in_triangle(x, y, -0.17, 0.0, 0.28, -0.28, 0.28, 0.28);
            if bar || tri {
                (255, 255, 255, 1.0)
            } else {
                (0, 0, 0, 0.0)
            }
        }
        Glyph::Play => {
            let tri = in_triangle(x, y, -0.21, -0.31, -0.21, 0.31, 0.30, 0.0);
            if tri {
                (255, 255, 255, 1.0)
            } else {
                (0, 0, 0, 0.0)
            }
        }
        Glyph::Pause => {
            let left = in_rounded_box(x, y, -0.155, 0.0, 0.072, 0.29, 0.03);
            let right = in_rounded_box(x, y, 0.155, 0.0, 0.072, 0.29, 0.03);
            if left || right {
                (255, 255, 255, 1.0)
            } else {
                (0, 0, 0, 0.0)
            }
        }
        Glyph::Next => {
            let tri = in_triangle(x, y, -0.28, -0.28, -0.28, 0.28, 0.17, 0.0);
            let bar = in_rounded_box(x, y, 0.25, 0.0, 0.048, 0.28, 0.02);
            if bar || tri {
                (255, 255, 255, 1.0)
            } else {
                (0, 0, 0, 0.0)
            }
        }
    }
}

/// Renders a crisp 4x4-supersampled 32-bit BGRA Win32 `HICON`.
fn render_icon(size: usize, glyph: Glyph) -> Option<HICON> {
    let bmi = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: size as i32,
            biHeight: -(size as i32), // top-down
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };

    let mut bits_ptr: *mut c_void = null_mut();
    let hbm_color = unsafe { CreateDIBSection(Some(HDC(null_mut())), &bmi, DIB_RGB_COLORS, &mut bits_ptr, None, 0) }
        .ok()?;
    if hbm_color.is_invalid() || bits_ptr.is_null() {
        return None;
    }

    let pixels = unsafe { std::slice::from_raw_parts_mut(bits_ptr as *mut u8, size * size * 4) };
    let grid = 4usize;
    let inv_samples = 1.0 / ((grid * grid) as f32);
    let fsize = size as f32;

    for py in 0..size {
        for px in 0..size {
            let mut r_acc = 0.0f32;
            let mut g_acc = 0.0f32;
            let mut b_acc = 0.0f32;
            let mut a_acc = 0.0f32;
            for sy in 0..grid {
                for sx in 0..grid {
                    let nx = ((px as f32) + ((sx as f32) + 0.5) / (grid as f32)) / fsize - 0.5;
                    let ny = ((py as f32) + ((sy as f32) + 0.5) / (grid as f32)) / fsize - 0.5;
                    let (r, g, b, a) = sample_glyph(glyph, nx, ny);
                    if a > 0.0 {
                        r_acc += (r as f32) * a;
                        g_acc += (g as f32) * a;
                        b_acc += (b as f32) * a;
                        a_acc += a;
                    }
                }
            }
            let idx = (py * size + px) * 4;
            if a_acc > 0.0 {
                let alpha = (a_acc * inv_samples).clamp(0.0, 1.0);
                // Win32 32-bit ARGB icons store straight RGB + 8-bit alpha channel
                let r_avg = (r_acc / a_acc).round().clamp(0.0, 255.0) as u8;
                let g_avg = (g_acc / a_acc).round().clamp(0.0, 255.0) as u8;
                let b_avg = (b_acc / a_acc).round().clamp(0.0, 255.0) as u8;
                let a_byte = (alpha * 255.0).round().clamp(0.0, 255.0) as u8;
                pixels[idx] = b_avg;
                pixels[idx + 1] = g_avg;
                pixels[idx + 2] = r_avg;
                pixels[idx + 3] = a_byte;
            } else {
                pixels[idx] = 0;
                pixels[idx + 1] = 0;
                pixels[idx + 2] = 0;
                pixels[idx + 3] = 0;
            }
        }
    }

    let mask_stride = ((size + 15) / 16) * 2;
    let mask_bytes = vec![0u8; mask_stride * size];
    let hbm_mask = unsafe { CreateBitmap(size as i32, size as i32, 1, 1, Some(mask_bytes.as_ptr() as *const c_void)) };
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
