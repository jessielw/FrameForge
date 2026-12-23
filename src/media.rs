//! What FrameForge needs to know about a video: size, colour, field order, and where frame N is.
//!
//! Frame N's timestamp is computed for constant-rate video (`first + N * duration`, the first
//! frame's timestamp read from the decoder, which also covers decoder delay such as VC-1's), so
//! nothing has to be indexed. Variable-rate video, or `--exact-timestamps`, reads every packet's
//! timestamp instead (one pass over the file).

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use serde_json::Value;

use crate::tools::{Tools, run};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FieldOrder {
    Progressive,
    Tff,
    Bff,
    Unknown,
}

impl FieldOrder {
    pub fn interlaced(self) -> bool {
        matches!(self, Self::Tff | Self::Bff)
    }
}

#[derive(Debug, Clone)]
pub enum Timeline {
    /// Frame n is at `first + n * frame` seconds.
    Constant { first: f64, frame: f64 },
    /// Every frame's timestamp, in display order.
    Table(Vec<f64>),
}

/// How to make a frame the first one decoded.
#[derive(Debug, Clone, PartialEq)]
pub struct Seek {
    /// The `-ss` value (before `-i`).
    pub ss: String,
    /// A filter to put first in the chain, dropping the frames before the one wanted.
    pub trim: Option<String>,
}

#[derive(Debug, Clone)]
pub struct Media {
    pub path: PathBuf,
    pub width: u32,
    pub height: u32,
    pub fps_num: u64,
    pub fps_den: u64,
    pub frames: usize,
    /// The container's start time, which `-ss` is relative to.
    pub start: f64,
    /// An MPEG stream (TS, M2TS, VOB): it has no index, so seeking lands anywhere in a GOP and
    /// decoding starts at the *next* keyframe. See [`Media::seek`].
    pub unindexed: bool,
    pub field_order: FieldOrder,
    pub transfer: Option<String>,
    pub primaries: Option<String>,
    pub matrix: Option<String>,
    pub range: Option<String>,
    /// Dolby Vision profile 5: the pixels only look right after the RPU's reshaping (see dovi.rs),
    /// which turns them into PQ BT.2020 RGB.
    pub dovi_reshape: bool,
    pub timeline: Timeline,
}

/// How many seconds before a frame its keyframe is looked for, at most.
const MAX_RUN_UP: f64 = 81.0;

fn parse_rate(text: Option<&str>) -> Option<(u64, u64)> {
    let (n, d) = text?.split_once('/')?;
    let (n, d) = (n.parse().ok()?, d.parse().ok()?);
    (n > 0 && d > 0).then_some((n, d))
}

fn tag_frames(tags: Option<&Value>) -> Option<usize> {
    let tags = tags?.as_object()?;
    tags.iter()
        .find(|(k, _)| k.to_ascii_uppercase().starts_with("NUMBER_OF_FRAMES"))
        .and_then(|(_, v)| v.as_str()?.trim().parse().ok())
}

fn str_field(stream: &Value, key: &str) -> Option<String> {
    let v = stream.get(key)?.as_str()?.trim();
    (!v.is_empty() && v != "unknown" && v != "N/A").then(|| v.to_string())
}

fn f64_field(v: Option<&Value>) -> Option<f64> {
    v?.as_str()?.parse().ok()
}

