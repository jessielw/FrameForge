//! Choosing which encode frames to compare.

use std::collections::HashMap;

use anyhow::{Result, bail};

use crate::grab::{self, Gray};
use crate::sync::{self, Matcher};
use crate::tools::par_map;

const SEARCH_AHEAD: usize = 5;
/// How far past a solid frame to look for one with content (about 10 seconds).
const BLANK_SEARCH: usize = 240;
const BLANK_CHUNK: usize = 24;
/// How far either side of each target --smart-picks looks for a sharper frame.
const SHARP_RADIUS_SECONDS: f64 = 0.5;

/// A small seedable generator (SplitMix64): reproducible picks with --seed.
pub struct Rng(u64);

impl Rng {
    pub fn new(seed: Option<u64>) -> Self {
        let seed = seed.unwrap_or_else(|| {
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map_or(0x9E37_79B9, |d| d.as_nanos() as u64)
        });
        Self(seed)
    }

    pub fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    /// 0..n
    pub fn below(&mut self, n: usize) -> usize {
        if n == 0 {
            0
        } else {
            (self.next_u64() % n as u64) as usize
        }
    }

    /// `k` distinct items of `items`, in their original order.
    pub fn sample<T: Copy>(&mut self, items: &[T], k: usize) -> Vec<T> {
        let mut idx: Vec<usize> = (0..items.len()).collect();
        for i in 0..k.min(idx.len()) {
            let j = i + self.below(idx.len() - i);
            idx.swap(i, j);
        }
        let mut chosen: Vec<usize> = idx.into_iter().take(k).collect();
        chosen.sort_unstable();
        chosen.into_iter().map(|i| items[i]).collect()
    }
}

/// Evenly spaced frames in the trimmed range, with a random phase. Returns (frames, lo, hi).
pub fn trimmed_targets(
    total: usize,
    count: usize,
    start_trim: u32,
    end_trim: u32,
    rng: &mut Rng,
) -> Result<(Vec<usize>, usize, usize)> {
    let lo = total * start_trim as usize / 100;
    let hi = total - total * end_trim as usize / 100;
    if hi <= lo {
        bail!("The start/end trim leaves no frames to compare.");
    }
    let interval = ((hi - lo) / count.max(1)).max(1);
    let phase = rng.below(interval);
    let frames = (0..count)
        .map(|i| lo + phase + i * interval)
        .filter(|&f| f < hi)
        .collect();
    Ok((frames, lo, hi))
}

pub struct Picked {
    pub frames: Vec<usize>,
    /// Encode picture type of each picked frame.
    pub types: HashMap<usize, char>,
    pub skipped_blank: usize,
}

pub struct Picker<'a> {
    pub matcher: &'a Matcher<'a>,
    pub smart: bool,
    pub offset: i64,
    pub lo: usize,
    pub hi: usize,
}

struct Candidate {
    frame: usize,
    encode: Gray,
    sharpness: f64,
    source_blank: bool,
}

