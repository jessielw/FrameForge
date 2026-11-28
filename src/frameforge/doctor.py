"""`frameforge doctor`: what VapourSynth and plugins this FrameForge finds."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from frameforge import __version__


def doctor(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="frameforge doctor", description=__doc__)
    parser.add_argument("--plugin-dir", type=Path, action="append", default=[])
    parser.add_argument("-v", "--verbose", action="store_true", help="also list libraries that failed to load")
    args = parser.parse_args(argv)

    print(f"FrameForge {__version__}")
    print(f"Python     {sys.version.split()[0]} ({sys.executable})")
    try:
        import vapoursynth as vs
    except ImportError as error:
        print(f"VapourSynth: NOT IMPORTABLE ({error})")
        return 1

    from frameforge import indexing, plugins

    print(f"VapourSynth R{vs.core.core_version.release_major} ({Path(vs.__file__).parent})")
    dirs = plugins.plugin_dirs(args.plugin_dir)
    print("Plugin folders:" if dirs else "Plugin folders: none (VapourSynth autoload only)")
    for d in dirs:
        print(f"  {d}")
    result = plugins.load_plugins(dirs)
    if args.verbose:
        for lib, message in result.failed:
            print(f"  not a plugin / failed: {lib.name}: {message}")
    print(f"Index cache: {indexing.default_cache_dir()}")

    have = plugins.loaded_namespaces()
    missing_required = False
    print("Plugins:")
    for namespace, name in plugins.KNOWN.items():
        ok = namespace in have
        note = "" if ok else ("  (optional: only for --indexer ffms2)" if namespace == "ffms2" else "  MISSING")
        missing_required |= not ok and namespace != "ffms2"
        print(f"  [{'x' if ok else ' '}] {namespace:<6} {name}{note}")
    return 1 if missing_required else 0