impl Media {
    pub fn probe(tools: &Tools, path: &Path, exact: bool) -> Result<Self> {
        let out = run(tools
            .ffprobe()
            .args(["-v", "error", "-select_streams", "v:0"])
            .args([
                "-show_entries",
                "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,field_order,color_transfer,\
             color_primaries,color_space,color_range,start_time,duration:stream_tags:stream_side_data=dv_profile:\
             format=duration,start_time,format_name",
                "-of",
                "json",
            ])
            .arg(path))?;
        let info: Value = serde_json::from_slice(&out.stdout).context("unreadable ffprobe output")?;
        let Some(stream) = info["streams"].get(0) else {
            bail!("no video stream in {}", path.display());
        };
        let width = stream["width"].as_u64().unwrap_or(0) as u32;
        let height = stream["height"].as_u64().unwrap_or(0) as u32;
        if width == 0 || height == 0 {
            bail!("can't read the video size of {}", path.display());
        }
        let r_rate = parse_rate(stream["r_frame_rate"].as_str());
        let avg_rate = parse_rate(stream["avg_frame_rate"].as_str());
        let (fps_num, fps_den) = r_rate.or(avg_rate).unwrap_or((24000, 1001));
        let variable = match (r_rate, avg_rate) {
            (Some(r), Some(a)) => {
                let (r, a) = (r.0 as f64 / r.1 as f64, a.0 as f64 / a.1 as f64);
                (r / a - 1.0).abs() > 0.002
            }
            _ => false,
        };
        let start = f64_field(info["format"].get("start_time")).unwrap_or(0.0);
        let stream_duration = f64_field(stream.get("duration"));
        let format_duration = f64_field(info["format"].get("duration"));
        let field_order = match stream["field_order"].as_str().unwrap_or("") {
            "progressive" => FieldOrder::Progressive,
            "tt" | "tb" => FieldOrder::Tff,
            "bb" | "bt" => FieldOrder::Bff,
            _ => FieldOrder::Unknown,
        };

        let first = first_frame_time(tools, path)?.unwrap_or(start);
        let frame = fps_den as f64 / fps_num as f64;
        let (timeline, frames) = if exact || variable {
            let table = packet_table(tools, path, first)?;
            let n = table.len();
            (Timeline::Table(table), n)
        } else if let (None, Some(length)) = (stream_duration, format_duration)
            && let Some(last) = last_packet_time(tools, path, start + length).filter(|&t| t >= first)
        {
            // MKV and TS only give the whole file's duration, which a longer audio track stretches
            let frames = ((last - first) / frame).round() as usize + 1;
            (Timeline::Constant { first, frame }, frames)
        } else {
            // A count from tags is only trusted when it fits the real duration: remuxing a part of
            // a file can carry the whole file's statistics tags over.
            // The stream's duration counts from its own start, the container's from the earliest track.
            let (duration, begin) = match stream_duration {
                Some(d) => (d, f64_field(stream.get("start_time")).unwrap_or(first)),
                None => (format_duration.unwrap_or(0.0), start),
            };
            let by_duration = ((duration - (first - begin)).max(0.0) / frame).round() as usize;
            let fits =
                |n: &usize| duration <= 0.0 || (*n as f64 / by_duration.max(1) as f64 - 1.0).abs() <= 0.01;
            let frames = tag_frames(stream.get("tags"))
                .filter(fits)
                .or_else(|| {
                    stream["nb_frames"]
                        .as_str()
                        .and_then(|s| s.parse().ok())
                        .filter(fits)
                })
                .unwrap_or(by_duration);
            (Timeline::Constant { first, frame }, frames)
        };
        if frames == 0 {
            bail!("{} has no frames", path.display());
        }
        let dovi_reshape = stream["side_data_list"]
            .as_array()
            .is_some_and(|list| list.iter().any(|d| d["dv_profile"].as_u64() == Some(5)));
        let (transfer, primaries) = if dovi_reshape {
            (Some("smpte2084".to_string()), Some("bt2020".to_string()))
        } else {
            (
                str_field(stream, "color_transfer"),
                str_field(stream, "color_primaries"),
            )
        };
        Ok(Self {
            path: path.to_path_buf(),
            width,
            height,
            fps_num,
            fps_den,
            frames,
            start,
            unindexed: matches!(info["format"]["format_name"].as_str(), Some("mpegts" | "mpeg")),
            field_order,
            transfer,
            primaries,
            matrix: str_field(stream, "color_space"),
            range: str_field(stream, "color_range"),
            dovi_reshape,
            timeline,
        })
    }

    pub fn fps(&self) -> f64 {
        self.fps_num as f64 / self.fps_den as f64
    }

    pub fn frame_duration(&self) -> f64 {
        self.fps_den as f64 / self.fps_num as f64
    }

    /// Timestamp of frame n (extrapolated past the end).
    pub fn time_of(&self, n: usize) -> f64 {
        match &self.timeline {
            Timeline::Constant { first, frame } => first + n as f64 * frame,
            Timeline::Table(t) => match t.get(n) {
                Some(v) => *v,
                None => t.last().copied().unwrap_or(0.0) + (n + 1 - t.len()) as f64 * self.frame_duration(),
            },
        }
    }

