//! Persistent Wayland `wlr-screencopy` capture daemon for Tandem.
//!
//! Connects to Wayland once, binds `wl_shm`, `wl_output`, `zxdg_output_manager_v1`,
//! and `zwlr_screencopy_manager_v1`, and serves line-framed capture requests over stdio:
//!
//! Request:  `capture <x> <y> <w> <h> <max_dim> <pointer:0|1>\n` (or `ping\n`, `quit\n`)
//! Response: `OK <out_w> <out_h> <jpeg_len>\n<raw jpeg bytes>` or `ERR <message>\n`

#![warn(
    clippy::pedantic,
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::dbg_macro,
    clippy::exit,
    clippy::missing_errors_doc,
    clippy::missing_panics_doc,
    clippy::missing_safety_doc
)]
#![allow(clippy::module_name_repetitions)]
#![deny(clippy::all, clippy::correctness, clippy::suspicious)]

use std::io::{self, BufRead, Write};
use std::os::fd::AsFd;

use memmap2::MmapMut;
use tandem_capture::{
    CaptureError, FrameSpec, PixelLayout, Rect, clip_to_output, encode_shm_to_jpeg,
};
use wayland_client::protocol::{wl_buffer, wl_output, wl_registry, wl_shm, wl_shm_pool};
use wayland_client::{Connection, Dispatch, EventQueue, QueueHandle, WEnum};
use wayland_protocols::xdg::xdg_output::zv1::client::{zxdg_output_manager_v1, zxdg_output_v1};
use wayland_protocols_wlr::screencopy::v1::client::{
    zwlr_screencopy_frame_v1, zwlr_screencopy_manager_v1,
};

const JPEG_QUALITY: u8 = 80;

struct OutputInfo {
    global_name: u32,
    wl_output: wl_output::WlOutput,
    xdg_output: Option<zxdg_output_v1::ZxdgOutputV1>,
    logical_x: i32,
    logical_y: i32,
    logical_w: i32,
    logical_h: i32,
    mode_w: i32,
    mode_h: i32,
}

impl OutputInfo {
    fn logical_rect(&self) -> Rect {
        let w = if self.logical_w > 0 {
            self.logical_w
        } else {
            self.mode_w
        };
        let h = if self.logical_h > 0 {
            self.logical_h
        } else {
            self.mode_h
        };
        Rect {
            x: self.logical_x,
            y: self.logical_y,
            width: w,
            height: h,
        }
    }
}

#[derive(Default, Eq, PartialEq)]
enum CapturePhase {
    #[default]
    WaitingBuffer,
    BufferDone,
    Ready,
    Failed,
}

#[derive(Default)]
struct FrameCaptureState {
    format: Option<wl_shm::Format>,
    width: u32,
    height: u32,
    stride: u32,
    y_invert: bool,
    phase: CapturePhase,
}

#[derive(Clone, Copy)]
struct CaptureRequest {
    rect: Rect,
    max_dim: u32,
    pointer: bool,
}

struct ShmScratch {
    mmap: MmapMut,
    pool: wl_shm_pool::WlShmPool,
    capacity: usize,
}

impl ShmScratch {
    fn create(
        shm: &wl_shm::WlShm,
        qh: &QueueHandle<AppState>,
        size: usize,
    ) -> Result<Self, CaptureError> {
        let cap = size.max(4096);
        let file = tempfile::tempfile().map_err(|e| CaptureError::InvalidBuffer(e.to_string()))?;
        file.set_len(
            u64::try_from(cap).map_err(|_| CaptureError::InvalidBuffer("len".to_string()))?,
        )
        .map_err(|e| CaptureError::InvalidBuffer(e.to_string()))?;
        // SAFETY: `file` is a freshly created private anonymous tempfile exclusively owned by
        // this process, sized to `cap`, and only written by the Wayland compositor during an
        // awaited screencopy roundtrip before we read from `mmap`.
        let mmap = unsafe { MmapMut::map_mut(&file) }
            .map_err(|e| CaptureError::InvalidBuffer(e.to_string()))?;
        let cap_i32 =
            i32::try_from(cap).map_err(|_| CaptureError::InvalidBuffer("shm > i32".to_string()))?;
        let pool = shm.create_pool(file.as_fd(), cap_i32, qh, ());
        Ok(Self {
            mmap,
            pool,
            capacity: cap,
        })
    }

    fn ensure_capacity(
        &mut self,
        shm: &wl_shm::WlShm,
        qh: &QueueHandle<AppState>,
        needed: usize,
    ) -> Result<(), CaptureError> {
        if needed <= self.capacity {
            return Ok(());
        }
        self.pool.destroy();
        *self = Self::create(shm, qh, needed)?;
        Ok(())
    }
}

impl Drop for ShmScratch {
    fn drop(&mut self) {
        self.pool.destroy();
    }
}

