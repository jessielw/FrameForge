//! Writing the PNG sets.
//!
//! Layout (kept from FrameForge 1.x, callers rely on it):
//!     <output>/img_comparison/01a_source__<frame>.png, 01b_encode__<frame>.png, 02a_..., ...
//!     <output>/img_selected/                       (empty, for the caller's picks)
//!     <output>/img_sync/01b_encode__<frame>.png     (reference encode frames)
//!     <output>/img_sync/sync1|sync2/NNa_source__<frame>.png   (source frames around each reference)

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{Context, Result};

use crate::dovi::Rpu;
use crate::media::{Media, Seek};
use crate::options::Crop;
use crate::tools::{Tools, run, run_with_input};

pub const COMPARISON_DIR: &str = "img_comparison";
pub const SELECTED_DIR: &str = "img_selected";
pub const SYNC_DIR: &str = "img_sync";
pub const SYNC_SUBDIRS: [&str; 2] = ["sync1", "sync2"];
pub const SYNC_RADIUS: i64 = 5;

/// The old fpng levels: 0 fast, 1 slow (default), 2 uncompressed -> zlib levels.
pub fn png_level(compression: u8) -> u8 {
    match compression {
        0 => 1,
        2 => 0,
        _ => 6,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Side {
    Source,
    Encode,
}

#[derive(Debug, Clone)]
pub struct ImageJob {
    pub side: Side,
    pub frame: usize,
    pub path: PathBuf,
    pub text: String,
    pub style: String,
    /// The progress event's `kind`: the image's folder name.
    pub kind: String,
}

/// How one side's frames become RGB images.
#[derive(Debug, Clone)]
pub struct SideChain {
    /// Filters that need neighbouring frames (field matching); the frame is then selected.
    pub prefilter: Option<String>,
    /// Crop, resize, colour conversion / tone mapping, ending in rgb24.
    pub filters: String,
    pub width: u32,
    pub height: u32,
}

fn zscale_matrix(m: &Media) -> &'static str {
    match m.matrix.as_deref() {
        Some("bt709") => "709",
        Some("smpte170m") => "170m",
        Some("bt470bg") => "470bg",
        Some("bt2020nc") => "2020_ncl",
        Some("bt2020c") => "2020_cl",
        Some("smpte240m") => "240m",
        Some("fcc") => "fcc",
        _ if m.width > 1024 || m.height > 576 => "709",
        _ => "170m",
    }
}

fn zscale_range(m: &Media) -> &'static str {
    if m.range.as_deref() == Some("pc") {
        "full"
    } else {
        "limited"
    }
}

/// Crop, resize to (`width`, `height`) and convert to rgb24, tone mapping PQ to SDR when asked.
pub fn side_chain(
    m: &Media,
    prefilter: Option<String>,
    crop: &Crop,
    width: u32,
    height: u32,
    tone_map: bool,
) -> SideChain {
    let mut parts = Vec::new();
    if crop.any() {
        parts.push(crop.filter(m.width, m.height));
    }
    let (cw, ch) = crop.size(m.width, m.height);
    let resize = if (cw, ch) != (width, height) {
        format!("w={width}:h={height}:filter=spline36:")
    } else {
        String::new()
    };
    let input = if m.dovi_reshape {
        // dovi.rs hands over PQ BT.2020 RGB
        parts.push("format=gbrp16le".into());
        "matrixin=gbr:rangein=full:m=gbr".to_string()
    } else {
        format!("matrixin={}:rangein={}", zscale_matrix(m), zscale_range(m))
    };
    if tone_map {
        parts.push(format!(
            "zscale={resize}{input}:transferin=smpte2084:primariesin={0}:t=linear:npl=100:p={0}",
            if m.primaries.as_deref() == Some("bt709") {
                "709"
            } else {
                "2020"
            }
        ));
        parts.push("format=gbrpf32le,zscale=p=709,tonemap=hable:desat=0".into());
        parts.push("zscale=t=709:dither=error_diffusion,format=gbrp".into());
    } else {
        parts.push(format!(
            "zscale={resize}{input}:transferin=709:transfer=709:primariesin=709:primaries=709:dither=error_diffusion,format=gbrp"
        ));
    }
    parts.push("format=rgb24".into());
    SideChain {
        prefilter,
        filters: parts.join(","),
        width,
        height,
    }
}

/// An ASS script with one line of `text` (lines split on '\n') over the whole image.
fn ass_script(text: &str, style: &str, width: u32, height: u32) -> String {
    let text = text.replace('{', "(").replace('}', ")").replace('\n', "\\N");
    format!(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\n\
         ScaledBorderAndShadow: yes\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, \
         SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, \
         Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n\
         Style: Default,{style}\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, \
         MarginV, Effect, Text\nDialogue: 0,0:00:00.00,9:59:59.99,Default,,0,0,0,,{text}\n"
    )
}

pub struct Renderer<'a> {
    pub tools: &'a Tools,
    pub source: &'a Media,
    pub encode: &'a Media,
    pub source_chain: SideChain,
    pub encode_chain: SideChain,
    /// Where the label scripts are written (ffmpeg runs here, so the `ass` filter gets a bare name).
    pub labels: PathBuf,
    pub png_level: u8,
}