    pub fn first_time(&self) -> f64 {
        self.time_of(0)
    }

    /// The frame shown at timestamp `t` (nearest), clamped to the video.
    pub fn frame_at(&self, t: f64) -> usize {
        let last = self.frames.saturating_sub(1);
        match &self.timeline {
            Timeline::Constant { first, frame } => {
                (((t - first) / frame).round().max(0.0) as usize).min(last)
            }
            Timeline::Table(table) => {
                let i = table.partition_point(|&v| v < t);
                let candidates = [i.saturating_sub(1), i.min(last)];
                candidates
                    .into_iter()
                    .min_by(|&a, &b| (table[a] - t).abs().total_cmp(&(table[b] - t).abs()))
                    .unwrap_or(0)
            }
        }
    }

    /// The `-ss` value that makes frame n the first frame decoded: half a frame early, so
    /// millisecond-rounded container timestamps still land on it.
    fn seek_time(&self, n: usize) -> f64 {
        let half = if n > 0 {
            (self.time_of(n) - self.time_of(n - 1)) / 2.0
        } else {
            self.frame_duration() / 2.0
        };
        (self.time_of(n) - self.start - half).max(0.0)
    }

    /// How to make frame n the first frame decoded.
    pub fn seek(&self, tools: &Tools, n: usize) -> Result<Seek> {
        let target = self.seek_time(n);
        if !self.unindexed {
            return Ok(Seek {
                ss: format!("{target:.6}"),
                trim: None,
            });
        }
        // Start a little before the keyframe the frame depends on, and drop what comes before it
        let mut back = 3.0;
        let from = loop {
            let from = (target - back).max(0.0);
            if from == 0.0 {
                break 0.0;
            }
            if let Some(key) = self.keyframe_between(tools, from, self.time_of(n) - self.start)? {
                break (key - 0.5).max(from);
            }
            if back >= MAX_RUN_UP {
                break from;
            }
            back *= 3.0;
        };
        Ok(Seek {
            ss: format!("{from:.6}"),
            trim: Some(format!("trim=start={:.6}", target - from)),
        })
    }

    /// The last keyframe from `from` up to `to` (seconds from the container's start).
    fn keyframe_between(&self, tools: &Tools, from: f64, to: f64) -> Result<Option<f64>> {
        let interval = format!("{:.6}%{:.6}", self.start + from, self.start + to + 0.5);
        let out = run(tools
            .ffprobe()
            .args(["-v", "error", "-select_streams", "v:0"])
            .args(["-read_intervals", &interval])
            .args(["-show_entries", "packet=pts_time,flags", "-of", "csv=p=0"])
            .arg(&self.path))?;
        // half a frame of slack for rounded timestamps
        let latest = to + self.frame_duration() / 2.0;
        Ok(String::from_utf8_lossy(&out.stdout)
            .lines()
            .filter_map(|line| {
                let (pts, flags) = line.split_once(',')?;
                let time = pts.trim().parse::<f64>().ok()? - self.start;
                (flags.starts_with('K') && time <= latest).then_some(time)
            })
            .max_by(f64::total_cmp))
    }

    pub fn is_pq(&self) -> bool {
        self.transfer.as_deref() == Some("smpte2084")
    }

    pub fn is_hlg(&self) -> bool {
        self.transfer.as_deref() == Some("arib-std-b67")
    }
}

/// The timestamp the decoder gives the first frame. It may be a later packet's (VC-1 in MKV has
/// no pts and a frame of decoder delay), which is why this is decoded rather than read from packets.
fn first_frame_time(tools: &Tools, path: &Path) -> Result<Option<f64>> {
    let out = run(tools
        .ffprobe()
        .args(["-v", "error", "-select_streams", "v:0"])
        .args([
            "-read_intervals",
            "%+#16",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "csv=p=0",
        ])
        .arg(path))?;
    Ok(String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|l| l.trim().trim_end_matches(',').parse::<f64>().ok())
        .next())
}

