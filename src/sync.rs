//! Matching encode frames to source frames.
//!
//! Nothing is replayed: an encode frame's source frame is first estimated from the timestamps (or
//! from the frame-count ratio when the encode was retimed), then confirmed by comparing pictures.
//! Telecined sources are field matched in a small window around each frame (fieldmatch only looks
//! at neighbours, so it works from any seek point), which recreates the film frames that never
//! appear whole in the source. Source frame numbers are always the source file's own.

use std::collections::BTreeMap;

use anyhow::Result;

use crate::grab::{self, View};
use crate::media::{FieldOrder, Media};
use crate::options::{Crop, FieldFilter};
use crate::tools::{Tools, par_map};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mapping {
    /// Same running time: the source frame shown at the encode frame's time.
    Time,
    /// Retimed (e.g. PAL speed-up): the same position by frame count.
    Ratio,
}

#[derive(Debug, Clone)]
pub struct Plan {
    pub filter: FieldFilter,
    pub origin: &'static str,
    pub description: String,
    pub mapping: Mapping,
    /// ffmpeg filter that makes source frames comparable (field matching / deinterlacing).
    pub prefilter: Option<String>,
}

fn ratio_is(ratio: f64, target: f64, tolerance: f64) -> bool {
    (ratio - target).abs() <= tolerance
}

/// Infer the field filter from frame counts and field order.
pub fn classify(source: &Media, encode: &Media) -> FieldFilter {
    let ratio = source.frames as f64 / encode.frames as f64;
    if ratio_is(ratio, 1.25, 0.02) {
        FieldFilter::Ivtc
    } else if ratio_is(ratio, 2.0, 0.03) || ratio_is(ratio, 0.5, 0.01) {
        FieldFilter::SelectEven
    } else if ratio_is(ratio, 1.0, 0.01) && (source.fps() / encode.fps() - 1.0).abs() > 0.01 {
        FieldFilter::AssumeFps
    } else {
        FieldFilter::None
    }
}

fn field_match(order: FieldOrder) -> String {
    let order = if order == FieldOrder::Bff { "bff" } else { "tff" };
    format!("fieldmatch=order={order}:combmatch=full,yadif=deint=interlaced")
}

pub fn plan(
    requested: FieldFilter,
    job_hint: Option<(&str, FieldFilter)>,
    source: &Media,
    encode: &Media,
) -> Plan {
    let (filter, origin, description) = match (requested, job_hint) {
        (FieldFilter::Auto, Some((name, kind))) => (kind, "videoforge", format!("VideoForge job: {name}")),
        (FieldFilter::Auto, None) => (
            classify(source, encode),
            "auto",
            format!(
                "source {} frames @ {:.3}, encode {} frames @ {:.3}",
                source.frames,
                source.fps(),
                encode.frames,
                encode.fps()
            ),
        ),
        (other, _) => (other, "user", format!("--field-filter {}", other.as_str())),
    };
    let prefilter = match filter {
        FieldFilter::Ivtc => Some(field_match(source.field_order)),
        FieldFilter::Deinterlace => Some("yadif=deint=all".to_string()),
        _ => None,
    };
    let mapping = if filter == FieldFilter::AssumeFps {
        Mapping::Ratio
    } else {
        Mapping::Time
    };
    Plan {
        filter,
        origin,
        description,
        mapping,
        prefilter,
    }
}

/// Source view filters: field matching, then the crop, so source and encode pictures line up.
pub fn source_view(plan: &Plan, source: &Media, crop: &Crop, encode: &Media) -> View {
    let mut parts = Vec::new();
    if let Some(p) = &plan.prefilter {
        parts.push(p.clone());
    }
    if crop.any() {
        parts.push(crop.filter(source.width, source.height));
    }
    let (width, height) = View::judge_size(encode.width, encode.height);
    View {
        prefilter: (!parts.is_empty()).then(|| parts.join(",")),
        width,
        height,
    }
}

pub fn encode_view(encode: &Media) -> View {
    let (width, height) = View::judge_size(encode.width, encode.height);
    View {
        prefilter: None,
        width,
        height,
    }
}

/// The source frame estimated for encode frame `e`, before any measured offset.
pub fn estimate(plan: &Plan, source: &Media, encode: &Media, e: usize) -> usize {
    match plan.mapping {
        Mapping::Time => {
            let t = encode.time_of(e) - encode.first_time() + source.first_time();
            source.frame_at(t)
        }
        Mapping::Ratio => {
            let s = (e as f64 * source.frames as f64 / encode.frames as f64).round() as usize;
            s.min(source.frames.saturating_sub(1))
        }
    }
}

/// (offset from the estimate, difference) for each source frame compared.
type Diffs = Vec<(i64, f64)>;

