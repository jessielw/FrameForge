//! End to end: FrameForge on videos ffmpeg makes here (skipped when ffmpeg isn't on PATH).

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;

fn tool(name: &str) -> Option<PathBuf> {
    let file = format!("{name}{}", std::env::consts::EXE_SUFFIX);
    std::env::split_paths(&std::env::var_os("PATH")?)
        .map(|d| d.join(&file))
        .find(|p| p.is_file())
}

fn have_ffmpeg() -> bool {
    let ok = tool("ffmpeg").is_some() && tool("ffprobe").is_some();
    // CI sets FRAMEFORGE_REQUIRE_FFMPEG so these never pass by skipping
    assert!(
        ok || std::env::var_os("FRAMEFORGE_REQUIRE_FFMPEG").is_none(),
        "ffmpeg/ffprobe not on PATH"
    );
    if !ok {
        eprintln!("skipped: ffmpeg/ffprobe not on PATH");
    }
    ok
}

fn work_dir(name: &str) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn ffmpeg(args: &[&str]) {
    let status = Command::new("ffmpeg")
        .args(["-hide_banner", "-v", "error", "-y", "-nostdin"])
        .args(args)
        .status()
        .expect("ffmpeg runs");
    assert!(status.success(), "ffmpeg {args:?} failed");
}

/// 20 s of moving test pattern (with a frame counter) at 23.976.
fn film(dir: &Path) -> PathBuf {
    let path = dir.join("film.mkv");
    ffmpeg(&[
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=640x360:rate=24000/1001:duration=20",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "16",
        "-g",
        "48",
        "-bf",
        "3",
        path.to_str().unwrap(),
    ]);
    path
}

fn run(source: &Path, encode: &Path, out: &Path, extra: &[&str]) -> Vec<Value> {
    let output = Command::new(env!("CARGO_BIN_EXE_frameforge"))
        .arg("--source")
        .arg(source)
        .arg("--encode")
        .arg(encode)
        .arg("--image-dir")
        .arg(out)
        .args([
            "--progress",
            "json",
            "--comparison-count",
            "4",
            "--seed",
            "1",
            "--workers",
            "2",
        ])
        .args(extra)
        .output()
        .expect("frameforge runs");
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        output.status.success(),
        "frameforge failed:\n{stdout}\n{}",
        String::from_utf8_lossy(&output.stderr)
    );
    stdout
        .lines()
        .filter_map(|l| serde_json::from_str(l).ok())
        .collect()
}

/// (source frame, encode frame) of each comparison pair, from the file names.
fn pairs(out: &Path) -> Vec<(usize, usize)> {
    let mut names: Vec<String> = std::fs::read_dir(out.join("img_comparison"))
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    let frame = |n: &str| {
        n.rsplit("__")
            .next()
            .unwrap()
            .trim_end_matches(".png")
            .parse::<usize>()
            .unwrap()
    };
    let sources: Vec<usize> = names
        .iter()
        .filter(|n| n.contains("a_source__"))
        .map(|n| frame(n))
        .collect();
    let encodes: Vec<usize> = names
        .iter()
        .filter(|n| n.contains("b_encode__"))
        .map(|n| frame(n))
        .collect();
    assert_eq!(sources.len(), encodes.len());
    sources.into_iter().zip(encodes).collect()
}

#[test]
fn finds_a_constant_offset() {
    if !have_ffmpeg() {
        return;
    }
    let dir = work_dir("offset");
    let source = film(&dir);
    let encode = dir.join("encode.mkv");
    // the encode starts 10 frames into the source
    ffmpeg(&[
        "-i",
        source.to_str().unwrap(),
        "-vf",
        "trim=start_frame=10,setpts=PTS-STARTPTS",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "24",
        "-bf",
        "3",
        encode.to_str().unwrap(),
    ]);
    let out = dir.join("images");
    let events = run(&source, &encode, &out, &["--sync-images", "always"]);

    let sync = events
        .iter()
        .find(|e| e["event"] == "sync" && e.get("offset").is_some())
        .expect("a sync event");
    assert_eq!(sync["offset"], 10, "{sync}");
    assert!(events.iter().any(|e| e["event"] == "done"));
    let pairs = pairs(&out);
    assert_eq!(pairs.len(), 4);
    assert!(pairs.iter().all(|(s, e)| *s == e + 10), "{pairs:?}");
    assert!(out.join("img_selected").is_dir());
    let sync_refs = std::fs::read_dir(out.join("img_sync"))
        .unwrap()
        .filter(|e| e.as_ref().unwrap().path().extension().is_some_and(|x| x == "png"));
    assert_eq!(sync_refs.count(), 2);
    assert_eq!(
        std::fs::read_dir(out.join("img_sync").join("sync1"))
            .unwrap()
            .count(),
        11
    );
    // no staging folder is left behind
    assert!(
        std::fs::read_dir(&out)
            .unwrap()
            .all(|e| !e.unwrap().file_name().to_string_lossy().starts_with('.'))
    );
}

