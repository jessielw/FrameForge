//! One comparison run: read both videos, sync, pick frames, render, publish.

use std::path::PathBuf;

use anyhow::{Result, bail};
use serde_json::{Map, Value, json};

use crate::media::Media;
use crate::options::{CompareOptions, Crop, FieldFilter, SyncImages, ToneMap};
use crate::picks::{self, Picker, Rng};
use crate::progress::Reporter;
use crate::render::{self, ImageJob, Renderer, Side};
use crate::sync::{self, Matcher};
use crate::tools::{Tools, par_map, par_ordered};
use crate::videoforge;

const VERIFY_SAMPLES: usize = 8;
/// Source frames either side of each pick's estimate that its own match may move to.
const REFINE_RADIUS: usize = 3;

fn obj(value: Value) -> Map<String, Value> {
    match value {
        Value::Object(m) => m,
        _ => Map::new(),
    }
}

fn describe(m: &Media) -> String {
    let order = if m.field_order.interlaced() {
        ", interlaced"
    } else {
        ""
    };
    let hdr = if m.dovi_reshape {
        ", Dolby Vision profile 5 (reshaped on the CPU)"
    } else if m.is_pq() {
        ", PQ"
    } else if m.is_hlg() {
        ", HLG"
    } else {
        ""
    };
    format!(
        "{}x{}, {} frames @ {:.3} fps{order}{hdr}",
        m.width,
        m.height,
        m.frames,
        m.fps()
    )
}

/// The crop plus the advanced resize window, rounded to whole pixels.
fn total_crop(opts: &CompareOptions, report: &Reporter) -> Crop {
    let adv = opts.advanced_resize;
    if !adv.any() {
        return opts.crop;
    }
    let whole = |v: f64| v.round().max(0.0) as u32;
    if [adv.left, adv.right, adv.top, adv.bottom]
        .iter()
        .any(|v| v.fract() != 0.0)
    {
        report.info("Advanced resize is rounded to whole pixels");
    }
    Crop {
        left: opts.crop.left + whole(adv.left),
        right: opts.crop.right + whole(adv.right),
        top: opts.crop.top + whole(adv.top),
        bottom: opts.crop.bottom + whole(adv.bottom),
    }
}

fn tone_map(mode: ToneMap, source: &Media, encode: &Media, report: &Reporter) -> (bool, bool) {
    match mode {
        ToneMap::Off => (false, false),
        ToneMap::On => {
            if !source.is_pq() && !encode.is_pq() {
                report
                    .warning("--tone-map was given but the video isn't tagged PQ; the result may look wrong");
            }
            (true, true)
        }
        ToneMap::Auto => {
            if source.is_pq() || encode.is_pq() {
                report.info("PQ video detected, tone mapping to SDR (--no-tone-map to skip)");
            } else if source.is_hlg() || encode.is_hlg() {
                report.warning(
                    "HLG video detected; tone mapping only supports PQ, so the images are left as they are",
                );
            }
            (source.is_pq(), encode.is_pq())
        }
    }
}

