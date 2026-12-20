//! The `frameforge` command.
//!
//!     frameforge --source SRC --encode ENC [options]     generate a comparison set
//!     frameforge doctor                                  check ffmpeg and its filters
//!
//! FrameForge 2.x's flags keep their meaning. The indexing flags (--indexer, --source-indexer,
//! --*-index-path, --index-dir, --plugin-dir) are still accepted, and ignored: nothing is indexed.

mod doctor;
mod dovi;
mod grab;
mod media;
mod options;
mod picks;
mod pipeline;
mod progress;
mod render;
mod sync;
mod tools;
mod videoforge;

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;

use options::{AdvancedResize, CompareOptions, Crop, FieldFilter, SubtitleStyle, SyncImages, ToneMap};
use progress::{ProgressFormat, Reporter};

fn color(value: &str) -> Result<String, String> {
    options::hex_to_ass(value)
        .map(|_| value.to_string())
        .map_err(|e| e.to_string())
}

/// `--frames` pairs as one value (clap would read a bare Vec as a repeatable flag).
#[derive(Debug, Clone)]
struct FramePairs(Vec<(usize, usize)>);

fn frame_pairs(value: &str) -> Result<FramePairs, String> {
    options::parse_frame_pairs(value)
        .map(FramePairs)
        .map_err(|e| e.to_string())
}

#[derive(Parser, Debug)]
#[command(
    name = "FrameForge",
    about = "Frame-accurate source vs encode comparison screenshots (FFmpeg).",
    after_help = "Run `frameforge doctor` to check ffmpeg and its filters.",
    disable_version_flag = true
)]
struct Args {
    /// Print the version
    #[arg(short = 'v', long = "version")]
    version: bool,

    // --- input/output
    /// Source (reference) video
    #[arg(long, help_heading = "Input/output")]
    source: Option<PathBuf>,
    /// Encoded video
    #[arg(long, help_heading = "Input/output")]
    encode: Option<PathBuf>,
    /// Output folder (default: <encode>_images next to the encode)
    #[arg(long, help_heading = "Input/output")]
    image_dir: Option<PathBuf>,
    /// Progress output: text, or json (one event per line)
    #[arg(long, value_enum, default_value_t = ProgressFormat::Text, help_heading = "Input/output")]
    progress: ProgressFormat,
    /// ffmpeg to use (default: next to FrameForge, else PATH)
    #[arg(long, help_heading = "Input/output")]
    ffmpeg: Option<PathBuf>,
    /// ffprobe to use (default: next to ffmpeg, else PATH)
    #[arg(long, help_heading = "Input/output")]
    ffprobe: Option<PathBuf>,
    /// ffmpeg processes run at once (default: half the CPU threads, at most 6)
    #[arg(long, value_parser = clap::value_parser!(u32).range(1..=64), help_heading = "Input/output")]
    workers: Option<u32>,

