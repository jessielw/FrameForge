"""Opening the source and encode with an indexer, reusing the indexes other tools left behind.

Indexes found next to the media (VideoForge's `*_tmp`, StaxRip's `*_temp`, FrameForge 1.x's) are
never written to: they are copied into FrameForge's own cache folder first, where the indexer may
rebuild them if they turn out stale or from another version. An index path given explicitly
(--source-index-path / --encode-index-path) is used, and written, in place.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys

import vapoursynth as vs

from frameforge import plugins
from frameforge._core import vs_core
from frameforge.options import Indexer
from frameforge.videoforge import VideoForgeJob, work_dir

CACHE_MAX_ENTRIES = 40


@dataclass(frozen=True, slots=True)
class OpenedClip:
    clip: vs.VideoNode
    index: Path
    reused_from: Path | None
    """The index the cache copy came from, when one was reused."""
    rebuilt: bool


def default_cache_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "frameforge" / "indexes"


def cache_index_path(media: Path, indexer: Indexer, cache_dir: Path) -> Path:
    """A cache file name unique to the media's path, size and mtime (a re-encode gets a new one)."""
    # absolute(), not resolve(): resolving a mapped network drive can take minutes on Windows.
    resolved = media.absolute()
    stat = resolved.stat()
    identity = f"{resolved}\0{stat.st_size}\0{stat.st_mtime_ns}\0{indexer.value}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", media.stem).strip("._") or "media"
    return cache_dir / f"{stem[:48]}-{digest}{indexer.suffix}"


def source_index_candidates(source: Path, indexer: Indexer, use_videoforge: bool) -> list[Path]:
    sfx = indexer.suffix
    candidates: list[Path] = []
    if use_videoforge:
        candidates.append(work_dir(source) / f"{source.name}{sfx}")
    for staxrip in (source.parent / f"{source.stem}_temp", source.parent / f"{source.name}_temp"):
        candidates.append(staxrip / f"temp{sfx}")
    candidates += [source.with_suffix(sfx), source.parent / f"{source.name}{sfx}"]
    return candidates


def encode_index_candidates(encode: Path, indexer: Indexer, job: VideoForgeJob | None) -> list[Path]:
    sfx = indexer.suffix
    candidates: list[Path] = []
    if job is not None:
        candidates.append(job.encode_index(indexer))
    candidates += [encode.with_suffix(sfx), encode.parent / f"{encode.name}{sfx}"]
    return candidates


def _usable(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _opener(indexer: Indexer) -> Callable[[Path, Path], vs.VideoNode]:
    plugins.require(indexer.namespace, f"the {indexer.value} indexer")
    core = vs_core()
    if indexer is Indexer.FFMS2:
        return lambda media, index: core.ffms2.Source(str(media), cachefile=str(index))
    return lambda media, index: core.lsmas.LWLibavSource(str(media), cachefile=str(index))


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns
    except OSError:
        return None


def _open(open_fn: Callable[[Path, Path], vs.VideoNode], media: Path, index: Path) -> tuple[vs.VideoNode, bool]:
    """Open with `index`, rebuilding it once if the indexer rejects it. Returns (clip, rebuilt)."""
    before = _signature(index) if _usable(index) else None
    try:
        clip = open_fn(media, index)
    except vs.Error:
        index.unlink(missing_ok=True)
        clip = open_fn(media, index)
        return clip, True
    return clip, before is None or _signature(index) != before


def open_clip(
    media: Path,
    indexer: Indexer,
    *,
    explicit_index: Path | None,
    candidates: Iterable[Path],
    cache_dir: Path,
) -> OpenedClip:
    open_fn = _opener(indexer)

    if explicit_index is not None:
        # A 0-byte file is a placeholder meaning "build the index here" (a calling program can create one).
        if explicit_index.is_file() and explicit_index.stat().st_size == 0:
            explicit_index.unlink()
        explicit_index.parent.mkdir(parents=True, exist_ok=True)
        clip, rebuilt = _open(open_fn, media, explicit_index)
        return OpenedClip(clip, explicit_index, None, rebuilt)

    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_index_path(media, indexer, cache_dir)
    reused_from: Path | None = None
    if not _usable(target):
        for candidate in candidates:
            if not _usable(candidate):
                continue
            try:
                shutil.copyfile(candidate, target)
            except OSError:
                continue
            reused_from = candidate
            break

    clip, rebuilt = _open(open_fn, media, target)
    if rebuilt:
        reused_from = None
    try:
        os.utime(target)  # most recently used survives pruning
    except OSError:
        pass
    prune_cache(cache_dir, keep=target)
    return OpenedClip(clip, target, reused_from, rebuilt)


def prune_cache(cache_dir: Path, keep: Path, max_entries: int = CACHE_MAX_ENTRIES) -> None:
    entries: list[tuple[int, Path]] = []
    for entry in cache_dir.iterdir():
        if entry.is_file() and not entry.is_symlink() and entry.suffix in (".lwi", ".ffindex"):
            try:
                entries.append((entry.stat().st_mtime_ns, entry))
            except OSError:
                continue
    entries.sort(reverse=True)
    for _, entry in entries[max_entries:]:
        if entry != keep:
            entry.unlink(missing_ok=True)
