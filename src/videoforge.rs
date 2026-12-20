//! Reading the job records VideoForge leaves next to a source.
//!
//! VideoForge works in `<source file name>_tmp/`, with one folder per job (`main/`, ...), each
//! holding `<output name>.videoforge.json`: the record of the finished run. FrameForge takes the
//! crop from it, and what kind of field filter the encode used (its VapourSynth script isn't run:
//! the field filter is recreated with ffmpeg and the sync is confirmed by comparing pictures).
//!
//! Paths inside the record are the ones VideoForge saw (often a Docker container's), so the encode
//! is matched by file name, then by size.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::options::{Crop, FieldFilter};

const RECORD_SUFFIX: &str = ".videoforge.json";

#[derive(Debug, Clone)]
pub struct Job {
    pub record: PathBuf,
    pub output_name: String,
    pub output_size: Option<u64>,
    pub field_filter: Option<(String, FieldFilter)>,
    pub crop: Crop,
}

pub fn work_dir(source: &Path) -> PathBuf {
    let name = source.file_name().unwrap_or_default().to_string_lossy();
    source.with_file_name(format!("{name}_tmp"))
}

/// What a field-filter script does, as far as matching frames is concerned.
fn classify_script(script: &str) -> FieldFilter {
    let s = script.to_ascii_lowercase();
    if s.contains("vivtc") || s.contains("vfm") || s.contains("tivtc") || s.contains("decimate") {
        FieldFilter::Ivtc
    } else if ["qtgmc", "bob", "yadif", "bwdif", "nnedi", "eedi", "deinterlace"]
        .iter()
        .any(|k| s.contains(k))
    {
        FieldFilter::Deinterlace
    } else {
        FieldFilter::Auto
    }
}

fn int(v: &Value) -> u32 {
    v.as_u64().or_else(|| v.as_f64().map(|f| f as u64)).unwrap_or(0) as u32
}

pub fn parse_record(path: &Path) -> Option<Job> {
    let data: Value = serde_json::from_str(&fs::read_to_string(path).ok()?).ok()?;
    data.get("videoforge")?;
    let output = &data["output"];
    let video = &data["video"];
    let name = output["name"].as_str().filter(|s| !s.is_empty())?.to_string();
    let field_filter = video["filters"].as_array().and_then(|filters| {
        filters.iter().find_map(|f| {
            if f["category"].as_str() != Some("field") || f["enabled"].as_bool() == Some(false) {
                return None;
            }
            let script = f["script"].as_str().filter(|s| !s.trim().is_empty())?;
            let kind = classify_script(script);
            (kind != FieldFilter::Auto)
                .then(|| (f["name"].as_str().unwrap_or("field filter").to_string(), kind))
        })
    });
    let c = &video["crop"];
    Some(Job {
        record: path.to_path_buf(),
        output_name: name,
        output_size: output["size"].as_u64(),
        field_filter,
        crop: Crop {
            left: int(&c["left"]),
            right: int(&c["right"]),
            top: int(&c["top"]),
            bottom: int(&c["bottom"]),
        },
    })
}

/// The record of the job that produced `encode` from `source`, if VideoForge left one.
pub fn find_job(source: &Path, encode: &Path) -> Option<Job> {
    let folder = work_dir(source);
    let mut records: Vec<PathBuf> = fs::read_dir(&folder)
        .ok()?
        .filter_map(|e| e.ok())
        .filter(|e| e.path().is_dir())
        .flat_map(|dir| {
            fs::read_dir(dir.path())
                .into_iter()
                .flatten()
                .filter_map(|e| e.ok())
        })
        .map(|e| e.path())
        .filter(|p| p.to_string_lossy().ends_with(RECORD_SUFFIX))
        .collect();
    records.sort();
    let jobs: Vec<Job> = records.iter().filter_map(|p| parse_record(p)).collect();
    let name = encode.file_name()?.to_string_lossy().to_lowercase();
    if let Some(job) = jobs.iter().find(|j| j.output_name.to_lowercase() == name) {
        return Some(job.clone());
    }
    let size = fs::metadata(encode).ok()?.len();
    jobs.into_iter().find(|j| j.output_size == Some(size))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn record(dir: &Path, job: &str, output: &str, size: u64, script: &str) {
        let folder = dir.join(job);
        fs::create_dir_all(&folder).unwrap();
        let data = serde_json::json!({
            "videoforge": "0.3.4",
            "output": {"name": output, "size": size},
            "video": {
                "source_filter": "lsmash",
                "crop": {"left": 0, "right": 0, "top": 140, "bottom": 140},
                "filters": [
                    {"category": "resize", "name": "Spline36", "script": "clip = core.resize.Spline36(clip)"},
                    {"category": "field", "name": "VFM + VDecimate", "enabled": true, "script": script},
                ],
            },
        });
        fs::write(folder.join(format!("{output}{RECORD_SUFFIX}")), data.to_string()).unwrap();
    }

    #[test]
    fn finds_the_job_by_name_then_size() {
        let root = std::env::temp_dir().join(format!("ff-vf-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let source = root.join("Show.S01E01.mkv");
        let tmp = work_dir(&source);
        assert_eq!(tmp.file_name().unwrap(), "Show.S01E01.mkv_tmp");
        record(
            &tmp,
            "main",
            "Show.S01E01.x264.mkv",
            1234,
            "clip = core.vivtc.VFM(clip, order=1)\nclip = core.vivtc.VDecimate(clip)",
        );
        record(
            &tmp,
            "alt",
            "Other.mkv",
            99,
            "clip = core.std.SetFieldBased(clip, 0)",
        );

        let by_name = find_job(&source, &root.join("show.s01e01.X264.mkv")).expect("matched by name");
        assert_eq!(by_name.output_name, "Show.S01E01.x264.mkv");
        assert_eq!(
            by_name.crop,
            Crop {
                left: 0,
                right: 0,
                top: 140,
                bottom: 140
            }
        );
        assert_eq!(
            by_name.field_filter.as_ref().map(|f| f.1),
            Some(FieldFilter::Ivtc)
        );

        // a renamed encode is matched by its size
        let renamed = root.join("renamed.mkv");
        fs::write(&renamed, vec![0u8; 99]).unwrap();
        let by_size = find_job(&source, &renamed).expect("matched by size");
        assert_eq!(by_size.output_name, "Other.mkv");
        assert_eq!(by_size.field_filter, None);

        assert!(find_job(&root.join("nothing.mkv"), &renamed).is_none());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn scripts_are_classified() {
        assert_eq!(classify_script("core.vivtc.VFM(clip)"), FieldFilter::Ivtc);
        assert_eq!(
            classify_script("haf.QTGMC(clip, Preset='Slower')"),
            FieldFilter::Deinterlace
        );
        assert_eq!(classify_script("clip = clip"), FieldFilter::Auto);
    }
}
