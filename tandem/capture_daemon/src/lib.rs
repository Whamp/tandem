//! Pure pixel conversion, region clipping, downscaling, and JPEG encoding for `tandem-capture`.
//!
//! Kept separate from Wayland I/O so every geometric and pixel operation is unit-testable offline.

#![warn(
    clippy::pedantic,
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::dbg_macro,
    clippy::print_stdout,
    clippy::exit,
    clippy::missing_errors_doc,
    clippy::missing_panics_doc,
    clippy::missing_safety_doc
)]
#![allow(clippy::module_name_repetitions)]
#![deny(clippy::all, clippy::correctness, clippy::suspicious)]

use std::fmt;

use jpeg_encoder::{ColorType, Encoder};

/// Supported 32-bit Wayland SHM pixel layouts.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PixelLayout {
    /// Little-endian `Xrgb8888` / `Argb8888` (`[B, G, R, X]`).
    Bgrx,
    /// Little-endian `Xbgr8888` / `Abgr8888` (`[R, G, B, X]`).
    Rgbx,
}

/// An axis-aligned integer rectangle in logical display coordinates.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Rect {
    /// Left coordinate.
    pub x: i32,
    /// Top coordinate.
    pub y: i32,
    /// Width (positive).
    pub width: i32,
    /// Height (positive).
    pub height: i32,
}

/// Error returned by image scaling, clipping, or JPEG encoding helpers.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum CaptureError {
    /// Requested capture rectangle had non-positive size or did not intersect any output.
    InvalidRegion(String),
    /// Source SHM buffer was smaller than `stride * height` or had zero dimensions.
    InvalidBuffer(String),
    /// JPEG encoder failed.
    Encode(String),
}

impl fmt::Display for CaptureError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidRegion(msg) => write!(f, "invalid region: {msg}"),
            Self::InvalidBuffer(msg) => write!(f, "invalid buffer: {msg}"),
            Self::Encode(msg) => write!(f, "jpeg encode failed: {msg}"),
        }
    }
}

impl std::error::Error for CaptureError {}

/// Clip `request` to `output` and return the intersection in `output`-local coordinates.
///
/// Returns `None` if either rectangle has non-positive size or they do not overlap.
///
/// # Examples
///
/// ```
/// use tandem_capture::{Rect, clip_to_output};
///
/// let out = Rect { x: 1920, y: 0, width: 1920, height: 1080 };
/// let win = Rect { x: 2000, y: 100, width: 800, height: 600 };
/// assert_eq!(clip_to_output(win, out), Some(Rect { x: 80, y: 100, width: 800, height: 600 }));
/// ```
#[must_use]
pub fn clip_to_output(request: Rect, output: Rect) -> Option<Rect> {
    if request.width <= 0 || request.height <= 0 || output.width <= 0 || output.height <= 0 {
        return None;
    }
    let left = request.x.max(output.x);
    let top = request.y.max(output.y);
    let right = request
        .x
        .saturating_add(request.width)
        .min(output.x.saturating_add(output.width));
    let bottom = request
        .y
        .saturating_add(request.height)
        .min(output.y.saturating_add(output.height));
    let width = right - left;
    let height = bottom - top;
    if width <= 0 || height <= 0 {
        return None;
    }
    Some(Rect {
        x: left - output.x,
        y: top - output.y,
        width,
        height,
    })
}

/// Compute scaled output dimensions fitting within `max_dim` while preserving aspect ratio.
///
/// # Examples
///
/// ```
/// use tandem_capture::scaled_dimensions;
///
/// assert_eq!(scaled_dimensions(2048, 1024, 1024), (1024, 512));
/// assert_eq!(scaled_dimensions(640, 480, 1024), (640, 480));
/// ```
#[must_use]
pub fn scaled_dimensions(src_w: u32, src_h: u32, max_dim: u32) -> (u32, u32) {
    if src_w == 0 || src_h == 0 {
        return (0, 0);
    }
    if max_dim == 0 || src_w.max(src_h) <= max_dim {
        return (src_w, src_h);
    }
    let scale = f64::from(max_dim) / f64::from(src_w.max(src_h));
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let out_w = ((f64::from(src_w) * scale).round() as u32).max(1);
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    let out_h = ((f64::from(src_h) * scale).round() as u32).max(1);
    (out_w, out_h)
}

/// Geometry and pixel format of a captured 32-bit SHM frame.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct FrameSpec {
    /// Width of the source frame in pixels.
    pub width: u32,
    /// Height of the source frame in pixels.
    pub height: u32,
    /// Byte stride per row in the source SHM buffer.
    pub stride: u32,
    /// Channel order of each 32-bit pixel.
    pub layout: PixelLayout,
    /// Whether row 0 is the bottom of the image.
    pub y_invert: bool,
}