/// The video's last timestamp, read from its final packets only. `end` is where the container ends.
/// None when the file can't be seeked or has no video packets there.
fn last_packet_time(tools: &Tools, path: &Path, end: f64) -> Option<f64> {
    let last_from = |from: f64| {
        packet_times(tools, path, Some(from))
            .ok()?
            .into_iter()
            .max_by(f64::total_cmp)
    };
    let near = last_from(end)?;
    // Seeking past the end of a TS lands on the last packet in decode order, which B-frames can
    // follow in display order: read the last seconds of the video as well.
    Some(last_from((near - 2.0).max(0.0)).map_or(near, |t| t.max(near)))
}

/// Video packets' timestamps (pts, else dts) in file order, all of them or from the seek point
/// before `from` on.
fn packet_times(tools: &Tools, path: &Path, from: Option<f64>) -> Result<Vec<f64>> {
    let mut cmd = tools.ffprobe();
    cmd.args(["-v", "error", "-select_streams", "v:0"]);
    if let Some(from) = from {
        cmd.args(["-read_intervals", &format!("{from:.6}%")]);
    }
    let out = run(cmd
        .args(["-show_entries", "packet=pts_time,dts_time", "-of", "csv=p=0"])
        .arg(path))?;
    Ok(String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|line| {
            let mut parts = line.split(',');
            let pts = parts.next().and_then(|v| v.trim().parse::<f64>().ok());
            let dts = parts.next().and_then(|v| v.trim().parse::<f64>().ok());
            pts.or(dts)
        })
        .collect())
}

/// Every packet's timestamp (pts, else dts), sorted into display order and lined up so that
/// entry 0 is the decoder's first frame.
fn packet_table(tools: &Tools, path: &Path, first: f64) -> Result<Vec<f64>> {
    let mut table = packet_times(tools, path, None)?;
    table.sort_by(f64::total_cmp);
    let shift = (0..table.len().min(16))
        .min_by(|&a, &b| (table[a] - first).abs().total_cmp(&(table[b] - first).abs()))
        .unwrap_or(0);
    if shift > 0 {
        let step = if table.len() > 1 {
            table[table.len() - 1] - table[table.len() - 2]
        } else {
            0.0
        };
        let last = *table.last().unwrap_or(&0.0);
        table.drain(..shift);
        table.extend((1..=shift).map(|i| last + step * i as f64));
    }
    Ok(table)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn media(timeline: Timeline, frames: usize, start: f64) -> Media {
        Media {
            path: PathBuf::from("x.mkv"),
            width: 1920,
            height: 1080,
            fps_num: 24000,
            fps_den: 1001,
            frames,
            start,
            unindexed: false,
            field_order: FieldOrder::Progressive,
            transfer: None,
            primaries: None,
            matrix: None,
            range: None,
            dovi_reshape: false,
            timeline,
        }
    }

    #[test]
    fn constant_rate_frames_round_trip() {
        let m = media(
            Timeline::Constant {
                first: 0.042,
                frame: 1001.0 / 24000.0,
            },
            1000,
            0.0,
        );
        for n in [0, 1, 499, 999] {
            assert_eq!(m.frame_at(m.time_of(n)), n);
            // seeking lands half a frame before, so a millisecond-rounded timestamp still finds n
            let rounded = (m.time_of(n) * 1000.0).round() / 1000.0;
            assert_eq!(m.frame_at(rounded), n);
            assert!(m.seek_time(n) + m.start < m.time_of(n));
        }
        assert_eq!(m.frame_at(1e9), 999);
    }

    #[test]
    fn table_lookup_picks_nearest() {
        let m = media(Timeline::Table(vec![0.0, 0.05, 0.09, 0.2]), 4, 0.0);
        assert_eq!(m.frame_at(0.06), 1);
        assert_eq!(m.frame_at(0.08), 2);
        assert_eq!(m.frame_at(5.0), 3);
        assert!((m.time_of(5) - 0.2).abs() > 0.0);
    }

    #[test]
    fn frame_count_tag_is_found() {
        let tags: Value = serde_json::json!({"NUMBER_OF_FRAMES-eng": "43038"});
        assert_eq!(tag_frames(Some(&tags)), Some(43038));
        assert_eq!(tag_frames(None), None);
    }
}
