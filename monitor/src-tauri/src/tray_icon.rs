use tauri::image::Image;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayStatus {
    Ok,
    Warn,
    Error,
    Off,
}

impl TrayStatus {
    pub fn color(self) -> [u8; 3] {
        match self {
            TrayStatus::Ok => [0x42, 0xd6, 0x75],    // HomeMusic accent green
            TrayStatus::Warn => [0xf2, 0xb8, 0x4b],  // HomeMusic warn amber
            TrayStatus::Error => [0xf2, 0x6b, 0x63], // HomeMusic danger red
            TrayStatus::Off => [0x7c, 0x7c, 0x85],   // Muted gray
        }
    }
}

/// Renders a crisp 32x32 HomeMusic vinyl-disc tray icon (4x supersampled) tinted by live health status.
pub fn render_tray_icon(status: TrayStatus) -> Image<'static> {
    const SIZE: u32 = 32;
    const SS: u32 = 4;
    let [ar, ag, ab] = status.color();
    let [bg_r, bg_g, bg_b] = [0x12u8, 0x12u8, 0x15u8];
    let [fg_r, fg_g, fg_b] = [0xf5u8, 0xf5u8, 0xf7u8];

    let mut rgba = vec![0u8; (SIZE * SIZE * 4) as usize];
    let half = SIZE as f32 * 0.5;

    for y in 0..SIZE {
        for x in 0..SIZE {
            let mut r_acc = 0.0f32;
            let mut g_acc = 0.0f32;
            let mut b_acc = 0.0f32;
            let mut a_acc = 0.0f32;

            for sy in 0..SS {
                for sx in 0..SS {
                    let px = x as f32 + (sx as f32 + 0.5) / SS as f32 - half;
                    let py = y as f32 + (sy as f32 + 0.5) / SS as f32 - half;
                    let dist = (px * px + py * py).sqrt();

                    // Outer disc (radius 14.5)
                    if dist > 14.8 {
                        continue;
                    }
                    // Colored status ring (10.8..14.8)
                    let (cr, cg, cb) = if dist >= 10.8 {
                        (ar as f32, ag as f32, ab as f32)
                    } else {
                        // Inner play triangle centered slightly right
                        let in_tri = point_in_triangle(
                            px,
                            py,
                            (-3.6, -5.4),
                            (-3.6, 5.4),
                            (6.2, 0.0),
                        );
                        if in_tri {
                            if status == TrayStatus::Off {
                                (ar as f32, ag as f32, ab as f32)
                            } else {
                                (fg_r as f32, fg_g as f32, fg_b as f32)
                            }
                        } else {
                            (bg_r as f32, bg_g as f32, bg_b as f32)
                        }
                    };

                    r_acc += cr;
                    g_acc += cg;
                    b_acc += cb;
                    a_acc += 255.0;
                }
            }

            let samples = (SS * SS) as f32;
            let idx = ((y * SIZE + x) * 4) as usize;
            if a_acc > 0.0 {
                rgba[idx] = (r_acc / (a_acc / 255.0)).clamp(0.0, 255.0) as u8;
                rgba[idx + 1] = (g_acc / (a_acc / 255.0)).clamp(0.0, 255.0) as u8;
                rgba[idx + 2] = (b_acc / (a_acc / 255.0)).clamp(0.0, 255.0) as u8;
                rgba[idx + 3] = (a_acc / samples).clamp(0.0, 255.0) as u8;
            }
        }
    }

    Image::new_owned(rgba, SIZE, SIZE)
}

fn sign(px: f32, py: f32, ax: f32, ay: f32, bx: f32, by: f32) -> f32 {
    (px - bx) * (ay - by) - (ax - bx) * (py - by)
}

fn point_in_triangle(px: f32, py: f32, a: (f32, f32), b: (f32, f32), c: (f32, f32)) -> bool {
    let d1 = sign(px, py, a.0, a.1, b.0, b.1);
    let d2 = sign(px, py, b.0, b.1, c.0, c.1);
    let d3 = sign(px, py, c.0, c.1, a.0, a.1);
    let has_neg = (d1 < 0.0) || (d2 < 0.0) || (d3 < 0.0);
    let has_pos = (d1 > 0.0) || (d2 > 0.0) || (d3 > 0.0);
    !(has_neg && has_pos)
}