pub fn run(mut opts: CompareOptions, tools: &Tools, report: &mut Reporter) -> Result<PathBuf> {
    for (label, path) in [("Source", &opts.source), ("Encode", &opts.encode)] {
        if !path.is_file() {
            bail!("{label} file not found: {}", path.display());
        }
    }
    opts.source = std::path::absolute(&opts.source)?;
    opts.encode = std::path::absolute(&opts.encode)?;
    let output = std::path::absolute(opts.output_dir())?;

    let job = if opts.use_videoforge {
        videoforge::find_job(&opts.source, &opts.encode)
    } else {
        None
    };
    if let Some(job) = &job {
        report.info(&format!("VideoForge job found: {}", job.record.display()));
        if !opts.crop.any() && job.crop.any() {
            opts.crop = job.crop;
        }
    }

    report.step("index_source", "Reading source", Some(2));
    let source = Media::probe(tools, &opts.source, opts.exact_timestamps)?;
    report.info(&format!("Source: {}", describe(&source)));
    report.step("index_source", "Source ready", Some(15));
    report.step("index_encode", "\nReading encode", Some(15));
    let encode = Media::probe(tools, &opts.encode, opts.exact_timestamps)?;
    report.info(&format!("Encode: {}", describe(&encode)));
    report.step("index_encode", "Encode ready", Some(30));

    report.step("sync", "\nChecking if encode has been de-interlaced", Some(30));
    let hint = job
        .as_ref()
        .and_then(|j| j.field_filter.as_ref())
        .map(|(n, k)| (n.as_str(), *k));
    let plan = sync::plan(opts.field_filter, hint, &source, &encode);
    if matches!(plan.filter, FieldFilter::None | FieldFilter::Auto) {
        report.step("sync", "No de-interlacing detected", Some(35));
    } else {
        report.sync(
            &format!(
                "Source: FPS={:.3} Frames={}\nEncode: FPS={:.3} Frames={}\nField filter ({}): {} ({})",
                source.fps(),
                source.frames,
                encode.fps(),
                encode.frames,
                plan.origin,
                plan.filter.as_str(),
                plan.description
            ),
            obj(json!({
                "plan": plan.filter.as_str(), "origin": plan.origin, "side": "source",
                "source_frames": source.frames, "encode_frames": encode.frames,
            })),
        );
    }
    if plan.mapping == sync::Mapping::Time {
        let (s, e) = (
            source.frames as f64 / source.fps(),
            encode.frames as f64 / encode.fps(),
        );
        if (s / e - 1.0).abs() > 0.02 {
            report.warning(&format!(
                "Source and encode differ in running time ({s:.0} s vs {e:.0} s); comparisons may drift (see --field-filter)"
            ));
        }
    }

    let crop = total_crop(&opts, report);
    let matcher = Matcher {
        tools,
        plan: &plan,
        source: &source,
        encode: &encode,
        source_view: sync::source_view(&plan, &source, &crop, &encode),
        encode_view: sync::encode_view(&encode),
        workers: opts.workers,
    };

    let mut rng = Rng::new(opts.seed);
    let mut offset = opts.re_sync;
    let mut sync_confirmed = false;
    let pairs: Vec<(usize, usize)>;
    let mut types = std::collections::HashMap::new();
    if let Some(explicit) = &opts.frames {
        for &(s, e) in explicit {
            if s >= source.frames || e >= encode.frames {
                bail!("Frame pair {s}:{e} is out of range");
            }
        }
        pairs = explicit.clone();
        let frames: Vec<usize> = pairs.iter().map(|p| p.1).collect();
        let grabbed = par_map(&frames, opts.workers, |&e| {
            crate::grab::window(tools, &encode, e, 1, &matcher.encode_view)
        })?;
        for (e, g) in frames.iter().zip(grabbed) {
            types.insert(*e, g.first().map_or('?', |g| g.pict_type));
        }
    } else {
        let (targets, lo, hi) = picks::trimmed_targets(
            encode.frames,
            opts.comparison_count,
            opts.start_trim,
            opts.end_trim,
            &mut rng,
        )?;
        report.info(&format!(
            "\nGenerating {} 'B' frames for comparison images (Trimmed Range: {lo} - {hi})",
            opts.comparison_count
        ));
        let picker = Picker {
            matcher: &matcher,
            smart: opts.smart_picks,
            offset,
            lo,
            hi,
        };
        let src_frames = source.frames as i64;
        let valid = |n: usize| {
            let s = sync::estimate(&plan, &source, &encode, n) as i64 + offset;
            (0..src_frames).contains(&s)
        };
        let log = |m: &str| report.info(m);
        let picked = picks::pick(&picker, &targets, valid, &log)?;
        if picked.skipped_blank > 0 {
            report.info(&format!(
                "Moved {} pick(s) off solid black/flat frames",
                picked.skipped_blank
            ));
        }
        report.info(&format!("Finished generating {} 'B' frames", picked.frames.len()));
        types = picked.types;

        let jitter = i64::from(plan.filter == FieldFilter::Ivtc);
        if opts.verify_sync {
            report.step("verify", "\nVerifying sync", Some(40));
            let samples = sync::verify_frames(
                &picked.frames,
                encode.frames,
                opts.start_trim,
                opts.end_trim,
                VERIFY_SAMPLES,
            );
            let radius = ((encode.fps() * 2.0).round() as usize).clamp(8, 60);
            let measured = sync::agree(&matcher.sample(&samples, offset, radius)?, jitter);
            let evidence = format!("{} of {} samples agree", measured.agreeing, measured.samples);
            match measured.offset {
                None => report.warning(&format!(
                    "Sync check inconclusive ({} of {} samples usable); check the img_sync images",
                    measured.confident, measured.samples
                )),
                Some(found) => {
                    sync_confirmed = true;
                    let moved = found - offset;
                    offset = found;
                    let message = if moved == 0 {
                        format!("Sync verified ({evidence})")
                    } else {
                        format!("Sync corrected by {moved:+} frame(s) ({evidence})")
                    };
                    report.sync(&message, obj(json!({"offset": offset, "measured": moved})));
                }
            }
            let (refined, own) = sync::pair_up(&matcher, &picked.frames, offset, REFINE_RADIUS, jitter)?;
            if own > 0 {
                report.info(&format!(
                    "{own} pair(s) matched on their own picture rather than the overall offset"
                ));
            }
            pairs = refined;
        } else {
            pairs = picked
                .frames
                .iter()
                .filter_map(|&e| {
                    let s = sync::estimate(&plan, &source, &encode, e) as i64 + offset;
                    (0..src_frames).contains(&s).then_some((s as usize, e))
                })
                .collect();
        }
    }
    if pairs.is_empty() {
        bail!("No comparison pairs left (check --re-sync and the trims)");
    }

    let (tone_source, tone_encode) = tone_map(opts.tone_map, &source, &encode, report);

    report.step("folders", "\nCreating temporary folders for images", Some(45));
    let staged = render::staging_dir(&output)?;
    let result = (|| -> Result<()> {
        let with_sync = opts.frames.is_none()
            && (opts.sync_images == SyncImages::Always
                || (opts.sync_images == SyncImages::Auto && !sync_confirmed));
        if opts.frames.is_none() && !with_sync {
            report.info("Skipping the img_sync images (--sync-images)");
        }
        staged.create(with_sync)?;
        report.step("folders", "Folder creation completed", Some(48));

        let style = opts.style.ass();
        let mut jobs = Vec::new();
        for (i, &(s, _)) in pairs.iter().enumerate() {
            jobs.push(ImageJob {
                side: Side::Source,
                frame: s,
                path: staged.comparison().join(format!("{:02}a_source__{s}.png", i + 1)),
                text: opts.source_title.clone(),
                style: style.clone(),
                kind: render::COMPARISON_DIR.into(),
            });
        }
        for (i, &(_, e)) in pairs.iter().enumerate() {
            let t = types.get(&e).copied().unwrap_or('?');
            jobs.push(ImageJob {
                side: Side::Encode,
                frame: e,
                path: staged.comparison().join(format!("{:02}b_encode__{e}.png", i + 1)),
                text: format!(
                    "Frame {e} of {}\nPicture type: {t}\n{}",
                    encode.frames, opts.encode_title
                ),
                style: style.clone(),
                kind: render::COMPARISON_DIR.into(),
            });
        }
        if with_sync {
            let refs = rng.sample(&pairs, 2);
            for (i, &(_, e)) in refs.iter().enumerate() {
                jobs.push(ImageJob {
                    side: Side::Encode,
                    frame: e,
                    path: staged.sync().join(format!("{:02}b_encode__{e}.png", i + 1)),
                    text: format!("Reference\nFrame: {e}"),
                    style: opts.style.sync_ass(7),
                    kind: render::SYNC_DIR.into(),
                });
            }
            for (sub, &(s, _)) in render::SYNC_SUBDIRS.iter().zip(&refs) {
                let lo = (s as i64 - render::SYNC_RADIUS).max(0);
                let hi = (s as i64 + render::SYNC_RADIUS).min(source.frames as i64 - 1);
                for (j, n) in (lo..=hi).enumerate() {
                    jobs.push(ImageJob {
                        side: Side::Source,
                        frame: n as usize,
                        path: staged
                            .sync()
                            .join(sub)
                            .join(format!("{:02}a_source__{n}.png", j + 1)),
                        text: format!("Sync\nFrame: {n}"),
                        style: opts.style.sync_ass(9),
                        kind: (*sub).into(),
                    });
                }
            }
        }

        report.step("render", "\nGenerating screenshots, please wait", Some(50));
        if with_sync {
            report.step("sync_frames", "\nGenerating a few sync frames", None);
        }
        let renderer = Renderer {
            tools,
            source: &source,
            encode: &encode,
            source_chain: render::side_chain(
                &source,
                plan.prefilter.clone(),
                &crop,
                encode.width,
                encode.height,
                tone_source,
            ),
            encode_chain: render::side_chain(
                &encode,
                None,
                &Crop::default(),
                encode.width,
                encode.height,
                tone_encode,
            ),
            labels: staged.labels(),
            png_level: render::png_level(opts.png_compression),
        };
        let indexed: Vec<(usize, &ImageJob)> = jobs.iter().enumerate().collect();
        let total = jobs.len().max(1);
        par_ordered(
            &indexed,
            opts.workers,
            |(i, job)| renderer.write(*i, job),
            |i, ()| {
                let job = &jobs[i];
                report.image(
                    &job.kind,
                    &output.join(job.path.strip_prefix(&staged.root).unwrap_or(&job.path)),
                    job.frame,
                    50 + (45 * (i + 1) / total) as u32,
                );
                Ok(())
            },
        )?;
        report.step("render", "Screen generation completed", Some(95));

        report.step("output", "\nCreating final output folder", Some(95));
        report.step("output", "Folder creation completed", Some(96));
        report.step("output", "\nMoving generated images", Some(97));
        render::publish(&staged, &output, &|m| report.info(m))?;
        report.step("output", "Image move completed", Some(99));
        Ok(())
    })();
    if result.is_err() {
        render::discard(&staged);
    }
    result?;
    Ok(output)
}