impl Renderer<'_> {
    pub fn write(&self, index: usize, job: &ImageJob) -> Result<()> {
        let (media, chain) = match job.side {
            Side::Source => (self.source, &self.source_chain),
            Side::Encode => (self.encode, &self.encode_chain),
        };
        let label = format!("{index:04}.ass");
        fs::write(
            self.labels.join(&label),
            ass_script(&job.text, &job.style, chain.width, chain.height),
        )
        .context("could not write a label script")?;
        let lead = if chain.prefilter.is_some() {
            job.frame.min(2)
        } else {
            0
        };
        let Seek { ss, trim } = media.seek(self.tools, job.frame - lead)?;
        let mut vf: Vec<String> = trim.into_iter().collect();
        if let Some(pre) = &chain.prefilter {
            vf.push(pre.clone());
            vf.push(format!("select=eq(n\\,{lead})"));
        }
        let mut cmd = self.tools.ffmpeg();
        cmd.current_dir(&self.labels);
        let pixels = if media.dovi_reshape {
            // Decode the frame and its RPU, reshape it here, and feed the result to the second ffmpeg.
            vf.push("showinfo=checksum=0,format=yuv444p16le".into());
            let decoded = run(self
                .tools
                .ffmpeg()
                .args(["-v", "info", "-nostats", "-ss", &ss, "-i"])
                .arg(&media.path)
                .args(["-map", "0:v:0", "-an", "-sn", "-dn", "-fps_mode", "passthrough"])
                .args(["-vf", &vf.join(","), "-frames:v", "1", "-f", "rawvideo", "-"]))
            .with_context(|| format!("could not decode frame {}", job.frame))?;
            let rpu = Rpu::from_showinfo(&String::from_utf8_lossy(&decoded.stderr))
                .with_context(|| format!("Dolby Vision frame {}", job.frame))?;
            let rgb = rpu.convert(&decoded.stdout, media.width as usize, media.height as usize)?;
            vf.clear();
            cmd.args(["-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb48le"])
                .args(["-s", &format!("{}x{}", media.width, media.height), "-i", "-"]);
            Some(rgb)
        } else {
            cmd.args(["-v", "error", "-ss", &ss, "-i"]).arg(&media.path);
            None
        };
        vf.push(chain.filters.clone());
        vf.push(format!("ass=filename={label}"));
        cmd.args([
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-fps_mode",
            "passthrough",
            "-vf",
            &vf.join(","),
        ])
        .args([
            "-frames:v",
            "1",
            "-c:v",
            "png",
            "-compression_level",
            &self.png_level.to_string(),
        ])
        .args(["-update", "1", "-y"])
        .arg(&job.path);
        match pixels {
            Some(rgb) => run_with_input(&mut cmd, &rgb),
            None => run(&mut cmd),
        }
        .with_context(|| format!("could not write {}", job.path.display()))?;
        if !job.path.is_file() {
            anyhow::bail!(
                "ffmpeg wrote no image for frame {} ({})",
                job.frame,
                job.path.display()
            );
        }
        Ok(())
    }
}

pub struct Layout {
    pub root: PathBuf,
}

impl Layout {
    pub fn comparison(&self) -> PathBuf {
        self.root.join(COMPARISON_DIR)
    }
    pub fn selected(&self) -> PathBuf {
        self.root.join(SELECTED_DIR)
    }
    pub fn sync(&self) -> PathBuf {
        self.root.join(SYNC_DIR)
    }
    pub fn labels(&self) -> PathBuf {
        self.root.join(".labels")
    }

    pub fn create(&self, with_sync: bool) -> Result<()> {
        fs::create_dir_all(self.comparison())?;
        fs::create_dir_all(self.selected())?;
        fs::create_dir_all(self.labels())?;
        if with_sync {
            for sub in SYNC_SUBDIRS {
                fs::create_dir_all(self.sync().join(sub))?;
            }
        }
        Ok(())
    }
}

/// A hidden working folder inside the output folder (same drive: the final move is a rename).
pub fn staging_dir(output: &Path) -> Result<Layout> {
    fs::create_dir_all(output).with_context(|| format!("could not create {}", output.display()))?;
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos());
    let root = output.join(format!(".frameforge-{}-{stamp:x}", std::process::id()));
    fs::create_dir_all(&root)?;
    Ok(Layout { root })
}

/// Replace the output's image folders with the staged ones, then drop the staging folder.
pub fn publish(staged: &Layout, output: &Path, log: &dyn Fn(&str)) -> Result<()> {
    let _ = fs::remove_dir_all(staged.labels());
    for name in [COMPARISON_DIR, SELECTED_DIR, SYNC_DIR] {
        let target = output.join(name);
        if target.exists() {
            let _ = fs::remove_dir_all(&target);
        }
    }
    let mut items: Vec<PathBuf> = fs::read_dir(&staged.root)?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .collect();
    items.sort();
    for item in items {
        let target = output.join(item.file_name().unwrap_or_default());
        let mut attempt = 0;
        loop {
            attempt += 1;
            let result = if target.exists() {
                // A folder the caller pre-created (and an Explorer window may hold open).
                fs::read_dir(&item)?
                    .filter_map(|e| e.ok())
                    .try_for_each(|child| fs::rename(child.path(), target.join(child.file_name())))
            } else {
                fs::rename(&item, &target)
            };
            match result {
                Ok(()) => break,
                Err(e) if attempt < 10 && e.kind() == std::io::ErrorKind::PermissionDenied => {
                    log(&format!(
                        "Permission denied moving {}, retrying in 3 seconds (close files/folders/terminals open in '{}')...",
                        item.file_name().unwrap_or_default().to_string_lossy(),
                        output.display()
                    ));
                    std::thread::sleep(Duration::from_secs(3));
                }
                Err(e) => return Err(e).with_context(|| format!("could not move {}", item.display())),
            }
        }
    }
    let _ = fs::remove_dir_all(&staged.root);
    Ok(())
}

pub fn discard(staged: &Layout) {
    let _ = fs::remove_dir_all(&staged.root);
}