    // --- sync
    /// How the source is matched to the encode's frames: auto (the encode's VideoForge job, else
    /// inferred from frame counts), none, ivtc (field matching), select-even, assume-fps, deinterlace
    #[arg(long, value_enum, default_value_t = FieldFilter::Auto, help_heading = "Sync")]
    field_filter: FieldFilter,
    /// Ignore VideoForge job records next to the source
    #[arg(long, help_heading = "Sync")]
    no_videoforge: bool,
    /// Skip the picture comparison that confirms the sync
    #[arg(long, help_heading = "Sync")]
    no_verify_sync: bool,
    /// When to write the img_sync images: always, auto (only when the sync check is inconclusive), never
    #[arg(long, value_enum, default_value_t = SyncImages::Always, help_heading = "Sync")]
    sync_images: SyncImages,
    /// Frames added to the source frame numbers (e.g. --re-sync=-3)
    #[arg(
        long,
        default_value_t = 0,
        allow_negative_numbers = true,
        help_heading = "Sync"
    )]
    re_sync: i64,
    /// Read every frame's timestamp instead of computing them (variable frame rate, broken timestamps)
    #[arg(long, help_heading = "Sync")]
    exact_timestamps: bool,

    // --- frames
    /// Exact source:encode frame pairs (e.g. 1500:1500:3000:3001); disables sync images
    #[arg(long, value_parser = frame_pairs, help_heading = "Frames")]
    frames: Option<FramePairs>,
    /// Comparisons to generate
    #[arg(long, default_value_t = 20, value_parser = clap::value_parser!(u32).range(1..=1000), help_heading = "Frames")]
    comparison_count: u32,
    /// Move each pick to the sharpest, stillest frame within half a second (judged on the source)
    #[arg(long, help_heading = "Frames")]
    smart_picks: bool,
    /// Percent of the encode skipped at the start
    #[arg(long, default_value_t = 12, value_parser = clap::value_parser!(u32).range(0..=100), help_heading = "Frames")]
    start_trim: u32,
    /// Percent of the encode skipped at the end
    #[arg(long, default_value_t = 12, value_parser = clap::value_parser!(u32).range(0..=100), help_heading = "Frames")]
    end_trim: u32,
    /// Seed for the random frame picks
    #[arg(long, help_heading = "Frames")]
    seed: Option<u64>,

    // --- image
    /// Source crop, left
    #[arg(long, default_value_t = 0, help_heading = "Image")]
    left_crop: u32,
    /// Source crop, right
    #[arg(long, default_value_t = 0, help_heading = "Image")]
    right_crop: u32,
    /// Source crop, top
    #[arg(long, default_value_t = 0, help_heading = "Image")]
    top_crop: u32,
    /// Source crop, bottom
    #[arg(long, default_value_t = 0, help_heading = "Image")]
    bottom_crop: u32,
    /// Advanced resize: src_left (rounded to whole pixels)
    #[arg(long, default_value_t = 0.0, help_heading = "Image")]
    adv_resize_left: f64,
    /// Advanced resize: taken off the right
    #[arg(long, default_value_t = 0.0, help_heading = "Image")]
    adv_resize_right: f64,
    /// Advanced resize: src_top
    #[arg(long, default_value_t = 0.0, help_heading = "Image")]
    adv_resize_top: f64,
    /// Advanced resize: taken off the bottom
    #[arg(long, default_value_t = 0.0, help_heading = "Image")]
    adv_resize_bottom: f64,
    /// Tone map HDR to SDR: auto (when the video is PQ), on, or off; bare --tone-map forces on
    #[arg(long, value_enum, num_args = 0..=1, default_value_t = ToneMap::Auto, default_missing_value = "on", help_heading = "Image")]
    tone_map: ToneMap,
    /// Same as --tone-map off
    #[arg(long, help_heading = "Image")]
    no_tone_map: bool,
    /// PNG compression: 0 fast, 1 slow (default), 2 none
    #[arg(long, default_value_t = 1, value_parser = clap::value_parser!(u8).range(0..=2), help_heading = "Image")]
    png_compression: u8,

    // --- titles
    /// Title on the source images
    #[arg(long, default_value = "Source", help_heading = "Titles")]
    source_sub_title: String,
    /// Title on the encode images
    #[arg(long, default_value = "Encode", help_heading = "Titles")]
    encode_sub_title: String,
    /// Text color, e.g. "#fff000"
    #[arg(long, value_parser = color, help_heading = "Titles")]
    sub_color: Option<String>,
    #[arg(long, value_parser = color, help_heading = "Titles")]
    sub_secondary_color: Option<String>,
    #[arg(long, value_parser = color, help_heading = "Titles")]
    sub_outline_color: Option<String>,
    #[arg(long, value_parser = color, help_heading = "Titles")]
    sub_back_color: Option<String>,
    /// Font size
    #[arg(long, default_value_t = 20, help_heading = "Titles")]
    sub_size: u32,
    /// Numpad position (7 top left)
    #[arg(long, default_value_t = 7, value_parser = clap::value_parser!(u8).range(1..=9), help_heading = "Titles")]
    sub_alignment: u8,
    /// Font
    #[arg(long, default_value = "Segoe UI", help_heading = "Titles")]
    sub_font_name: String,
    #[arg(long, default_value_t = 1, value_parser = clap::value_parser!(u8).range(0..=1), help_heading = "Titles")]
    sub_bold: u8,
    #[arg(long, default_value_t = 0, value_parser = clap::value_parser!(u8).range(0..=1), help_heading = "Titles")]
    sub_italic: u8,
    #[arg(long, default_value_t = 0, value_parser = clap::value_parser!(u8).range(0..=1), help_heading = "Titles")]
    sub_underline: u8,
    #[arg(long, default_value_t = 0, value_parser = clap::value_parser!(u8).range(0..=1), help_heading = "Titles")]
    sub_strikeout: u8,
    #[arg(long, default_value_t = 100, value_parser = clap::value_parser!(u32).range(1..=100), help_heading = "Titles")]
    sub_scale_x: u32,
    #[arg(long, default_value_t = 100, value_parser = clap::value_parser!(u32).range(1..=100), help_heading = "Titles")]
    sub_scale_y: u32,
    #[arg(
        long,
        default_value_t = 0,
        allow_negative_numbers = true,
        help_heading = "Titles"
    )]
    sub_spacing: i32,
    /// 0 off, 1 outline, 3 opaque box
    #[arg(long, default_value = "0", value_parser = ["0", "1", "3"], help_heading = "Titles")]
    sub_border_style: String,
    #[arg(long, default_value_t = 1, help_heading = "Titles")]
    sub_outline_width: u32,
    #[arg(long, default_value_t = 0, help_heading = "Titles")]
    sub_shadow_depth: u32,
    #[arg(long, default_value_t = 10, help_heading = "Titles")]
    sub_left_margin: u32,
    #[arg(long, default_value_t = 10, help_heading = "Titles")]
    sub_right_margin: u32,
    #[arg(long, default_value_t = 10, help_heading = "Titles")]
    sub_vertical_margin: u32,

    // --- accepted for FrameForge 2.x callers, ignored (nothing is indexed)
    #[arg(long, hide = true)]
    indexer: Option<String>,
    #[arg(long, hide = true)]
    source_indexer: Option<String>,
    #[arg(long, hide = true)]
    source_index_path: Option<PathBuf>,
    #[arg(long, hide = true)]
    encode_index_path: Option<PathBuf>,
    #[arg(long, hide = true)]
    index_dir: Option<PathBuf>,
    #[arg(long, hide = true)]
    plugin_dir: Vec<PathBuf>,
}

