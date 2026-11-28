"""Finding and loading the VapourSynth plugins FrameForge needs.

pip installs L-SMASH-Works, VIVTC and SubText as wheels that VapourSynth autoloads. FFMS2 has no
wheel, so it comes from a plugin folder: --plugin-dir, FRAMEFORGE_PLUGIN_DIR (os.pathsep separated),
or the portable bundle's `plugins` folder.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys

import vapoursynth as vs

from frameforge._core import vs_core
from frameforge.errors import FrameForgeError

PLUGIN_DIR_ENV = "FRAMEFORGE_PLUGIN_DIR"
ROOT_ENV = "FRAMEFORGE_ROOT"
_LIBRARY_SUFFIXES = {".dll", ".so", ".dylib"}

KNOWN: dict[str, str] = {
    "lsmas": "L-SMASH-Works (lsmash indexer)",
    "ffms2": "FFMS2 (ffms2 indexer)",
    "vivtc": "VIVTC (IVTC of telecined sources)",
    "sub": "SubText (titles and frame info)",
}


@dataclass(frozen=True, slots=True)
class LoadResult:
    loaded: tuple[Path, ...]
    failed: tuple[tuple[Path, str], ...]


def bundle_root() -> Path | None:
    """The portable bundle's folder: FRAMEFORGE_ROOT, or the parent of `runtime/python.exe`."""
    env = os.environ.get(ROOT_ENV)
    if env:
        return Path(env)
    exe_dir = Path(sys.executable).resolve().parent
    if exe_dir.name.casefold() == "runtime" and (exe_dir.parent / "plugins").is_dir():
        return exe_dir.parent
    return None


def plugin_dirs(extra: tuple[Path, ...] | list[Path] = ()) -> list[Path]:
    dirs = list(extra)
    env = os.environ.get(PLUGIN_DIR_ENV)
    if env:
        dirs.extend(Path(p) for p in env.split(os.pathsep) if p)
    root = bundle_root()
    if root:
        dirs.append(root / "plugins")
    seen: set[Path] = set()
    unique: list[Path] = []
    for d in dirs:
        resolved = d.absolute()
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            unique.append(resolved)
    return unique


def loaded_namespaces() -> set[str]:
    return {p.namespace for p in vs_core().plugins()}


def load_plugins(dirs: list[Path]) -> LoadResult:
    """Load every plugin library in `dirs` whose namespace isn't loaded yet.

    A folder may also hold libraries that aren't plugins (a plugin's own dependencies); those
    fail to load and are reported in `failed`, which callers show only in diagnostics.
    """
    loaded: list[Path] = []
    failed: list[tuple[Path, str]] = []
    for folder in dirs:
        for lib in sorted(folder.rglob("*")):
            if lib.suffix.casefold() not in _LIBRARY_SUFFIXES or not lib.is_file():
                continue
            try:
                vs_core().std.LoadPlugin(str(lib))
                loaded.append(lib)
            except vs.Error as error:
                message = str(error)
                if "already loaded" in message:
                    continue
                failed.append((lib, message))
    return LoadResult(tuple(loaded), tuple(failed))


def has(namespace: str) -> bool:
    return namespace in loaded_namespaces()


def require(namespace: str, purpose: str) -> None:
    if not has(namespace):
        name = KNOWN.get(namespace, namespace)
        raise FrameForgeError(
            f"The VapourSynth plugin '{namespace}' [{name}] is needed for {purpose} but isn't "
            f"loaded. Install it, or point --plugin-dir / {PLUGIN_DIR_ENV} at a folder holding it "
            "(run `frameforge doctor` to see what is found)."
        )
