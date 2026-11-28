"""One comparison run: index, sync, pick frames, render, publish."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import random

import vapoursynth as vs

from frameforge import frames as frame_picks, indexing, plugins, render, sync, videoforge
from frameforge._core import vs_core
from frameforge.errors import FrameForgeError
from frameforge.options import AdvancedResize, CompareOptions, Crop, FieldFilter, Indexer, SyncImages, ToneMap
from frameforge.progress import Reporter

VERIFY_SAMPLES = 8


def _crop(clip: vs.VideoNode, crop: Crop) -> vs.VideoNode:
    if not crop:
        return clip
    return vs_core().std.Crop(clip, left=crop.left, right=crop.right, top=crop.top, bottom=crop.bottom)


TRANSFER_PQ = 16
TRANSFER_HLG = 18


def _transfer(clip: vs.VideoNode) -> int | None:
    value = clip.get_frame(0).props.get("_Transfer")
    return value if isinstance(value, int) else None


def _should_tone_map(mode: ToneMap, source: vs.VideoNode, encode: vs.VideoNode, report: Reporter) -> bool:
    """Whether to tone map. The tonemapper only understands PQ, so auto looks at the clips' transfer."""
    transfers = {_transfer(source), _transfer(encode)}
    if mode is ToneMap.OFF:
        return False
    if mode is ToneMap.AUTO:
        if TRANSFER_PQ in transfers:
            report.info("PQ video detected, tone mapping to SDR (--no-tone-map to skip)")
            return True
        if TRANSFER_HLG in transfers:
            report.warning("HLG video detected; tone mapping only supports PQ, so the images are left as they are")
        return False
    if TRANSFER_PQ not in transfers:
        report.warning("--tone-map was given but the video isn't tagged PQ; the result may look wrong")
    return True


def _align_reference(source: vs.VideoNode, offset: int) -> vs.VideoNode:
    """The source with frame n being the one that pairs with encode frame n, for measuring brightness."""
    if offset > 0:
        return source[offset:]
    if offset < 0:
        return source[0] * -offset + source
    return source


def _match_size(source: vs.VideoNode, encode: vs.VideoNode, adv: AdvancedResize) -> vs.VideoNode:
    if (source.width, source.height) == (encode.width, encode.height) and not adv:
        return source
    return vs_core().resize.Spline36(
        source,
        width=encode.width,
        height=encode.height,
        src_left=adv.left,
        src_top=adv.top,
        src_width=float(source.width - (adv.left + adv.right)),
        src_height=float(source.height - (adv.top + adv.bottom)),
        dither_type="error_diffusion",
    )


def _spread(items: list[int], count: int) -> list[int]:
    if len(items) <= count:
        return list(items)
    step = (len(items) - 1) / (count - 1)
    return [items[round(i * step)] for i in range(count)]


def _verify_frames(picked: list[int], total: int, start_trim: int, end_trim: int) -> list[int]:
    """Encode frames to check the sync on: the picked frames, topped up to VERIFY_SAMPLES.

    A low --comparison-count leaves too few samples to tell (held frames in animation look the
    same at every nearby offset), so evenly spaced frames from the trimmed range are added.
    """
    if len(picked) >= VERIFY_SAMPLES:
        return _spread(picked, VERIFY_SAMPLES)
    lo = total * start_trim // 100
    hi = total - total * end_trim // 100
    step = (hi - lo) / VERIFY_SAMPLES
    extra = {lo + int((i + 0.5) * step) for i in range(VERIFY_SAMPLES)}
    return sorted(set(picked) | {n for n in extra if lo <= n < hi})


def _source_indexer(opts: CompareOptions, job: videoforge.VideoForgeJob | None, report: Reporter) -> Indexer:
    if opts.source_indexer is not None:
        return opts.source_indexer
    if job is None or job.source_filter is None or job.source_filter is opts.indexer:
        return opts.indexer
    if plugins.has(job.source_filter.namespace):
        report.info(
            f"Using {job.source_filter.value} for the source, as the encode's VideoForge job did "
            "(frame numbering must match)"
        )
        return job.source_filter
    report.warning(
        f"The encode's job indexed the source with {job.source_filter.value}, which isn't "
        f"available; using {opts.indexer.value} (the sync check will catch an offset)"
    )
    return opts.indexer