impl Picker<'_> {
    fn encode_window(&self, first: usize, count: usize) -> Result<Vec<Gray>> {
        let m = self.matcher;
        grab::window(m.tools, m.encode, first, count, &m.encode_view)
    }

    /// The first frame with content in `first..` (forwards) or before `first` (backwards).
    fn first_with_content(&self, from: usize, forward: bool) -> Result<Option<usize>> {
        let mut scanned = 0;
        while scanned < BLANK_SEARCH {
            let (start, count) = if forward {
                let start = from + scanned;
                if start >= self.hi {
                    return Ok(None);
                }
                (start, BLANK_CHUNK.min(self.hi - start))
            } else {
                let end = from.saturating_sub(scanned);
                if end <= self.lo {
                    return Ok(None);
                }
                let start = end.saturating_sub(BLANK_CHUNK).max(self.lo);
                (start, end - start)
            };
            let frames = self.encode_window(start, count)?;
            if frames.is_empty() {
                return Ok(None);
            }
            let hit = if forward {
                frames.iter().position(|g| !grab::is_blank(g))
            } else {
                frames.iter().rposition(|g| !grab::is_blank(g))
            };
            if let Some(i) = hit {
                return Ok(Some(start + i));
            }
            scanned += count;
        }
        Ok(None)
    }

    fn candidates(&self, first: usize, count: usize) -> Result<Vec<Candidate>> {
        let enc = self.encode_window(first, count)?;
        let frames: Vec<usize> = (first..first + enc.len()).collect();
        if !self.smart || frames.is_empty() {
            return Ok(frames
                .into_iter()
                .zip(enc)
                .map(|(frame, encode)| Candidate {
                    frame,
                    encode,
                    sharpness: 0.0,
                    source_blank: false,
                })
                .collect());
        }
        // Judged on the source: judged on the encode, picks would favour what the encode kept best.
        let m = self.matcher;
        let src_of = |e: usize| sync::estimate(m.plan, m.source, m.encode, e) as i64 + self.offset;
        let s_lo = src_of(frames[0]).max(1) - 1;
        let s_hi = src_of(*frames.last().unwrap_or(&first)).min(m.source.frames as i64 - 1);
        let src = if s_hi >= s_lo {
            grab::window(
                m.tools,
                m.source,
                s_lo as usize,
                (s_hi - s_lo + 1) as usize,
                &m.source_view,
            )?
        } else {
            Vec::new()
        };
        Ok(frames
            .into_iter()
            .zip(enc)
            .map(|(frame, encode)| {
                let i = (src_of(frame) - s_lo) as usize;
                let (sharpness, source_blank) = match src.get(i) {
                    Some(g) => {
                        let prev = if i > 0 {
                            &src[i - 1]
                        } else {
                            src.get(i + 1).unwrap_or(g)
                        };
                        (grab::sharpness(g, prev), grab::is_blank(g))
                    }
                    None => (f64::MIN, false),
                };
                Candidate {
                    frame,
                    encode,
                    sharpness,
                    source_blank,
                }
            })
            .collect())
    }

    fn range(&self, center: usize, radius: usize) -> (usize, usize) {
        if self.smart {
            let first = center.saturating_sub(radius).max(self.lo);
            let end = (center + radius + 1).min(self.hi);
            (first, end.saturating_sub(first))
        } else {
            (center, SEARCH_AHEAD.min(self.hi.saturating_sub(center)))
        }
    }

    /// (frame, picture type, moved off a blank stretch)
    fn pick_one(&self, target: usize, radius: usize, want_b: bool) -> Result<Option<(usize, char, bool)>> {
        let (first, count) = self.range(target, radius);
        let mut cands = self.candidates(first, count)?;
        let has_content = |c: &[Candidate]| c.iter().any(|c| !grab::is_blank(&c.encode) && !c.source_blank);
        let mut moved = false;
        if !has_content(&cands) {
            let found = match self.first_with_content(first + count, true)? {
                Some(f) => Some(f),
                None => self.first_with_content(first, false)?,
            };
            if let Some(found) = found {
                moved = true;
                let center = if !self.smart {
                    found
                } else if found > target {
                    found + radius
                } else {
                    found.saturating_sub(radius)
                };
                let (first, count) = self.range(center.min(self.hi.saturating_sub(1)), radius);
                cands = self.candidates(first, count)?;
            }
        }
        let with_content: Vec<&Candidate> = cands
            .iter()
            .filter(|c| !grab::is_blank(&c.encode) && !c.source_blank)
            .collect();
        let mut pool: Vec<&Candidate> = if with_content.is_empty() {
            cands.iter().collect()
        } else {
            with_content
        };
        if want_b {
            let b: Vec<&Candidate> = pool
                .iter()
                .copied()
                .filter(|c| c.encode.pict_type == 'B')
                .collect();
            if !b.is_empty() {
                pool = b;
            }
        }
        let choice = if self.smart {
            pool.into_iter().max_by(|a, b| {
                a.sharpness
                    .total_cmp(&b.sharpness)
                    .then_with(|| b.frame.abs_diff(target).cmp(&a.frame.abs_diff(target)))
            })
        } else {
            pool.into_iter().next()
        };
        Ok(choice.map(|c| (c.frame, c.encode.pict_type, moved)))
    }
}

/// Comparison frames of the encode, each moved to a B frame when one is close (B frames are the
/// most compressed, so they show an encode's weaknesses best), never on a solid frame.
pub fn pick(
    picker: &Picker,
    targets: &[usize],
    valid: impl Fn(usize) -> bool,
    log: &dyn Fn(&str),
) -> Result<Picked> {
    let m = picker.matcher;
    let total = m.encode.frames;
    let sample: Vec<usize> = (0..10).map(|i| i * (total - 1) / 9).collect();
    let types = par_map(&sample, m.workers, |&n| picker.encode_window(n, 1))?;
    let want_b = types.iter().flatten().any(|g| g.pict_type == 'B');
    if !want_b {
        log("No 'B' frames detected in sample check, falling back early.");
    }
    let radius = if picker.smart {
        let spacing = ((picker.hi - picker.lo) / targets.len().max(1)).max(1);
        let r = ((m.encode.fps() * SHARP_RADIUS_SECONDS).round() as usize)
            .min(spacing / 2)
            .max(1);
        log(&format!(
            "Picking the sharpest frame within {r} frame(s) of each target (judged on the source)"
        ));
        r
    } else {
        0
    };
    let results = par_map(targets, m.workers, |&t| picker.pick_one(t, radius, want_b))?;
    let mut picked = Picked {
        frames: Vec::new(),
        types: HashMap::new(),
        skipped_blank: 0,
    };
    for (frame, kind, moved) in results.into_iter().flatten() {
        if moved {
            picked.skipped_blank += 1;
        }
        if valid(frame) && !picked.frames.contains(&frame) {
            picked.frames.push(frame);
            picked.types.insert(frame, kind);
        }
    }
    if picked.frames.is_empty() {
        bail!("No usable comparison frames (is the encode incomplete or corrupt?).");
    }
    Ok(picked)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn targets_are_spread_inside_the_trim() {
        let mut rng = Rng::new(Some(1));
        let (frames, lo, hi) = trimmed_targets(1000, 10, 10, 10, &mut rng).unwrap();
        assert_eq!((lo, hi), (100, 900));
        assert_eq!(frames.len(), 10);
        assert!(frames.iter().all(|f| (lo..hi).contains(f)));
        assert!(frames.windows(2).all(|w| w[1] - w[0] == 80));
        assert!(trimmed_targets(1000, 10, 60, 50, &mut rng).is_err());
    }

    #[test]
    fn seeded_runs_repeat() {
        let a = trimmed_targets(5000, 20, 12, 12, &mut Rng::new(Some(7))).unwrap();
        let b = trimmed_targets(5000, 20, 12, 12, &mut Rng::new(Some(7))).unwrap();
        assert_eq!(a.0, b.0);
        let picked = Rng::new(Some(3)).sample(&[1, 2, 3, 4, 5], 2);
        assert_eq!(picked.len(), 2);
        assert!(picked[0] < picked[1]);
    }
}
