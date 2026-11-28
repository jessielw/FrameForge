"""Turning clips into the PNG sets: comparisons, sync references and sync candidates.

Layout (kept from FrameForge 1.x, callers rely on it):
    <output>/img_comparison/01a_source__<frame>.png, 01b_encode__<frame>.png, 02a_..., ...
    <output>/img_selected/                       (empty, for the caller's picks)
    <output>/img_sync/01b_encode__<frame>.png     (reference encode frames)
    <output>/img_sync/sync1|sync2/NNa_source__<frame>.png   (source frames around each reference)
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import os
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


def clip_matrix(clip: vs.VideoNode) -> int:
    """The YUV matrix to convert with: the clip's own, or HD/SD's usual one when it's unset."""
    matrix = clip.get_frame(0).props.get("_Matrix", 2)
    if matrix in (None, 2, 3) or not isinstance(matrix, int):
        matrix = 1 if clip.width > 1024 or clip.height > 576 else 6
    return matrix


def to_rgb24(clip: vs.VideoNode, matrix: int | None = None) -> vs.VideoNode:
    """RGB24 for writing. `matrix` saves reading it from frame 0 when the caller already knows it."""
    core = vs_core()
    if clip.format.color_family == vs.RGB:
        if clip.format.id == vs.RGB24:
            return clip
        return core.resize.Point(clip, format=vs.RGB24, dither_type="error_diffusion")
    if matrix is None:
        matrix = clip_matrix(clip)
    return core.resize.Spline36(clip, format=vs.RGB24, matrix_in=matrix, dither_type="error_diffusion")


def frame_to_image(frame: vs.VideoFrame) -> Image.Image:
    planes = [np.asarray(frame[i]) for i in range(frame.format.num_planes)]
    return Image.fromarray(np.ascontiguousarray(np.dstack(planes)), "RGB")


def default_workers() -> int:
    return max(1, min(8, os.cpu_count() or 1))


class PngWriter:
    """Writes queued frames as PNGs: VapourSynth decodes a few ahead while a thread pool compresses.

    Pillow releases the GIL while compressing, so the threads run in parallel. Images are reported
    to `on_image` in the order they were queued.
    """

    def __init__(
        self,
        compression: int,
        on_image: ImageCallback | None = None,
        workers: int | None = None,
        prefetch: int | None = None,
    ) -> None:
        self.level = PNG_LEVELS.get(compression, 6)
        self.on_image = on_image
        self.workers = workers or default_workers()
        self.prefetch = prefetch or self.workers + 2
        self._jobs: list[tuple[vs.VideoNode, int, Path]] = []

    def add(self, clip: vs.VideoNode, jobs: Sequence[tuple[int, Path]], matrix: int | None = None) -> None:
        """Queue `clip`'s frame n for each (n, path)."""
        if not jobs:
            return
        rgb = to_rgb24(clip, matrix)
        self._jobs += [(rgb, n, path) for n, path in jobs]

    def __len__(self) -> int:
        return len(self._jobs)

    def _save(self, frame: vs.VideoFrame, path: Path) -> None:
        frame_to_image(frame).save(path, format="PNG", compress_level=self.level)

    def run(self) -> None:
        jobs, self._jobs = deque(self._jobs), []
        decoding: deque[tuple[int, Path, Any]] = deque()
        saving: deque[tuple[int, Path, Future[None]]] = deque()

        def report_done(limit: int) -> None:
            while len(saving) > limit:
                n, path, future = saving.popleft()
                future.result()
                if self.on_image:
                    self.on_image(path, n)

        with ThreadPoolExecutor(self.workers, thread_name_prefix="png") as pool:
            while jobs or decoding:
                while jobs and len(decoding) < self.prefetch:
                    clip, n, path = jobs.popleft()
                    decoding.append((n, path, clip.get_frame_async(n)))
                n, path, frame_future = decoding.popleft()
                saving.append((n, path, pool.submit(self._save, frame_future.result(), path)))
                report_done(2 * self.workers)  # bounds the frames held in memory
            report_done(0)


def write_pngs(
    clip: vs.VideoNode,
    jobs: Sequence[tuple[int, Path]],
    compression: int,
    on_image: ImageCallback | None = None,
) -> None:
    """Write `clip`'s frame n to path for each (n, path)."""
    writer = PngWriter(compression, on_image)
    writer.add(clip, jobs)
    writer.run()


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
