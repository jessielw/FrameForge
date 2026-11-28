"""The `frameforge` command.

    frameforge --source SRC --encode ENC [options]     generate a comparison set
    frameforge doctor                                  show VapourSynth, plugins and paths

Every flag of FrameForge 1.x is still accepted with the same meaning.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from frameforge import __version__
from frameforge.errors import FrameForgeError
from frameforge.frames import parse_frame_pairs
from frameforge.options import (
    AdvancedResize,
    CompareOptions,
    Crop,
    FieldFilter,
    Indexer,
    SubtitleStyle,
    SyncImages,
    ToneMap,
    hex_to_ass,
)
from frameforge.progress import ProgressFormat, Reporter

PROG = "FrameForge"


def _ranged(lo: int, hi: int):
    def check(value: str) -> int:
        number = int(value)
        if not lo <= number <= hi:
            raise argparse.ArgumentTypeError(f"must be between {lo} and {hi}")
        return number

    return check


def _color(value: str) -> str:
    try:
        hex_to_ass(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return value


def _frames(value: str) -> tuple[int, ...]:
    try:
        return parse_frame_pairs(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=PROG,
        description="Frame-accurate source vs encode comparison screenshots (VapourSynth).",
        epilog="Run `frameforge doctor` to check VapourSynth and the plugins.",
    )
    p.add_argument("-v", "--version", action="version", version=f"{PROG} v{__version__}")

    io = p.add_argument_group("input/output")
    io.add_argument("--source", type=Path, help="source (reference) video")
    io.add_argument("--encode", type=Path, help="encoded video")
    io.add_argument("--image-dir", type=Path, help="output folder (default: <encode>_images next to the encode)")
    io.add_argument(
        "--progress",
        choices=[f.value for f in ProgressFormat],
        default="text",
        help="progress output: text (default) or json (one event per line)",
    )

    idx = p.add_argument_group("indexing")
    idx.add_argument(
        "--indexer", choices=[i.value for i in Indexer], default=Indexer.LSMASH.value, help="indexer (default lsmash)"
    )
    idx.add_argument(
        "--source-indexer",
        choices=[i.value for i in Indexer],
        help="indexer for the source only (default: the encode's VideoForge job's, else --indexer)",
    )
    idx.add_argument("--source-index-path", type=Path, help="source index to use/create")
    idx.add_argument("--encode-index-path", type=Path, help="encode index to use/create")
    idx.add_argument("--index-dir", type=Path, help="cache folder for the indexes FrameForge builds")
    idx.add_argument(
        "--plugin-dir", type=Path, action="append", default=[], help="extra VapourSynth plugin folder (repeatable)"
    )

    sync = p.add_argument_group("sync")
    sync.add_argument(
        "--field-filter",
        choices=[f.value for f in FieldFilter],
        default=FieldFilter.AUTO.value,
        help="how the source is matched to the encode's frames: auto (default: the encode's "
        "VideoForge job, else inferred from frame counts), none, ivtc (VFM+VDecimate), "
        "select-even (half rate), assume-fps",
    )
    sync.add_argument(
        "--no-videoforge", action="store_true", help="ignore VideoForge job records and indexes next to the source"
    )
    sync.add_argument("--no-verify-sync", action="store_true", help="skip the image-similarity sync check")
    sync.add_argument(
        "--sync-images",
        choices=[s.value for s in SyncImages],
        default=SyncImages.ALWAYS.value,
        help="when to write the img_sync images for checking the sync by eye: always (default), "
        "auto (only when the sync check is off or inconclusive), never",
    )
    sync.add_argument(
        "--re-sync", type=int, default=0, help="frames added to the source frame numbers (e.g. --re-sync=-3)"
    )

    pick = p.add_argument_group("frames")
    pick.add_argument(
        "--frames",
        type=_frames,
        help="exact source:encode frame pairs (e.g. 1500:1500:3000:3001); disables sync images",
    )
    pick.add_argument(
        "--comparison-count", type=_ranged(1, 1000), default=20, help="comparisons to generate (default 20)"
    )
    pick.add_argument(
        "--smart-picks",
        action="store_true",
        help="move each pick to the sharpest, stillest frame within half a second "
        "(avoids motion blur, cuts and soft focus; judged on the source)",
    )
    pick.add_argument(
        "--start-trim", type=_ranged(0, 100), default=12, help="percent of the encode skipped at the start (default 12)"
    )
    pick.add_argument(
        "--end-trim", type=_ranged(0, 100), default=12, help="percent of the encode skipped at the end (default 12)"
    )
    pick.add_argument("--seed", type=int, help="seed for the random frame picks")

    img = p.add_argument_group("image")
    img.add_argument("--left-crop", type=int, default=0, help="source crop, left")
    img.add_argument("--right-crop", type=int, default=0, help="source crop, right")
    img.add_argument("--top-crop", type=int, default=0, help="source crop, top")
    img.add_argument("--bottom-crop", type=int, default=0, help="source crop, bottom")
    img.add_argument("--adv-resize-left", type=float, default=0.0, help="advanced resize: src_left")
    img.add_argument("--adv-resize-right", type=float, default=0.0, help="advanced resize: taken off the right")
    img.add_argument("--adv-resize-top", type=float, default=0.0, help="advanced resize: src_top")
    img.add_argument("--adv-resize-bottom", type=float, default=0.0, help="advanced resize: taken off the bottom")
    img.add_argument(
        "--tone-map",
        nargs="?",
        const=ToneMap.ON.value,
        default=ToneMap.AUTO.value,
        choices=[t.value for t in ToneMap],
        help="tone map HDR to SDR: auto (default) when the video is PQ, on, or off; bare --tone-map forces on",
    )
    img.add_argument(
        "--no-tone-map",
        action="store_const",
        const=ToneMap.OFF.value,
        dest="tone_map",
        help="same as --tone-map off",
    )
    img.add_argument(
        "--fpng-compression",
        "--png-compression",
        dest="png_compression",
        type=int,
        choices=(0, 1, 2),
        default=1,
        help="PNG compression: 0 fast, 1 slow (default), 2 none",
    )
    img.add_argument("--img-lib", choices=["fpng", "imwri"], help=argparse.SUPPRESS)  # 1.x; PNGs use Pillow now

    sub = p.add_argument_group("titles")
    sub.add_argument("--source-sub-title", default="Source", help="title on the source images")
    sub.add_argument(
        "--encode-sub-title",
        "--release-sub-title",
        dest="encode_sub_title",
        default="Encode",
        help="title on the encode images",
    )
    sub.add_argument("--sub-color", type=_color, help='text color, e.g. "#fff000"')
    sub.add_argument("--sub-secondary-color", type=_color, help="secondary color")
    sub.add_argument("--sub-outline-color", type=_color, help="outline color")
    sub.add_argument("--sub-back-color", type=_color, help="back (shadow/box) color")
    sub.add_argument("--sub-size", type=int, default=20, help="font size (default 20)")
    sub.add_argument(
        "--sub-alignment",
        type=int,
        choices=range(1, 10),
        default=7,
        metavar="{1..9}",
        help="numpad position (7 top left, default)",
    )
    sub.add_argument("--sub-font-name", default="Segoe UI", help="font (default Segoe UI)")
    sub.add_argument("--sub-bold", type=int, choices=(0, 1), default=1)
    sub.add_argument("--sub-italic", type=int, choices=(0, 1), default=0)
    sub.add_argument("--sub-underline", type=int, choices=(0, 1), default=0)
    sub.add_argument("--sub-strikeout", type=int, choices=(0, 1), default=0)
    sub.add_argument("--sub-scale-x", type=_ranged(1, 100), default=100)
    sub.add_argument("--sub-scale-y", type=_ranged(1, 100), default=100)
    sub.add_argument("--sub-spacing", type=int, default=0)
    sub.add_argument(
        "--sub-border-style", type=int, choices=(0, 1, 3), default=0, help="0 off, 1 outline, 3 opaque box"
    )
    sub.add_argument("--sub-outline-width", type=int, default=1)
    sub.add_argument("--sub-shadow-depth", type=int, default=0)
    sub.add_argument("--sub-left-margin", type=int, default=10)
    sub.add_argument("--sub-right-margin", type=int, default=10)
    sub.add_argument("--sub-vertical-margin", type=int, default=10)
    return p


def options_from_args(args: argparse.Namespace) -> CompareOptions:
    return CompareOptions(
        source=args.source,
        encode=args.encode,
        image_dir=args.image_dir,
        indexer=Indexer(args.indexer),
        source_indexer=Indexer(args.source_indexer) if args.source_indexer else None,
        source_index=args.source_index_path,
        encode_index=args.encode_index_path,
        index_dir=args.index_dir,
        frames=args.frames,
        comparison_count=args.comparison_count,
        smart_picks=args.smart_picks,
        start_trim=args.start_trim,
        end_trim=args.end_trim,
        crop=Crop(args.left_crop, args.right_crop, args.top_crop, args.bottom_crop),
        advanced_resize=AdvancedResize(
            args.adv_resize_left, args.adv_resize_right, args.adv_resize_top, args.adv_resize_bottom
        ),
        tone_map=ToneMap(args.tone_map),
        field_filter=FieldFilter(args.field_filter),
        use_videoforge=not args.no_videoforge,
        verify_sync=not args.no_verify_sync,
        sync_images=SyncImages(args.sync_images),
        re_sync=args.re_sync,
        png_compression=args.png_compression,
        source_title=args.source_sub_title,
        encode_title=args.encode_sub_title,
        style=SubtitleStyle(
            font_name=args.sub_font_name,
            size=args.sub_size,
            color=args.sub_color,
            secondary_color=args.sub_secondary_color,
            outline_color=args.sub_outline_color,
            back_color=args.sub_back_color,
            bold=args.sub_bold,
            italic=args.sub_italic,
            underline=args.sub_underline,
            strikeout=args.sub_strikeout,
            scale_x=args.sub_scale_x,
            scale_y=args.sub_scale_y,
            spacing=args.sub_spacing,
            border_style=args.sub_border_style,
            outline_width=args.sub_outline_width,
            shadow_depth=args.sub_shadow_depth,
            alignment=args.sub_alignment,
            left_margin=args.sub_left_margin,
            right_margin=args.sub_right_margin,
            vertical_margin=args.sub_vertical_margin,
        ),
        plugin_dirs=tuple(args.plugin_dir),
        seed=args.seed,
    )


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # A pipe on Windows gets the ANSI code page: never crash on a file name it can't encode.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
    if argv[:1] == ["doctor"]:
        from frameforge.doctor import doctor

        return doctor(argv[1:])

    parser = build_parser()
    if not argv:
        parser.print_help()
        return 1
    args = parser.parse_args(argv)
    report = Reporter(ProgressFormat(args.progress))

    if args.source is None or args.encode is None:
        report.error("Both --source and --encode are needed (see --help)")
        return 2
    if "--release-sub-title" in argv:
        report.warning("'--release-sub-title' is deprecated; use '--encode-sub-title'")
    checks = (
        ("encode", args.encode_index_path, Indexer(args.indexer)),
        ("source", args.source_index_path, Indexer(args.source_indexer or args.indexer)),
    )
    for side, path, indexer in checks:
        if path is not None and path.suffix.casefold() != indexer.suffix:
            report.error(f"The {side} index for {indexer.value} must end in {indexer.suffix}: {path}")
            return 2

    try:
        from frameforge.pipeline import run

        output = run(options_from_args(args), report)
    except FrameForgeError as error:
        report.error(str(error))
        return 1
    except KeyboardInterrupt:
        report.error("KeyboardInterrupt, exiting...")
        return 130
    except Exception as error:  # the last line of defense: one readable line, not a traceback
        report.error(f"Unhandled Exception: {type(error).__name__}: {error}")
        return 1
    report.done(str(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