def run(opts: CompareOptions, report: Reporter) -> Path:
    for label, path in (("Source", opts.source), ("Encode", opts.encode)):
        if not path.is_file():
            raise FrameForgeError(f"{label} file not found: {path}")

    plugins.load_plugins(plugins.plugin_dirs(opts.plugin_dirs))

    job = videoforge.find_job(opts.source, opts.encode) if opts.use_videoforge else None
    if job is not None:
        report.info(f"VideoForge job found: {job.record}")
        if not opts.crop and job.crop:
            opts = replace(opts, crop=job.crop)

    cache_dir = opts.index_dir or indexing.default_cache_dir()
    source_indexer = _source_indexer(opts, job, report)

    # One after the other on purpose: opening two L-SMASH-Works sources at once from different
    # threads crashes the process (access violation, "Stream index 0 not found"), and over a
    # network share it only saved ~8% anyway.
    report.step("index_source", "Indexing source", 2)
    src = indexing.open_clip(
        opts.source,
        source_indexer,
        explicit_index=opts.source_index,
        candidates=indexing.source_index_candidates(opts.source, source_indexer, opts.use_videoforge),
        cache_dir=cache_dir,
    )
    if not src.rebuilt:
        report.info(f"Using existing index{f' ({src.reused_from})' if src.reused_from else ''}")
    report.step("index_source", "Source index completed", 15)

    report.step("index_encode", "\nIndexing encode", 15)
    enc = indexing.open_clip(
        opts.encode,
        opts.indexer,
        explicit_index=opts.encode_index,
        candidates=indexing.encode_index_candidates(opts.encode, opts.indexer, job),
        cache_dir=cache_dir,
    )
    if not enc.rebuilt:
        report.info(f"Using existing index{f' ({enc.reused_from})' if enc.reused_from else ''}")
    report.step("index_encode", "Encode index completed", 30)

    source, encode = src.clip, enc.clip

    report.step("sync", "\nChecking if encode has been de-interlaced", 30)
    plan = sync.plan(opts.field_filter, job, source, encode)
    raw_counts = (len(source), len(encode))
    source, encode = sync.apply(plan, source, encode)
    filtered = plan.script is not None or plan.kind not in (FieldFilter.NONE, FieldFilter.AUTO)
    if filtered:
        report.sync(
            f"Source: FPS={float(src.clip.fps):.3f} Frames={raw_counts[0]}\n"
            f"Encode: FPS={float(enc.clip.fps):.3f} Frames={raw_counts[1]}\n"
            f"Field filter ({plan.origin}): "
            f"{plan.description if plan.script else f'{plan.kind.value} ({plan.description})'} -> "
            f"source {len(source)} frames, encode {len(encode)} frames",
            plan=plan.kind.value,
            origin=plan.origin,
            side=plan.side.value,
            source_frames=len(source),
            encode_frames=len(encode),
        )
    else:
        report.step("sync", "No de-interlacing detected", 35)
    if abs(len(source) - len(encode)) > max(2, len(encode) // 200):
        report.warning(
            f"Source and encode still differ in length ({len(source)} vs {len(encode)} frames); "
            "comparisons may drift (see --field-filter)"
        )

    source = _match_size(_crop(source, opts.crop), encode, opts.advanced_resize)

    rng = random.Random(opts.seed)
    offset = opts.re_sync
    sync_confirmed = False
    if opts.frames:
        pairs = list(zip(opts.frames[0::2], opts.frames[1::2], strict=True))
        for s, e in pairs:
            if not (0 <= s < len(source) and 0 <= e < len(encode)):
                raise FrameForgeError(f"Frame pair {s}:{e} is out of range")
    else:
        source_len = len(source)
        picked = frame_picks.pick_comparison_frames(
            encode,
            opts.comparison_count,
            opts.start_trim,
            opts.end_trim,
            rng,
            valid=lambda n: 0 <= n + offset < source_len,
            log=report.info,
            # Judged at the offset known so far: the sync check below moves it by a few frames at
            # most, and sharpness barely changes over that.
            judge=source if opts.smart_picks else None,
            judge_offset=offset,
        )
        if opts.verify_sync:
            report.step("verify", "\nVerifying sync", 40)
            samples = _verify_frames(picked, len(encode), opts.start_trim, opts.end_trim)
            measured = sync.measure_offset(source, encode, samples, offset)
            sync_confirmed = measured.offset is not None
            if measured.narrowing:
                evidence = f"{measured.narrowing} of {measured.samples} samples rule out every other offset"
            else:
                evidence = f"{measured.agreeing} of {measured.samples} samples agree"
            if measured.offset is None:
                report.warning(
                    f"Sync check inconclusive ({measured.confident} of {measured.samples} samples "
                    "usable); check the img_sync images"
                )
            elif measured.offset == 0:
                report.sync(
                    f"Sync verified ({evidence})",
                    offset=offset,
                    measured=0,
                )
            else:
                offset += measured.offset
                report.sync(
                    f"Sync corrected by {measured.offset:+d} frame(s) ({evidence})",
                    offset=offset,
                    measured=measured.offset,
                )
        pairs = [(e + offset, e) for e in picked if 0 <= e + offset < source_len]

    if _should_tone_map(opts.tone_map, source, encode, report):
        from awsmfunc import DynamicTonemap

        # The encode is measured on the source frames it pairs with, so its brightness curve matches.
        reference = _align_reference(source, offset)
        source = DynamicTonemap(clip=source, libplacebo=False)
        encode = DynamicTonemap(clip=encode, reference=reference, libplacebo=False)

    plugins.require("sub", "the image titles")
    from awsmfunc import FrameInfo

    style = opts.style.ass()
    source_info = render.label(source, opts.source_title, style)
    encode_info = FrameInfo(clip=encode, title=opts.encode_title, style=style)

    output = opts.output_dir
    staged: render.Layout | None = None
    try:
        report.step("folders", "\nCreating temporary folders for images", 45)
        staged = render.staging_dir(output)
        with_sync = not opts.frames and (
            opts.sync_images is SyncImages.ALWAYS or (opts.sync_images is SyncImages.AUTO and not sync_confirmed)
        )
        if not opts.frames and not with_sync:
            report.info("Skipping the img_sync images (--sync-images)")
        staged.create(with_sync)
        report.step("folders", "Folder creation completed", 48)

        refs = frame_picks.pick_sync_references([e for _, e in pairs], rng) if with_sync else []
        sync_sets = [render.sync_candidates(e + offset, len(source)) for e in refs]
        total = 2 * len(pairs) + len(refs) + sum(len(s) for s in sync_sets)
        written = 0

        def on_image(path: Path, frame: int) -> None:
            nonlocal written
            written += 1
            report.image(path.parent.name, str(path), frame, 50 + (45 * written) // max(1, total))

        report.step("render", "\nGenerating screenshots, please wait", 50)
        writer = render.PngWriter(opts.png_compression, on_image)
        src_matrix, enc_matrix = render.clip_matrix(source), render.clip_matrix(encode)
        src_jobs, enc_jobs = render.comparison_jobs(staged, pairs)
        writer.add(source_info, src_jobs, src_matrix)
        writer.add(encode_info, enc_jobs, enc_matrix)

        if with_sync and refs:
            ref_style = opts.style.sync_ass(7)
            sync_style = opts.style.sync_ass(9)
            for i, e in enumerate(refs, 1):
                clip = render.label(encode, f"Reference\nFrame: {e}", ref_style)
                writer.add(clip, [(e, staged.sync / f"{i:02d}b_encode__{e}.png")], enc_matrix)
            for sub, candidates in zip(render.SYNC_SUBDIRS, sync_sets, strict=False):
                for j, s in enumerate(candidates, 1):
                    clip = render.label(source, f"Sync\nFrame: {s}", sync_style)
                    writer.add(clip, [(s, staged.sync / sub / f"{j:02d}a_source__{s}.png")], src_matrix)
            # Text callers count this line as a milestone; the images are written below, together.
            report.step("sync_frames", "\nGenerating a few sync frames")
        writer.run()
        report.step("render", "Screen generation completed", 95)

        report.step("output", "\nCreating final output folder", 95)
        report.step("output", "Folder creation completed", 96)
        report.step("output", "\nMoving generated images", 97)
        render.publish(staged, output)
        staged = None
        report.step("output", "Image move completed", 99)
    finally:
        render.discard(staged)

    return output
