//! `frameforge doctor`: is ffmpeg there, and does it have the filters FrameForge uses?

use std::path::PathBuf;

use crate::tools::{Tools, run};

/// Filters FrameForge needs, and what each is for.
const FILTERS: [(&str, &str); 8] = [
    ("zscale", "colour conversion, resizing, tone mapping (libzimg)"),
    ("tonemap", "HDR to SDR"),
    ("ass", "image titles (libass)"),
    ("fieldmatch", "IVTC"),
    ("yadif", "deinterlacing"),
    ("showinfo", "picture types"),
    ("crop", "cropping"),
    ("select", "frame selection"),
];

pub fn doctor(ffmpeg: Option<PathBuf>, ffprobe: Option<PathBuf>) -> i32 {
    println!("FrameForge v{}", env!("CARGO_PKG_VERSION"));
    let tools = match Tools::locate(ffmpeg, ffprobe) {
        Ok(t) => t,
        Err(e) => {
            println!("FAIL  {e}");
            return 1;
        }
    };
    let mut ok = true;
    for (name, path, mut cmd) in [
        ("ffmpeg", &tools.ffmpeg, tools.ffmpeg()),
        ("ffprobe", &tools.ffprobe, tools.ffprobe()),
    ] {
        match run(cmd.arg("-version")) {
            Ok(out) => {
                let text = String::from_utf8_lossy(&out.stdout);
                let first = text.lines().next().unwrap_or("").to_string();
                println!("ok    {name}: {} ({first})", path.display());
            }
            Err(e) => {
                ok = false;
                println!("FAIL  {name}: {} ({e})", path.display());
            }
        }
    }
    let filters = run(tools.ffmpeg().arg("-filters"))
        .map(|o| String::from_utf8_lossy(&o.stdout).into_owned())
        .unwrap_or_default();
    let has = |name: &str| filters.lines().any(|l| l.split_whitespace().nth(1) == Some(name));
    for (name, purpose) in FILTERS {
        if has(name) {
            println!("ok    filter {name}");
        } else {
            ok = false;
            println!("FAIL  filter {name} missing: {purpose}");
        }
    }
    if has("libplacebo") {
        println!("ok    filter libplacebo (optional)");
    }
    if ok {
        println!("\nAll good.");
        0
    } else {
        println!("\nUse an ffmpeg build with libzimg and libass (e.g. the gyan.dev or BtbN builds).");
        1
    }
}