struct AppState {
    shm: Option<wl_shm::WlShm>,
    screencopy: Option<zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1>,
    screencopy_version: u32,
    xdg_output_mgr: Option<zxdg_output_manager_v1::ZxdgOutputManagerV1>,
    outputs: Vec<OutputInfo>,
    frame: FrameCaptureState,
}

impl AppState {
    fn new() -> Self {
        Self {
            shm: None,
            screencopy: None,
            screencopy_version: 0,
            xdg_output_mgr: None,
            outputs: Vec::new(),
            frame: FrameCaptureState::default(),
        }
    }

    fn bind_missing_xdg_outputs(&mut self, qh: &QueueHandle<Self>) {
        let Some(mgr) = self.xdg_output_mgr.as_ref() else {
            return;
        };
        for out in &mut self.outputs {
            if out.xdg_output.is_none() {
                let xdg = mgr.get_xdg_output(&out.wl_output, qh, out.global_name);
                out.xdg_output = Some(xdg);
            }
        }
    }

    fn best_output(&self, request: Rect) -> Option<(wl_output::WlOutput, Rect)> {
        let mut best: Option<(i64, wl_output::WlOutput, Rect)> = None;
        for out in &self.outputs {
            if let Some(clipped) = clip_to_output(request, out.logical_rect()) {
                let area = i64::from(clipped.width) * i64::from(clipped.height);
                if best.as_ref().is_none_or(|(b_area, _, _)| area > *b_area) {
                    best = Some((area, out.wl_output.clone(), clipped));
                }
            }
        }
        best.map(|(_, output, rect)| (output, rect))
    }
}

impl Dispatch<wl_registry::WlRegistry, ()> for AppState {
    fn event(
        state: &mut Self,
        registry: &wl_registry::WlRegistry,
        event: wl_registry::Event,
        (): &(),
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        match event {
            wl_registry::Event::Global {
                name,
                interface,
                version,
            } => match interface.as_str() {
                "wl_shm" => {
                    state.shm =
                        Some(registry.bind::<wl_shm::WlShm, _, _>(name, version.min(1), qh, ()));
                }
                "zwlr_screencopy_manager_v1" => {
                    let bound = version.min(3);
                    state.screencopy_version = bound;
                    state.screencopy = Some(
                        registry.bind::<zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1, _, _>(
                            name,
                            bound,
                            qh,
                            (),
                        ),
                    );
                }
                "zxdg_output_manager_v1" => {
                    state.xdg_output_mgr = Some(
                        registry.bind::<zxdg_output_manager_v1::ZxdgOutputManagerV1, _, _>(
                            name,
                            version.min(3),
                            qh,
                            (),
                        ),
                    );
                    state.bind_missing_xdg_outputs(qh);
                }
                "wl_output" => {
                    let wl_out =
                        registry.bind::<wl_output::WlOutput, _, _>(name, version.min(4), qh, name);
                    state.outputs.push(OutputInfo {
                        global_name: name,
                        wl_output: wl_out,
                        xdg_output: None,
                        logical_x: 0,
                        logical_y: 0,
                        logical_w: 0,
                        logical_h: 0,
                        mode_w: 0,
                        mode_h: 0,
                    });
                    state.bind_missing_xdg_outputs(qh);
                }
                _ => {}
            },
            wl_registry::Event::GlobalRemove { name } => {
                state.outputs.retain(|o| o.global_name != name);
            }
            _ => {}
        }
    }
}

