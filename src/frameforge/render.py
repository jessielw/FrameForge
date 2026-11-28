"""Turning clips into the PNG sets: comparisons, sync references and sync candidates.

Layout (kept from FrameForge 1.x, callers rely on it):
    <output>/img_comparison/01a_source__<frame>.png, 01b_encode__<frame>.png, 02a_..., ...
    <output>/img_selected/                       (empty, for the caller's picks)
    <output>/img_sync/01b_encode__<frame>.png     (reference encode frames)
    <output>/img_sync/sync1|sync2/NNa_source__<frame>.png   (source frames around each reference)
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any

import numpy as np
from PIL import Image
import vapoursynth as vs

from frameforge._core import vs_core

COMPARISON_DIR = "img_comparison"
SELECTED_DIR = "img_selected"
SYNC_DIR = "img_sync"
SYNC_SUBDIRS = ("sync1", "sync2")
SYNC_RADIUS = 5

# The old fpng levels: 0 fast, 1 slow (default), 2 uncompressed.
PNG_LEVELS = {0: 1, 1: 6, 2: 0}

ImageCallback = Callable[[Path, int], None]


def to_rgb24(clip: vs.VideoNode) -> vs.VideoNode:
    """RGB24 for writing, honoring the clip's matrix (or HD/SD's usual one when it's unset)."""
    core = vs_core()
    if clip.format.color_family == vs.RGB:
        if clip.format.id == vs.RGB24:
            return clip
        return core.resize.Point(clip, format=vs.RGB24, dither_type="error_diffusion")
    matrix = clip.get_frame(0).props.get("_Matrix", 2)
    if matrix in (None, 2, 3) or not isinstance(matrix, int):
        matrix = 1 if clip.width > 1024 or clip.height > 576 else 6
    return core.resize.Spline36(clip, format=vs.RGB24, matrix_in=matrix, dither_type="error_diffusion")


def frame_to_image(frame: vs.VideoFrame) -> Image.Image:
    planes = [np.asarray(frame[i]) for i in range(frame.format.num_planes)]
    return Image.fromarray(np.ascontiguousarray(np.dstack(planes)), "RGB")


def write_pngs(
    clip: vs.VideoNode,
    jobs: Sequence[tuple[int, Path]],
    compression: int,
    on_image: ImageCallback | None = None,
    prefetch: int = 4,
) -> None:
    """Write `clip`'s frame n to path for each (n, path), decoding a few frames ahead."""
    rgb = to_rgb24(clip)
    level = PNG_LEVELS.get(compression, 6)
    pending: list[tuple[int, Path, Any]] = []
    queue = list(jobs)

    def fill() -> None:
        while queue and len(pending) < prefetch:
            n, path = queue.pop(0)
            pending.append((n, path, rgb.get_frame_async(n)))

    fill()
    while pending:
        n, path, future = pending.pop(0)
        fill()
        frame_to_image(future.result()).save(path, format="PNG", compress_level=level)
        if on_image:
            on_image(path, n)


@dataclass(frozen=True, slots=True)
class Layout:
    root: Path

    @property
    def comparison(self) -> Path:
        return self.root / COMPARISON_DIR

    @property
    def selected(self) -> Path:
        return self.root / SELECTED_DIR

    @property
    def sync(self) -> Path:
        return self.root / SYNC_DIR

    def create(self, with_sync: bool) -> None:
        self.comparison.mkdir(parents=True, exist_ok=True)
        self.selected.mkdir(parents=True, exist_ok=True)
        if with_sync:
            for sub in SYNC_SUBDIRS:
                (self.sync / sub).mkdir(parents=True, exist_ok=True)


def staging_dir(output: Path) -> Layout:
    """A hidden working folder inside the output folder (same drive: the final move is a rename)."""
    output.mkdir(parents=True, exist_ok=True)
    return Layout(Path(tempfile.mkdtemp(prefix=".frameforge-", dir=output)))


def comparison_jobs(
    layout: Layout, pairs: Sequence[tuple[int, int]]
) -> tuple[list[tuple[int, Path]], list[tuple[int, Path]]]:
    """(source jobs, encode jobs) for (source frame, encode frame) pairs."""
    src = [(s, layout.comparison / f"{i:02d}a_source__{s}.png") for i, (s, _) in enumerate(pairs, 1)]
    enc = [(e, layout.comparison / f"{i:02d}b_encode__{e}.png") for i, (_, e) in enumerate(pairs, 1)]
    return src, enc


def sync_candidates(reference_source_frame: int, source_length: int) -> list[int]:
    return [
        n
        for n in range(reference_source_frame - SYNC_RADIUS, reference_source_frame + SYNC_RADIUS + 1)
        if 0 <= n < source_length
    ]


def label(clip: vs.VideoNode, text: str, style: str) -> vs.VideoNode:
    return vs_core().sub.Subtitle(clip, text=text, style=style)


def publish(staged: Layout, output: Path, attempts: int = 10, wait: float = 3.0) -> None:
    """Replace the output's image folders with the staged ones, then drop the staging folder."""
    for name in (COMPARISON_DIR, SELECTED_DIR, SYNC_DIR):
        target = output / name
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    for item in sorted(staged.root.iterdir()):
        target = output / item.name
        for attempt in range(1, attempts + 1):
            try:
                if target.exists():
                    # A folder the caller pre-created (and an Explorer window may hold open).
                    for child in item.iterdir():
                        shutil.move(str(child), str(target / child.name))
                else:
                    item.rename(target)
                break
            except PermissionError:
                if attempt == attempts:
                    raise
                print(
                    f"Permission denied moving {item.name}, retrying in {wait:.0f} seconds (close "
                    f"files/folders/terminals open in '{output}')...",
                    flush=True,
                )
                time.sleep(wait)
    shutil.rmtree(staged.root, ignore_errors=True)


def discard(staged: Layout | None) -> None:
    if staged is not None:
        shutil.rmtree(staged.root, ignore_errors=True)
