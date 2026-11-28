from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from frameforge.cli import build_parser, main, options_from_args
from frameforge.options import FieldFilter, Indexer, SubtitleStyle, ToneMap, hex_to_ass
from frameforge.progress import ProgressFormat, Reporter

# The arguments a calling program (a GUI driving FrameForge as a subprocess) sends.
CALLER_ARGS = [
    "--source", "src.mkv", "--encode", "enc.mkv",
    "--sub-color", "#fff000", "--sub-outline-color", "#000000", "--sub-size", "20", "--sub-alignment", "7",
    "--indexer", "lsmash", "--encode-index-path", "cache/enc-abc.lwi",
    "--image-dir", "out", "--left-crop", "0", "--right-crop", "0", "--top-crop", "140", "--bottom-crop", "140",
    "--adv-resize-left", "0.5", "--tone-map", "--comparison-count", "12", "--re-sync=-3",
    "--source-sub-title", "Source", "--encode-sub-title", "Group",
]  # fmt: skip


def test_caller_arguments_still_parse() -> None:
    opts = options_from_args(build_parser().parse_args(CALLER_ARGS))
    assert opts.indexer is Indexer.LSMASH
    assert opts.encode_index == Path("cache/enc-abc.lwi")
    assert opts.crop.top == 140 and opts.crop.bottom == 140
    assert opts.advanced_resize.left == 0.5
    assert opts.re_sync == -3
    assert opts.comparison_count == 12
    assert opts.tone_map is ToneMap.ON
    assert opts.encode_title == "Group"
    assert opts.field_filter is FieldFilter.AUTO
    assert opts.style.color == "#fff000"


def test_tone_map_defaults_to_auto_with_an_opt_out() -> None:
    def mode(*extra: str) -> ToneMap:
        return options_from_args(build_parser().parse_args(["--source", "a", "--encode", "b", *extra])).tone_map

    assert mode() is ToneMap.AUTO
    assert mode("--tone-map") is ToneMap.ON
    assert mode("--tone-map", "off") is ToneMap.OFF
    assert mode("--no-tone-map") is ToneMap.OFF


def test_removed_1x_flags_are_rejected(capsys) -> None:
    for flag in ("--img-lib", "--release-sub-title", "--fpng-compression"):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--source", "a", "--encode", "b", flag, "X"])
        assert "unrecognized arguments" in capsys.readouterr().err


def test_mismatched_index_suffix_is_rejected(capsys) -> None:
    assert main(["--source", "a", "--encode", "b", "--encode-index-path", "x.ffindex"]) == 2
    assert "must end in .lwi" in capsys.readouterr().err


def test_missing_inputs(capsys) -> None:
    assert main(["--source", "a"]) == 2


def test_ass_style() -> None:
    assert hex_to_ass("#112233") == "&H332211"
    style = SubtitleStyle(color="#fff000").ass()
    assert style.startswith("Segoe UI,20,&H00F0FF,&H00000000,")
    assert style.endswith(",7,10,10,10,1")


def test_json_progress_lines() -> None:
    out = io.StringIO()
    reporter = Reporter(ProgressFormat.JSON, out=out, err=out)
    reporter.step("index_source", "Source index completed", 15)
    reporter.done("C:/out")
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert events[0] == {"event": "step", "step": "index_source", "message": "Source index completed",
                         "progress": 15}  # fmt: skip
    assert events[1]["event"] == "done" and events[1]["progress"] == 100


def test_text_progress_keeps_the_lines_callers_match() -> None:
    out = io.StringIO()
    reporter = Reporter(out=out, err=out)
    reporter.step("x", "Source index completed")
    reporter.done("C:/out")
    assert out.getvalue().splitlines() == ["Source index completed", "", "Output: C:/out"]


def test_smart_picks_flag() -> None:
    base = ["--source", "a", "--encode", "b"]
    assert not options_from_args(build_parser().parse_args(base)).smart_picks
    assert options_from_args(build_parser().parse_args([*base, "--smart-picks"])).smart_picks