impl Dispatch<wl_shm::WlShm, ()> for AppState {
    fn event(
        _: &mut Self,
        _: &wl_shm::WlShm,
        _: wl_shm::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<wl_shm_pool::WlShmPool, ()> for AppState {
    fn event(
        _: &mut Self,
        _: &wl_shm_pool::WlShmPool,
        _: wl_shm_pool::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<wl_buffer::WlBuffer, ()> for AppState {
    fn event(
        _: &mut Self,
        _: &wl_buffer::WlBuffer,
        _: wl_buffer::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1, ()> for AppState {
    fn event(
        _: &mut Self,
        _: &zwlr_screencopy_manager_v1::ZwlrScreencopyManagerV1,
        _: zwlr_screencopy_manager_v1::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<zxdg_output_manager_v1::ZxdgOutputManagerV1, ()> for AppState {
    fn event(
        _: &mut Self,
        _: &zxdg_output_manager_v1::ZxdgOutputManagerV1,
        _: zxdg_output_manager_v1::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}

impl Dispatch<wl_output::WlOutput, u32> for AppState {
    fn event(
        state: &mut Self,
        _: &wl_output::WlOutput,
        event: wl_output::Event,
        global_name: &u32,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        if let wl_output::Event::Mode {
            flags,
            width,
            height,
            ..
        } = event
            && let Some(out) = state
                .outputs
                .iter_mut()
                .find(|o| o.global_name == *global_name)
        {
            let is_current =
                matches!(flags, WEnum::Value(f) if f.contains(wl_output::Mode::Current));
            if is_current || out.mode_w == 0 {
                out.mode_w = width;
                out.mode_h = height;
            }
        }
    }
}

impl Dispatch<zxdg_output_v1::ZxdgOutputV1, u32> for AppState {
    fn event(
        state: &mut Self,
        _: &zxdg_output_v1::ZxdgOutputV1,
        event: zxdg_output_v1::Event,
        global_name: &u32,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let Some(out) = state
            .outputs
            .iter_mut()
            .find(|o| o.global_name == *global_name)
        else {
            return;
        };
        match event {
            zxdg_output_v1::Event::LogicalPosition { x, y } => {
                out.logical_x = x;
                out.logical_y = y;
            }
            zxdg_output_v1::Event::LogicalSize { width, height } => {
                out.logical_w = width;
                out.logical_h = height;
            }
            _ => {}
        }
    }
}

impl Dispatch<zwlr_screencopy_frame_v1::ZwlrScreencopyFrameV1, ()> for AppState {
    fn event(
        state: &mut Self,
        _: &zwlr_screencopy_frame_v1::ZwlrScreencopyFrameV1,
        event: zwlr_screencopy_frame_v1::Event,
        (): &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        match event {
            zwlr_screencopy_frame_v1::Event::Buffer {
                format: WEnum::Value(fmt),
                width,
                height,
                stride,
            } => {
                // Prefer standard 32-bit XRGB/ARGB/XBGR/ABGR formats.
                if matches!(
                    fmt,
                    wl_shm::Format::Xrgb8888
                        | wl_shm::Format::Argb8888
                        | wl_shm::Format::Xbgr8888
                        | wl_shm::Format::Abgr8888
                ) || state.frame.format.is_none()
                {
                    state.frame.format = Some(fmt);
                    state.frame.width = width;
                    state.frame.height = height;
                    state.frame.stride = stride;
                }
            }
            zwlr_screencopy_frame_v1::Event::BufferDone => {
                state.frame.phase = CapturePhase::BufferDone;
            }
            zwlr_screencopy_frame_v1::Event::Flags {
                flags: WEnum::Value(f),
            } => {
                state.frame.y_invert = f.contains(zwlr_screencopy_frame_v1::Flags::YInvert);
            }
            zwlr_screencopy_frame_v1::Event::Ready { .. } => {
                state.frame.phase = CapturePhase::Ready;
            }
            zwlr_screencopy_frame_v1::Event::Failed => {
                state.frame.phase = CapturePhase::Failed;
            }
            _ => {}
        }
    }
}

fn pixel_layout(format: wl_shm::Format) -> Result<PixelLayout, CaptureError> {
    match format {
        wl_shm::Format::Xrgb8888 | wl_shm::Format::Argb8888 => Ok(PixelLayout::Bgrx),
        wl_shm::Format::Xbgr8888 | wl_shm::Format::Abgr8888 => Ok(PixelLayout::Rgbx),
        other => Err(CaptureError::InvalidBuffer(format!(
            "unsupported wl_shm format {other:?}"
        ))),
    }
}

fn capture_region(
    state: &mut AppState,
    queue: &mut EventQueue<AppState>,
    qh: &QueueHandle<AppState>,
    scratch: &mut Option<ShmScratch>,
    req: CaptureRequest,
) -> Result<(Vec<u8>, u32, u32), CaptureError> {
    let Some(screencopy) = state.screencopy.clone() else {
        return Err(CaptureError::InvalidBuffer(
            "zwlr_screencopy_manager_v1 unavailable".to_string(),
        ));
    };
    let Some(shm) = state.shm.clone() else {
        return Err(CaptureError::InvalidBuffer(
            "wl_shm unavailable".to_string(),
        ));
    };
    let Some((output, clipped)) = state.best_output(req.rect) else {
        return Err(CaptureError::InvalidRegion(
            "region does not intersect any output".to_string(),
        ));
    };

    state.frame = FrameCaptureState::default();
    let frame = screencopy.capture_output_region(
        i32::from(req.pointer),
        &output,
        clipped.x,
        clipped.y,
        clipped.width,
        clipped.height,
        qh,
        (),
    );

    while state.frame.phase != CapturePhase::Failed {
        let ready = state.frame.format.is_some()
            && (state.screencopy_version < 3 || state.frame.phase == CapturePhase::BufferDone);
        if ready {
            break;
        }
        queue
            .roundtrip(state)
            .map_err(|e| CaptureError::InvalidBuffer(e.to_string()))?;
    }
    if state.frame.phase == CapturePhase::Failed {
        frame.destroy();
        return Err(CaptureError::InvalidBuffer(
            "screencopy failed before buffer".to_string(),
        ));
    }

    let Some(fmt) = state.frame.format else {
        frame.destroy();
        return Err(CaptureError::InvalidBuffer(
            "missing shm format".to_string(),
        ));
    };
    let layout = pixel_layout(fmt)?;
    let width = state.frame.width;
    let height = state.frame.height;
    let stride = state.frame.stride;
    let needed = usize::try_from(stride)
        .ok()
        .and_then(|s| usize::try_from(height).ok().and_then(|h| s.checked_mul(h)))
        .ok_or_else(|| CaptureError::InvalidBuffer("buffer size overflow".to_string()))?;

    let shm_buf = match scratch.as_mut() {
        Some(existing) => {
            existing.ensure_capacity(&shm, qh, needed)?;
            existing
        }
        None => scratch.insert(ShmScratch::create(&shm, qh, needed)?),
    };

    let w_i32 =
        i32::try_from(width).map_err(|_| CaptureError::InvalidBuffer("width".to_string()))?;
    let h_i32 =
        i32::try_from(height).map_err(|_| CaptureError::InvalidBuffer("height".to_string()))?;
    let s_i32 =
        i32::try_from(stride).map_err(|_| CaptureError::InvalidBuffer("stride".to_string()))?;
    let wl_buffer = shm_buf
        .pool
        .create_buffer(0, w_i32, h_i32, s_i32, fmt, qh, ());
    frame.copy(&wl_buffer);

    while state.frame.phase != CapturePhase::Ready && state.frame.phase != CapturePhase::Failed {
        queue
            .blocking_dispatch(state)
            .map_err(|e| CaptureError::InvalidBuffer(e.to_string()))?;
    }
    wl_buffer.destroy();
    frame.destroy();

    if state.frame.phase == CapturePhase::Failed {
        return Err(CaptureError::InvalidBuffer(
            "screencopy copy failed".to_string(),
        ));
    }

    encode_shm_to_jpeg(
        &shm_buf.mmap[..needed],
        FrameSpec {
            width,
            height,
            stride,
            layout,
            y_invert: state.frame.y_invert,
        },
        req.max_dim,
        JPEG_QUALITY,
    )
}

fn parse_capture_args(parts: &[&str]) -> Result<CaptureRequest, CaptureError> {
    if parts.len() != 7 {
        return Err(CaptureError::InvalidRegion(
            "expected: capture x y w h max_dim pointer".to_string(),
        ));
    }
    let parse_i32 = |s: &str| {
        s.parse::<i32>()
            .map_err(|_| CaptureError::InvalidRegion(format!("bad integer {s}")))
    };
    let rect = Rect {
        x: parse_i32(parts[1])?,
        y: parse_i32(parts[2])?,
        width: parse_i32(parts[3])?,
        height: parse_i32(parts[4])?,
    };
    let max_dim = parts[5]
        .parse::<u32>()
        .map_err(|_| CaptureError::InvalidRegion("bad max_dim".to_string()))?;
    let pointer = parts[6] == "1";
    Ok(CaptureRequest {
        rect,
        max_dim,
        pointer,
    })
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let conn = Connection::connect_to_env()?;
    let display = conn.display();
    let mut queue = conn.new_event_queue::<AppState>();
    let qh = queue.handle();
    let mut state = AppState::new();
    let _registry = display.get_registry(&qh, ());
    // Two roundtrips: first discovers globals & binds outputs, second delivers xdg_output geometry.
    queue.roundtrip(&mut state)?;
    queue.roundtrip(&mut state)?;

    let mut scratch: Option<ShmScratch> = None;
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());

    for line_res in stdin.lock().lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if trimmed == "quit" {
            break;
        }
        if trimmed == "ping" {
            writeln!(out, "PONG")?;
            out.flush()?;
            continue;
        }
        let parts: Vec<&str> = trimmed.split_whitespace().collect();
        if parts.first().copied() != Some("capture") {
            writeln!(out, "ERR unknown command")?;
            out.flush()?;
            continue;
        }
        match parse_capture_args(&parts)
            .and_then(|req| capture_region(&mut state, &mut queue, &qh, &mut scratch, req))
        {
            Ok((jpeg, w, h)) => {
                writeln!(out, "OK {w} {h} {}", jpeg.len())?;
                out.write_all(&jpeg)?;
                out.flush()?;
            }
            Err(err) => {
                writeln!(out, "ERR {err}")?;
                out.flush()?;
            }
        }
    }
    Ok(())
}

fn main() -> std::process::ExitCode {
    if let Err(err) = run() {
        eprintln!("tandem-capture: {err}");
        return std::process::ExitCode::FAILURE;
    }
    std::process::ExitCode::SUCCESS
}