impl Args {
    fn options(self) -> CompareOptions {
        CompareOptions {
            source: self.source.unwrap_or_default(),
            encode: self.encode.unwrap_or_default(),
            image_dir: self.image_dir,
            frames: self.frames.map(|f| f.0),
            comparison_count: self.comparison_count as usize,
            smart_picks: self.smart_picks,
            start_trim: self.start_trim,
            end_trim: self.end_trim,
            seed: self.seed,
            crop: Crop {
                left: self.left_crop,
                right: self.right_crop,
                top: self.top_crop,
                bottom: self.bottom_crop,
            },
            advanced_resize: AdvancedResize {
                left: self.adv_resize_left,
                right: self.adv_resize_right,
                top: self.adv_resize_top,
                bottom: self.adv_resize_bottom,
            },
            tone_map: if self.no_tone_map {
                ToneMap::Off
            } else {
                self.tone_map
            },
            field_filter: self.field_filter,
            use_videoforge: !self.no_videoforge,
            verify_sync: !self.no_verify_sync,
            sync_images: self.sync_images,
            re_sync: self.re_sync,
            png_compression: self.png_compression,
            source_title: self.source_sub_title,
            encode_title: self.encode_sub_title,
            style: SubtitleStyle {
                font_name: self.sub_font_name,
                size: self.sub_size,
                color: self.sub_color,
                secondary_color: self.sub_secondary_color,
                outline_color: self.sub_outline_color,
                back_color: self.sub_back_color,
                bold: self.sub_bold,
                italic: self.sub_italic,
                underline: self.sub_underline,
                strikeout: self.sub_strikeout,
                scale_x: self.sub_scale_x,
                scale_y: self.sub_scale_y,
                spacing: self.sub_spacing,
                border_style: self.sub_border_style.parse().unwrap_or(0),
                outline_width: self.sub_outline_width,
                shadow_depth: self.sub_shadow_depth,
                alignment: self.sub_alignment,
                left_margin: self.sub_left_margin,
                right_margin: self.sub_right_margin,
                vertical_margin: self.sub_vertical_margin,
            },
            exact_timestamps: self.exact_timestamps,
            workers: self.workers.map_or_else(tools::default_workers, |w| w as usize),
        }
    }
}

/// `doctor [--ffmpeg PATH] [--ffprobe PATH]`
fn run_doctor(args: &[String]) -> ExitCode {
    let mut ffmpeg = None;
    let mut ffprobe = None;
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--ffmpeg" => ffmpeg = it.next().map(PathBuf::from),
            "--ffprobe" => ffprobe = it.next().map(PathBuf::from),
            _ => {}
        }
    }
    ExitCode::from(doctor::doctor(ffmpeg, ffprobe) as u8)
}

fn main() -> ExitCode {
    let argv: Vec<String> = std::env::args().collect();
    if argv.get(1).map(String::as_str) == Some("doctor") {
        return run_doctor(&argv[2..]);
    }
    if argv.len() == 1 {
        let _ = <Args as clap::CommandFactory>::command().print_help();
        return ExitCode::from(1);
    }
    let args = Args::parse();
    if args.version {
        println!("FrameForge v{}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    let report_fmt = args.progress;
    let mut report = Reporter::new(report_fmt);
    if args.source.is_none() || args.encode.is_none() {
        report.error("Both --source and --encode are needed (see --help)");
        return ExitCode::from(2);
    }
    let tools = match tools::Tools::locate(args.ffmpeg.clone(), args.ffprobe.clone()) {
        Ok(t) => t,
        Err(e) => {
            report.error(&e.to_string());
            return ExitCode::from(1);
        }
    };
    match pipeline::run(args.options(), &tools, &mut report) {
        Ok(output) => {
            report.done(&output);
            ExitCode::SUCCESS
        }
        Err(e) => {
            report.error(&format!("{e:#}"));
            ExitCode::from(1)
        }
    }
}
