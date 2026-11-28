from typing import Any

import vapoursynth as vs


def vs_core() -> Any:
    """`vs.core`, typed as Any: the stubs don't know the plugin namespaces (std, resize, sub, ...)."""
    return vs.core