/// One encode frame compared with the source frames around its estimate.
#[derive(Debug, Clone)]
pub struct Sample {
    pub encode_frame: usize,
    /// (offset from the estimate, difference)
    pub diffs: Vec<(i64, f64)>,
}

/// Offsets within this factor (plus noise) of the best one show the same picture.
const SAME_PICTURE: f64 = 1.15;
const NOISE: f64 = 0.15;
/// A sample is confident when the best differing picture is this much worse than the best.
const MARGIN: f64 = 0.85;

impl Sample {
    fn best(&self) -> Option<(i64, f64)> {
        self.diffs.iter().copied().min_by(|a, b| a.1.total_cmp(&b.1))
    }

    /// The offsets that show the best picture (a held frame or a field-match repeat shows it at
    /// several), when the rest are clearly worse; None when the sample can't tell.
    pub fn accepted(&self) -> Option<Vec<i64>> {
        let (_, best) = self.best()?;
        let limit = best * SAME_PICTURE + NOISE;
        let (same, other): (Diffs, Diffs) = self.diffs.iter().copied().partition(|&(_, d)| d <= limit);
        let runner_up = other.iter().map(|&(_, d)| d).fold(f64::INFINITY, f64::min);
        if runner_up.is_infinite() || best > runner_up * MARGIN {
            return None;
        }
        Some(same.into_iter().map(|(o, _)| o).collect())
    }

    /// The accepted offset nearest `prefer`.
    pub fn nearest(&self, prefer: i64) -> Option<i64> {
        self.accepted()?
            .into_iter()
            .min_by_key(|o| ((o - prefer).abs(), o.abs()))
    }
}

pub struct Matcher<'a> {
    pub tools: &'a Tools,
    pub plan: &'a Plan,
    pub source: &'a Media,
    pub encode: &'a Media,
    pub source_view: View,
    pub encode_view: View,
    pub workers: usize,
}

impl Matcher<'_> {
    /// Compare each encode frame with source frames `estimate + base ± radius`.
    pub fn sample(&self, frames: &[usize], base: i64, radius: usize) -> Result<Vec<Sample>> {
        par_map(frames, self.workers, |&e| {
            let enc = grab::window(self.tools, self.encode, e, 1, &self.encode_view)?;
            let Some(enc) = enc.first() else {
                return Ok(Sample {
                    encode_frame: e,
                    diffs: Vec::new(),
                });
            };
            let center = estimate(self.plan, self.source, self.encode, e) as i64 + base;
            let lo = (center - radius as i64).max(0);
            let hi = (center + radius as i64).min(self.source.frames as i64 - 1);
            if hi < lo {
                return Ok(Sample {
                    encode_frame: e,
                    diffs: Vec::new(),
                });
            }
            let src = grab::window(
                self.tools,
                self.source,
                lo as usize,
                (hi - lo + 1) as usize,
                &self.source_view,
            )?;
            let diffs = src
                .iter()
                .enumerate()
                .map(|(i, g)| (lo + i as i64 - center + base, grab::diff(enc, g)))
                .collect();
            Ok(Sample {
                encode_frame: e,
                diffs,
            })
        })
    }
}

#[derive(Debug, Clone)]
pub struct Measurement {
    pub offset: Option<i64>,
    pub samples: usize,
    pub confident: usize,
    pub agreeing: usize,
}

/// The offset most confident samples accept. A held frame accepts several offsets; voting on
/// what each sample accepts lets samples near cuts settle what held frames can't.
///
/// `jitter`: how far a sample may be from the offset and still agree with it. Telecined sources
/// need 1: the 3:2 cadence moves the matching source frame a frame either side of the estimate.
pub fn agree(samples: &[Sample], jitter: i64) -> Measurement {
    let accepted: Vec<Vec<i64>> = samples.iter().filter_map(Sample::accepted).collect();
    let confident = accepted.len();
    let candidates: std::collections::BTreeSet<i64> = accepted.iter().flatten().copied().collect();
    let mut votes: BTreeMap<i64, (usize, usize)> = BTreeMap::new();
    for &d in &candidates {
        let near = accepted
            .iter()
            .filter(|set| set.iter().any(|o| (o - d).abs() <= jitter))
            .count();
        let exact = accepted.iter().filter(|set| set.contains(&d)).count();
        votes.insert(d, (near, exact));
    }
    let best = votes
        .iter()
        .max_by_key(|(o, (near, exact))| (*near, std::cmp::Reverse(o.abs()), *exact))
        .map(|(o, (near, _))| (*o, *near));
    let enough = confident >= 2 && confident * 3 >= samples.len();
    let offset = best
        .filter(|(_, n)| enough && n * 4 >= confident * 3)
        .map(|(o, _)| o);
    Measurement {
        offset,
        samples: samples.len(),
        confident,
        agreeing: best.map_or(0, |b| b.1),
    }
}

