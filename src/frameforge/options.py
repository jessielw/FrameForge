"""The settings of one comparison run, independent of how they were given (CLI or Python)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Indexer(StrEnum):
    LSMASH = "lsmash"
    FFMS2 = "ffms2"

    @property
    def suffix(self) -> str:
        return ".lwi" if self is Indexer.LSMASH else ".ffindex"

    @property
    def namespace(self) -> str:
        return "lsmas" if self is Indexer.LSMASH else "ffms2"


class FieldFilter(StrEnum):
    """How the source is brought to the encode's frame rate and frame count."""

    AUTO = "auto"
    NONE = "none"
    IVTC = "ivtc"
    SELECT_EVEN = "select-even"
    ASSUME_FPS = "assume-fps"


class ToneMap(StrEnum):
    """Whether to tone map HDR to SDR before the images are written."""

    AUTO = "auto"
    """On when the source (or encode) is PQ (HDR10 / HDR10+ / Dolby Vision with a PQ base layer)."""
    ON = "on"
    OFF = "off"


class SyncImages(StrEnum):
    """When to write the img_sync images (encode references and nearby source frames)."""

    ALWAYS = "always"
    AUTO = "auto"
    """Only when the automatic sync check is off or inconclusive."""
    NEVER = "never"


@dataclass(frozen=True, slots=True)
class Crop:
    left: int = 0
    right: int = 0
    top: int = 0
    bottom: int = 0

    def __bool__(self) -> bool:
        return any((self.left, self.right, self.top, self.bottom))


@dataclass(frozen=True, slots=True)
class AdvancedResize:
    """Sub-pixel source window (src_left/src_top and the amounts taken off the right/bottom)."""

    left: float = 0.0
    right: float = 0.0
    top: float = 0.0
    bottom: float = 0.0

    def __bool__(self) -> bool:
        return any((self.left, self.right, self.top, self.bottom))


def hex_to_ass(hex_code: str) -> str:
    """`#RRGGBB` -> ASS `&HBBGGRR`."""
    value = hex_code.strip().lstrip("#")
    if len(value) != 6:
        raise ValueError(f"expected a #RRGGBB color, got {hex_code!r}")
    int(value, 16)  # validates
    return f"&H{value[4:6]}{value[2:4]}{value[0:2]}".upper()


@dataclass(frozen=True, slots=True)
class SubtitleStyle:
    """The ASS style of the title/info text burned onto each image."""

    font_name: str = "Segoe UI"
    size: int = 20
    color: str | None = None
    secondary_color: str | None = None
    outline_color: str | None = None
    back_color: str | None = None
    bold: int = 1
    italic: int = 0
    underline: int = 0
    strikeout: int = 0
    scale_x: int = 100
    scale_y: int = 100
    spacing: int = 0
    border_style: int = 0
    outline_width: int = 1
    shadow_depth: int = 0
    alignment: int = 7
    left_margin: int = 10
    right_margin: int = 10
    vertical_margin: int = 10

    def ass(self) -> str:
        """Fields: Font, Size, Primary, Secondary, Outline, Back, Bold, Italic, Underline, StrikeOut,
        ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR,
        MarginV, Encoding."""
        primary = hex_to_ass(self.color) if self.color else "&H14FF39"
        secondary = hex_to_ass(self.secondary_color) if self.secondary_color else "&H00000000"
        outline = hex_to_ass(self.outline_color) if self.outline_color else "&H00000000"
        back = hex_to_ass(self.back_color) if self.back_color else "&H00000000"
        return (
            f"{self.font_name},{self.size},{primary},{secondary},{outline},{back},"
            f"{self.bold},{self.italic},{self.underline},{self.strikeout},"
            f"{self.scale_x},{self.scale_y},{self.spacing},0,{self.border_style},"
            f"{self.outline_width},{self.shadow_depth},{self.alignment},"
            f"{self.left_margin},{self.right_margin},{self.vertical_margin},1"
        )

    def sync_ass(self, alignment: int) -> str:
        """The fixed style of the sync/reference labels (bigger, green, outlined)."""
        return (
            f"Segoe UI,{self.size + 5},&H31FF31&,&H00000000,&H00000000,&H00000000,"
            f"1,0,0,0,100,100,0,0,1,1,0,{alignment},10,10,10,1"
        )


@dataclass(frozen=True, slots=True)
class CompareOptions:
    source: Path
    encode: Path
    image_dir: Path | None = None
    """Output folder; defaults to `<encode folder>/<encode stem>_images`."""

    indexer: Indexer = Indexer.LSMASH
    source_indexer: Indexer | None = None
    """Indexer for the source only; defaults to the encode's VideoForge job's, else `indexer`."""
    source_index: Path | None = None
    encode_index: Path | None = None
    index_dir: Path | None = None
    """Where FrameForge keeps the indexes it builds; defaults to the user cache folder."""

    frames: tuple[int, ...] | None = None
    """Explicit `source:encode` frame pairs, flattened (s1, e1, s2, e2, ...). Disables auto sync."""
    comparison_count: int = 20
    smart_picks: bool = False
    """Move each pick to the sharpest, stillest frame within half a second, judged on the source."""
    start_trim: int = 12
    end_trim: int = 12

    crop: Crop = field(default_factory=Crop)
    advanced_resize: AdvancedResize = field(default_factory=AdvancedResize)
    tone_map: ToneMap = ToneMap.AUTO

    field_filter: FieldFilter = FieldFilter.AUTO
    use_videoforge: bool = True
    verify_sync: bool = True
    sync_images: SyncImages = SyncImages.ALWAYS
    re_sync: int = 0
    """Frames added to every source frame number (negative: the source is earlier)."""

    png_compression: int = 1
    """0 fast, 1 slow (default), 2 uncompressed (the old fpng levels)."""

    source_title: str = "Source"
    encode_title: str = "Encode"
    style: SubtitleStyle = field(default_factory=SubtitleStyle)

    plugin_dirs: tuple[Path, ...] = ()
    seed: int | None = None
    """Seed for the random frame picks (reproducible runs)."""

    @property
    def output_dir(self) -> Path:
        if self.image_dir:
            return self.image_dir
        return self.encode.parent / f"{self.encode.stem}_images"