/// Convert a 32-bit Wayland SHM frame to scaled RGB24 and encode as JPEG.
///
/// Uses nearest sampling optimized for UI crispness and minimal CPU latency.
///
/// # Errors
///
/// Returns [`CaptureError::InvalidBuffer`] if the dimensions or stride are invalid,
/// or [`CaptureError::Encode`] if JPEG encoding fails.
pub fn encode_shm_to_jpeg(
    shm: &[u8],
    spec: FrameSpec,
    max_dim: u32,
    quality: u8,
) -> Result<(Vec<u8>, u32, u32), CaptureError> {
    let FrameSpec {
        width: src_w,
        height: src_h,
        stride,
        layout,
        y_invert,
    } = spec;
    if src_w == 0 || src_h == 0 || stride < src_w.saturating_mul(4) {
        return Err(CaptureError::InvalidBuffer(format!(
            "bad dimensions {src_w}x{src_h} stride={stride}"
        )));
    }
    let required = usize::try_from(stride)
        .ok()
        .and_then(|s| usize::try_from(src_h).ok().and_then(|h| s.checked_mul(h)))
        .ok_or_else(|| CaptureError::InvalidBuffer("buffer size overflow".to_string()))?;
    if shm.len() < required {
        return Err(CaptureError::InvalidBuffer(format!(
            "shm len {} < required {required}",
            shm.len()
        )));
    }

    let (out_w, out_h) = scaled_dimensions(src_w, src_h, max_dim);
    let dst_width =
        usize::try_from(out_w).map_err(|_| CaptureError::InvalidBuffer("width".to_string()))?;
    let dst_height =
        usize::try_from(out_h).map_err(|_| CaptureError::InvalidBuffer("height".to_string()))?;
    let row_stride =
        usize::try_from(stride).map_err(|_| CaptureError::InvalidBuffer("stride".to_string()))?;
    let src_width =
        usize::try_from(src_w).map_err(|_| CaptureError::InvalidBuffer("src_w".to_string()))?;
    let src_height =
        usize::try_from(src_h).map_err(|_| CaptureError::InvalidBuffer("src_h".to_string()))?;

    let mut rgb = vec![0u8; dst_width * dst_height * 3];
    let x_offsets: Vec<usize> = (0..dst_width)
        .map(|ox| ((ox * src_width) / dst_width) * 4)
        .collect();

    for oy in 0..dst_height {
        let mut sy = (oy * src_height) / dst_height;
        if y_invert {
            sy = src_height - 1 - sy;
        }
        let row_base = sy * row_stride;
        let dst_row = &mut rgb[oy * dst_width * 3..(oy + 1) * dst_width * 3];
        match layout {
            PixelLayout::Bgrx => {
                for (ox, &sx_off) in x_offsets.iter().enumerate() {
                    let p = row_base + sx_off;
                    let d = ox * 3;
                    dst_row[d] = shm[p + 2];
                    dst_row[d + 1] = shm[p + 1];
                    dst_row[d + 2] = shm[p];
                }
            }
            PixelLayout::Rgbx => {
                for (ox, &sx_off) in x_offsets.iter().enumerate() {
                    let p = row_base + sx_off;
                    let d = ox * 3;
                    dst_row[d] = shm[p];
                    dst_row[d + 1] = shm[p + 1];
                    dst_row[d + 2] = shm[p + 2];
                }
            }
        }
    }

    let mut jpeg = Vec::with_capacity(64 * 1024);
    let jpeg_width = u16::try_from(out_w)
        .map_err(|_| CaptureError::Encode("output width exceeds u16".to_string()))?;
    let jpeg_height = u16::try_from(out_h)
        .map_err(|_| CaptureError::Encode("output height exceeds u16".to_string()))?;
    let encoder = Encoder::new(&mut jpeg, quality);
    encoder
        .encode(&rgb, jpeg_width, jpeg_height, ColorType::Rgb)
        .map_err(|e| CaptureError::Encode(e.to_string()))?;
    Ok((jpeg, out_w, out_h))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clip_handles_overlap_and_disjoint_regions() {
        let output = Rect {
            x: 100,
            y: 50,
            width: 1000,
            height: 800,
        };
        let inside = Rect {
            x: 150,
            y: 100,
            width: 400,
            height: 300,
        };
        assert_eq!(
            clip_to_output(inside, output),
            Some(Rect {
                x: 50,
                y: 50,
                width: 400,
                height: 300
            })
        );

        let partial = Rect {
            x: 50,
            y: 50,
            width: 200,
            height: 100,
        };
        assert_eq!(
            clip_to_output(partial, output),
            Some(Rect {
                x: 0,
                y: 0,
                width: 150,
                height: 100
            })
        );

        let outside = Rect {
            x: 2000,
            y: 0,
            width: 100,
            height: 100,
        };
        assert_eq!(clip_to_output(outside, output), None);
    }

    #[test]
    fn scaled_dimensions_preserves_aspect_and_caps_max_dim() {
        assert_eq!(scaled_dimensions(3440, 1440, 1024), (1024, 429));
        assert_eq!(scaled_dimensions(800, 600, 1024), (800, 600));
        assert_eq!(scaled_dimensions(100, 2000, 1000), (50, 1000));
    }

    #[test]
    fn encodes_bgrx_and_rgbx_buffers_to_valid_jpeg() -> Result<(), CaptureError> {
        let mut shm = vec![0u8; 16 * 8 * 4];
        for px in shm.chunks_exact_mut(4) {
            px[0] = 20; // B
            px[1] = 120; // G
            px[2] = 220; // R
            px[3] = 255;
        }
        let spec_bgr = FrameSpec {
            width: 16,
            height: 8,
            stride: 64,
            layout: PixelLayout::Bgrx,
            y_invert: false,
        };
        let (jpeg, w, h) = encode_shm_to_jpeg(&shm, spec_bgr, 8, 80)?;
        assert_eq!((w, h), (8, 4));
        assert!(jpeg.starts_with(&[0xFF, 0xD8]) && jpeg.ends_with(&[0xFF, 0xD9]));

        let spec_rgb = FrameSpec {
            width: 16,
            height: 8,
            stride: 64,
            layout: PixelLayout::Rgbx,
            y_invert: true,
        };
        let (jpeg2, w2, h2) = encode_shm_to_jpeg(&shm, spec_rgb, 16, 80)?;
        assert_eq!((w2, h2), (16, 8));
        assert!(jpeg2.starts_with(&[0xFF, 0xD8]) && jpeg2.ends_with(&[0xFF, 0xD9]));
        Ok(())
    }
}
