//! Small greyscale frames for judging (sync, blank and sharpness checks), with their picture types.

use anyhow::{Result, bail};

use crate::media::Media;
use crate::tools::{Tools, run};

/// Width of the frames FrameForge judges on.
pub const JUDGE_WIDTH: u32 = 480;

#[derive(Debug, Clone)]
pub struct Gray {
    pub width: usize,
    pub height: usize,
    pub data: Vec<u8>,
    pub pict_type: char,
}

/// How a window of frames is read: an optional filter before the frames are shrunk (field
/// matching, crop), and the size they are shrunk to.
#[derive(Debug, Clone)]
pub struct View {
    pub prefilter: Option<String>,
    pub width: u32,
    pub height: u32,
}

impl View {
    pub fn judge_size(width: u32, height: u32) -> (u32, u32) {
        let w = JUDGE_WIDTH.min(width);
        let h = ((height as f64 * w as f64 / width as f64 / 2.0).round() as u32 * 2).max(2);
        (w, h)
    }

    /// Frames the prefilter needs before the first one asked for (field matching looks back).
    fn lead(&self) -> usize {
        if self
            .prefilter
            .as_deref()
            .is_some_and(|f| f.contains("fieldmatch") || f.contains("yadif"))
        {
            2
        } else {
            0
        }
    }
}

/// `count` frames from `first`, as small greyscale images. Fewer come back at the end of the video.
pub fn window(tools: &Tools, media: &Media, first: usize, count: usize, view: &View) -> Result<Vec<Gray>> {
    let lead = view.lead().min(first);
    let start = first - lead;
    let total = count + lead;
    let mut chain = Vec::new();
    if let Some(pre) = &view.prefilter {
        chain.push(pre.clone());
    }
    chain.push("showinfo".to_string());
    chain.push(format!(
        "scale={}:{}:flags=bilinear,format=gray",
        view.width, view.height
    ));
    let out = run(tools
        .ffmpeg()
        .args([
            "-v",
            "info",
            "-ss",
            &format!("{:.6}", media.seek_time(start)),
            "-i",
        ])
        .arg(&media.path)
        .args(["-map", "0:v:0", "-an", "-sn", "-dn", "-fps_mode", "passthrough"])
        .args([
            "-frames:v",
            &total.to_string(),
            "-vf",
            &chain.join(","),
            "-f",
            "rawvideo",
            "-",
        ]))?;
    let size = (view.width * view.height) as usize;
    if size == 0 {
        bail!("empty judging size");
    }
    let types = parse_pict_types(&String::from_utf8_lossy(&out.stderr));
    let frames = out
        .stdout
        .chunks_exact(size)
        .enumerate()
        .skip(lead)
        .map(|(i, chunk)| Gray {
            width: view.width as usize,
            height: view.height as usize,
            data: chunk.to_vec(),
            pict_type: types.get(i).copied().unwrap_or('?'),
        })
        .collect();
    Ok(frames)
}

/// The `type:X` of each frame showinfo printed, in order.
pub fn parse_pict_types(stderr: &str) -> Vec<char> {
    stderr
        .lines()
        .filter(|l| l.contains("Parsed_showinfo") && l.contains(" n:"))
        .filter_map(|l| {
            let at = l.find(" type:")?;
            l[at + 6..].chars().next()
        })
        .collect()
}

/// Mean absolute difference, 0..255.
pub fn diff(a: &Gray, b: &Gray) -> f64 {
    let sum: u64 = a
        .data
        .iter()
        .zip(&b.data)
        .map(|(x, y)| x.abs_diff(*y) as u64)
        .sum();
    sum as f64 / a.data.len().max(1) as f64
}

/// Max minus min luma at or under which a frame is solid (black, white, one flat colour).
const BLANK_LUMA_RANGE: u8 = 6;

/// A solid frame: nothing to compare. Only the brightness spread counts: smooth gradients are low
/// in detail but are where banding shows, so they still make good comparisons.
pub fn is_blank(g: &Gray) -> bool {
    let (lo, hi) = g
        .data
        .iter()
        .fold((255u8, 0u8), |(lo, hi), &v| (lo.min(v), hi.max(v)));
    hi.saturating_sub(lo) <= BLANK_LUMA_RANGE
}

/// Squared Sobel gradient, averaged (0..1): detail and focus. Squared, a soft edge scores lower
/// than a crisp one of the same height, and fine grain counts for less than real edges.
pub fn edge_energy(g: &Gray) -> f64 {
    let (w, h) = (g.width, g.height);
    if w < 3 || h < 3 {
        return 0.0;
    }
    let p = |x: usize, y: usize| g.data[y * w + x] as i32;
    let mut sum = 0f64;
    for y in 1..h - 1 {
        for x in 1..w - 1 {
            let gx = p(x + 1, y - 1) + 2 * p(x + 1, y) + p(x + 1, y + 1)
                - p(x - 1, y - 1)
                - 2 * p(x - 1, y)
                - p(x - 1, y + 1);
            let gy = p(x - 1, y + 1) + 2 * p(x, y + 1) + p(x + 1, y + 1)
                - p(x - 1, y - 1)
                - 2 * p(x, y - 1)
                - p(x + 1, y - 1);
            let mag = ((gx * gx + gy * gy) as f64).sqrt().min(255.0);
            sum += (mag * mag / 64.0).min(255.0);
        }
    }
    sum / ((w - 2) * (h - 2)) as f64 / 255.0
}

/// How a frame change from the previous one (motion blur, cuts, flashes) costs a frame's score.
const MOTION_WEIGHT: f64 = 2.0;

/// How clean a frame is to compare on: detailed, in focus and still. Only comparable between
/// nearby frames.
pub fn sharpness(frame: &Gray, previous: &Gray) -> f64 {
    edge_energy(frame) - MOTION_WEIGHT * diff(frame, previous) / 255.0
}