#[test]
fn matches_a_telecined_source() {
    if !have_ffmpeg() {
        return;
    }
    let dir = work_dir("telecine");
    let film = film(&dir);
    // 3:2 pulldown to 29.97, as on a 1080i Blu-ray; the encode is the film itself
    let source = dir.join("telecined.mkv");
    ffmpeg(&[
        "-i",
        film.to_str().unwrap(),
        "-vf",
        "telecine=first_field=top:pattern=23",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "12",
        "-flags",
        "+ilme+ildct",
        "-x264-params",
        "tff=1",
        source.to_str().unwrap(),
    ]);
    let out = dir.join("images");
    let events = run(&source, &film, &out, &["--sync-images", "auto"]);

    let plan = events
        .iter()
        .find(|e| e["event"] == "sync" && e.get("plan").is_some())
        .expect("a field filter");
    assert_eq!(plan["plan"], "ivtc");
    assert!(
        events.iter().any(|e| e["event"] == "sync"
            && e["message"]
                .as_str()
                .is_some_and(|m| m.starts_with("Sync verified"))),
        "sync not verified: {events:?}"
    );
    // 4 film frames become 5 telecined ones
    for (s, e) in pairs(&out) {
        let expected = e as f64 * 1.25;
        assert!((s as f64 - expected).abs() <= 2.0, "source {s} for encode {e}");
    }
    // confirmed, so no sync images
    assert!(!out.join("img_sync").exists());
}

#[test]
fn longer_audio_does_not_add_frames() {
    if !have_ffmpeg() {
        return;
    }
    let dir = work_dir("long_audio");
    // 24 frames of video (with B-frames) and 3 s of audio
    for name in ["tail.mkv", "tail.ts"] {
        let video = dir.join(name);
        ffmpeg(&[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-bf",
            "3",
            "-c:a",
            "aac",
            video.to_str().unwrap(),
        ]);
        let out = dir.join(format!("{name}_images"));
        let events = run(&video, &video, &out, &["--sync-images", "never"]);
        assert!(
            events.iter().any(|e| e["message"]
                .as_str()
                .is_some_and(|m| m.starts_with("Source: 160x90, 24 frames"))),
            "{name}: {events:?}"
        );
        let pairs = pairs(&out);
        assert_eq!(pairs.len(), 4, "{name}: {pairs:?}");
        assert!(pairs.iter().all(|&(s, e)| s < 24 && e < 24), "{name}: {pairs:?}");
    }
}

#[test]
fn ts_gives_the_same_frames_as_mkv() {
    if !have_ffmpeg() {
        return;
    }
    let dir = work_dir("ts_seek");
    // keyframes 10 s apart, so most frames are far from one
    let mkv = dir.join("film.mkv");
    ffmpeg(&[
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=24:duration=20",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "240",
        "-bf",
        "3",
        mkv.to_str().unwrap(),
    ]);
    let ts = dir.join("film.ts");
    ffmpeg(&["-i", mkv.to_str().unwrap(), "-c", "copy", ts.to_str().unwrap()]);

    let images = |video: &Path, name: &str| {
        let out = dir.join(name);
        run(video, video, &out, &["--sync-images", "never"]);
        let mut files: Vec<(String, Vec<u8>)> = std::fs::read_dir(out.join("img_comparison"))
            .unwrap()
            .map(|e| e.unwrap().path())
            .map(|p| {
                let name = p.file_name().unwrap().to_string_lossy().into_owned();
                (name, std::fs::read(p).unwrap())
            })
            .collect();
        files.sort();
        files
    };
    let (from_mkv, from_ts) = (images(&mkv, "mkv_images"), images(&ts, "ts_images"));
    assert_eq!(from_mkv.len(), 8);
    let names = |files: &[(String, Vec<u8>)]| files.iter().map(|f| f.0.clone()).collect::<Vec<_>>();
    assert_eq!(names(&from_mkv), names(&from_ts));
    for (a, b) in from_mkv.iter().zip(&from_ts) {
        assert!(a.1 == b.1, "{} differs between MKV and TS", a.0);
    }
}
