//! The settings of one comparison run.

use std::path::PathBuf;

use anyhow::{Result, bail};

#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
pub enum FieldFilter {
    Auto,
    None,
    Ivtc,
    SelectEven,
    AssumeFps,
    Deinterlace,
}

impl FieldFilter {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Auto => "auto",
            Self::None => "none",
            Self::Ivtc => "ivtc",
            Self::SelectEven => "select-even",
            Self::AssumeFps => "assume-fps",
            Self::Deinterlace => "deinterlace",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
pub enum ToneMap {
    Auto,
    On,
    Off,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
pub enum SyncImages {
    Always,
    Auto,
    Never,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Crop {
    pub left: u32,
    pub right: u32,
    pub top: u32,
    pub bottom: u32,
}

impl Crop {
    pub fn any(&self) -> bool {
        self.left + self.right + self.top + self.bottom > 0
    }

    pub fn size(&self, width: u32, height: u32) -> (u32, u32) {
        (
            width.saturating_sub(self.left + self.right),
            height.saturating_sub(self.top + self.bottom),
        )
    }

    pub fn filter(&self, width: u32, height: u32) -> String {
        let (w, h) = self.size(width, height);
        format!("crop={w}:{h}:{}:{}", self.left, self.top)
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct AdvancedResize {
    pub left: f64,
    pub right: f64,
    pub top: f64,
    pub bottom: f64,
}

impl AdvancedResize {
    pub fn any(&self) -> bool {
        self.left != 0.0 || self.right != 0.0 || self.top != 0.0 || self.bottom != 0.0
    }
}

/// `#RRGGBB` -> ASS `&HBBGGRR`.
pub fn hex_to_ass(hex: &str) -> Result<String> {
    let v = hex.trim().trim_start_matches('#');
    if v.len() != 6 || u32::from_str_radix(v, 16).is_err() {
        bail!("expected a #RRGGBB color, got {hex:?}");
    }
    Ok(format!("&H{}{}{}", &v[4..6], &v[2..4], &v[0..2]).to_uppercase())
}

/// The ASS style of the text burned onto each image.
#[derive(Debug, Clone)]
pub struct SubtitleStyle {
    pub font_name: String,
    pub size: u32,
    pub color: Option<String>,
    pub secondary_color: Option<String>,
    pub outline_color: Option<String>,
    pub back_color: Option<String>,
    pub bold: u8,
    pub italic: u8,
    pub underline: u8,
    pub strikeout: u8,
    pub scale_x: u32,
    pub scale_y: u32,
    pub spacing: i32,
    pub border_style: u8,
    pub outline_width: u32,
    pub shadow_depth: u32,
    pub alignment: u8,
    pub left_margin: u32,
    pub right_margin: u32,
    pub vertical_margin: u32,
}

fn ass_color(c: &Option<String>, default: &str) -> String {
    c.as_deref()
        .and_then(|c| hex_to_ass(c).ok())
        .unwrap_or_else(|| default.to_string())
}

impl SubtitleStyle {
    /// The fields after `Style: Name,` (Font, Size, colours, flags, scale, spacing, angle,
    /// border style, outline, shadow, alignment, margins, encoding).
    pub fn ass(&self) -> String {
        format!(
            "{},{},{},{},{},{},{},{},{},{},{},{},{},0,{},{},{},{},{},{},{},1",
            self.font_name,
            self.size,
            ass_color(&self.color, "&H14FF39"),
            ass_color(&self.secondary_color, "&H00000000"),
            ass_color(&self.outline_color, "&H00000000"),
            ass_color(&self.back_color, "&H00000000"),
            if self.bold != 0 { -1 } else { 0 },
            if self.italic != 0 { -1 } else { 0 },
            if self.underline != 0 { -1 } else { 0 },
            if self.strikeout != 0 { -1 } else { 0 },
            self.scale_x,
            self.scale_y,
            self.spacing,
            self.border_style,
            self.outline_width,
            self.shadow_depth,
            self.alignment,
            self.left_margin,
            self.right_margin,
            self.vertical_margin,
        )
    }

    /// The fixed style of the sync labels (bigger, green, outlined).
    pub fn sync_ass(&self, alignment: u8) -> String {
        format!(
            "{},{},&H31FF31,&H00000000,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,1,0,{alignment},10,10,10,1",
            self.font_name,
            self.size + 5
        )
    }
}

#[derive(Debug, Clone)]
pub struct CompareOptions {
    pub source: PathBuf,
    pub encode: PathBuf,
    pub image_dir: Option<PathBuf>,
    pub frames: Option<Vec<(usize, usize)>>,
    pub comparison_count: usize,
    pub smart_picks: bool,
    pub start_trim: u32,
    pub end_trim: u32,
    pub seed: Option<u64>,
    pub crop: Crop,
    pub advanced_resize: AdvancedResize,
    pub tone_map: ToneMap,
    pub field_filter: FieldFilter,
    pub use_videoforge: bool,
    pub verify_sync: bool,
    pub sync_images: SyncImages,
    pub re_sync: i64,
    pub png_compression: u8,
    pub source_title: String,
    pub encode_title: String,
    pub style: SubtitleStyle,
    pub exact_timestamps: bool,
    pub workers: usize,
}

impl CompareOptions {
    pub fn output_dir(&self) -> PathBuf {
        if let Some(dir) = &self.image_dir {
            return dir.clone();
        }
        let stem = self.encode.file_stem().unwrap_or_default().to_string_lossy();
        self.encode
            .parent()
            .unwrap_or(std::path::Path::new("."))
            .join(format!("{stem}_images"))
    }
}

/// `--frames` text `s1:e1:s2:e2...` -> [(s1, e1), (s2, e2), ...].
pub fn parse_frame_pairs(value: &str) -> Result<Vec<(usize, usize)>> {
    let parts: Vec<&str> = value.split(':').map(str::trim).collect();
    if parts.is_empty()
        || !parts
            .iter()
            .all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
    {
        bail!("expected source:encode frame pairs, e.g. 1500:1500:3000:3001");
    }
    if !parts.len().is_multiple_of(2) {
        bail!("frames come in source:encode pairs (an even count of numbers)");
    }
    let nums: Vec<usize> = parts.iter().map(|p| p.parse().unwrap_or(0)).collect();
    Ok(nums.chunks(2).map(|c| (c[0], c[1])).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hex_colors_become_ass_bgr() {
        assert_eq!(hex_to_ass("#fff000").unwrap(), "&H00F0FF");
        assert_eq!(hex_to_ass("123456").unwrap(), "&H563412");
        assert!(hex_to_ass("#12345").is_err());
        assert!(hex_to_ass("#zzzzzz").is_err());
    }

    #[test]
    fn frame_pairs_parse() {
        assert_eq!(
            parse_frame_pairs("1500:1500:3000:3001").unwrap(),
            vec![(1500, 1500), (3000, 3001)]
        );
        assert!(parse_frame_pairs("1:2:3").is_err());
        assert!(parse_frame_pairs("1:-2").is_err());
        assert!(parse_frame_pairs("").is_err());
    }

    #[test]
    fn crop_filter_and_size() {
        let c = Crop {
            left: 0,
            right: 0,
            top: 276,
            bottom: 276,
        };
        assert!(c.any());
        assert_eq!(c.size(3840, 2160), (3840, 1608));
        assert_eq!(c.filter(3840, 2160), "crop=3840:1608:0:276");
        assert!(!Crop::default().any());
    }
}