/// Encode frames to check the sync on: `picked`, topped up to `count` evenly spaced frames.
pub fn verify_frames(
    picked: &[usize],
    total: usize,
    start_trim: u32,
    end_trim: u32,
    count: usize,
) -> Vec<usize> {
    if picked.len() >= count {
        let step = (picked.len() - 1) as f64 / (count - 1).max(1) as f64;
        return (0..count)
            .map(|i| picked[(i as f64 * step).round() as usize])
            .collect();
    }
    let lo = total * start_trim as usize / 100;
    let hi = total - total * end_trim as usize / 100;
    let step = (hi - lo) as f64 / count as f64;
    let mut frames: Vec<usize> = picked.to_vec();
    frames.extend(
        (0..count)
            .map(|i| lo + ((i as f64 + 0.5) * step) as usize)
            .filter(|n| (lo..hi).contains(n)),
    );
    frames.sort_unstable();
    frames.dedup();
    frames
}

pub type Pairs = Vec<(usize, usize)>;

/// (source, encode) pairs: each pick's own match when it is sure of one that the global offset
/// doesn't show, else the global offset. Returns the pairs and how many moved further than `jitter`.
pub fn pair_up(
    m: &Matcher,
    picked: &[usize],
    offset: i64,
    radius: usize,
    jitter: i64,
) -> Result<(Pairs, usize)> {
    let samples = m.sample(picked, offset, radius)?;
    let mut own = 0;
    let mut pairs = Vec::with_capacity(picked.len());
    for s in &samples {
        let est = estimate(m.plan, m.source, m.encode, s.encode_frame) as i64;
        let chosen = match s.nearest(offset) {
            Some(o) if o != offset => {
                if (o - offset).abs() > jitter {
                    own += 1;
                }
                o
            }
            _ => offset,
        };
        let src = est + chosen;
        if (0..m.source.frames as i64).contains(&src) {
            pairs.push((src as usize, s.encode_frame));
        }
    }
    Ok((pairs, own))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample(diffs: &[(i64, f64)]) -> Sample {
        Sample {
            encode_frame: 0,
            diffs: diffs.to_vec(),
        }
    }

    #[test]
    fn a_clear_winner_is_accepted() {
        let s = sample(&[(-1, 8.0), (0, 0.3), (1, 7.5)]);
        assert_eq!(s.accepted(), Some(vec![0]));
    }

    #[test]
    fn a_held_frame_accepts_every_offset_showing_it() {
        let s = sample(&[(-1, 9.0), (0, 0.3), (1, 0.32), (2, 6.0)]);
        assert_eq!(s.accepted(), Some(vec![0, 1]));
        assert_eq!(s.nearest(1), Some(1));
    }

    #[test]
    fn a_static_scene_is_not_confident() {
        assert_eq!(sample(&[(-1, 0.3), (0, 0.3), (1, 0.31)]).accepted(), None);
        assert_eq!(sample(&[(0, 0.3), (1, 0.33)]).accepted(), None);
    }

    #[test]
    fn samples_vote_on_one_offset() {
        let samples = vec![
            sample(&[(36, 9.0), (37, 0.2), (38, 8.0)]),
            sample(&[(36, 0.2), (37, 0.2), (38, 8.0)]), // held: 36 or 37
            sample(&[(36, 9.0), (37, 0.2), (38, 0.21)]), // held: 37 or 38
            sample(&[(36, 0.2), (37, 0.2), (38, 0.2)]), // static: no say
        ];
        let m = agree(&samples, 0);
        assert_eq!(m.offset, Some(37));
        assert_eq!((m.confident, m.agreeing), (3, 3));
    }

    #[test]
    fn telecine_jitter_needs_tolerance() {
        let samples = vec![
            sample(&[(-1, 9.0), (0, 0.2), (1, 8.0)]),
            sample(&[(-1, 0.2), (0, 9.0), (1, 8.0)]),
            sample(&[(-1, 9.0), (0, 8.0), (1, 0.2)]),
            sample(&[(-1, 9.0), (0, 0.2), (1, 8.0)]),
        ];
        assert_eq!(agree(&samples, 0).offset, None);
        assert_eq!(agree(&samples, 1).offset, Some(0));
    }

    #[test]
    fn verify_frames_tops_up() {
        let f = verify_frames(&[500], 1000, 10, 10, 8);
        assert!(f.contains(&500));
        assert!(f.len() >= 8);
        assert!(f.iter().all(|&n| (100..900).contains(&n)));
        assert_eq!(
            verify_frames(&(0..20).collect::<Vec<_>>(), 1000, 0, 0, 8).len(),
            8
        );
    }
}
