"""Which font file a rendered image is drawn with.

Two things in this project rasterize text: `tools/shot.py` (terminal
screenshots, which additionally need every glyph to sit inside a fixed
column — it keeps that probing to itself) and
`dbox/lark/cardshot.py` (`dbox lark preview --png`, proportional text). What
they share is *where the font comes from*: the `DBOX_SHOT_FONT` environment
variable or config `shot.font` first — one pinned face for both, so a card
illustration and a TUI screenshot in the same README can't end up in
different typefaces — and otherwise the same candidate lists *and the same
face lookup inside a collection* (`scan_faces()`), which is why both live
here rather than in either renderer.

Nothing here imports Pillow at module level: Pillow is an optional (dev)
dependency, so `dbox lark preview --png` has to be able to fail with a
sentence about installing it rather than at import time.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

SPEC_ENV = "DBOX_SHOT_FONT"

# Single files that carry CJK, box drawing and the symbol glyphs at terminal
# cell widths. Sarasa *Term* (not *Mono*) is what we want: the Mono cut renders
# ● ★ ✗ ↩ ▰ ▱ full-width, which a terminal counts as one column.
MONO_CJK_CANDIDATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("~/Library/Fonts/Sarasa-SuperTTC.ttc", ("Sarasa Term SC", "Sarasa Term J", "Sarasa Term TC")),
    ("/Library/Fonts/Sarasa-SuperTTC.ttc", ("Sarasa Term SC", "Sarasa Term J", "Sarasa Term TC")),
    ("~/Library/Fonts/SarasaTermSC-Regular.ttf", ()),
    ("/Library/Fonts/SarasaTermSC-Regular.ttf", ()),
    ("/usr/share/fonts/truetype/sarasa-gothic/Sarasa-Term-SC-Regular.ttf", ()),
    ("/usr/share/fonts/opentype/noto/NotoSansMonoCJKsc-Regular.otf", ()),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", ("Noto Sans Mono CJK SC",)),
)

# A latin/box-drawing monospace for narrow columns, and a CJK face behind it.
COMBO_LATIN: tuple[str, ...] = (
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    "~/Library/Fonts/CommitMono-400-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
)
COMBO_CJK: tuple[str, ...] = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
)


def expand(path: str) -> Path:
    return Path(path).expanduser()


def parse_spec(spec: str) -> tuple[Path, int]:
    """`"/path/to/font.ttc#217"` -> `(Path(...), 217)`; no `#` means index 0."""
    raw, _, index = spec.partition("#")
    try:
        return expand(raw.strip()), int(index) if index.strip() else 0
    except ValueError:
        return expand(raw.strip()), 0


def configured_spec(cfg: dict[str, Any] | None = None) -> str:
    """The pinned font spec: `DBOX_SHOT_FONT`, else config `shot.font`, else
    `""` (meaning "go find one")."""
    return str(os.environ.get(SPEC_ENV) or ((cfg or {}).get("shot") or {}).get("font") or "")


def load_face(path: Path, index: int, size: int):
    """A Pillow font, or `None` when the file can't be read as one. Raises
    `ImportError` only if Pillow itself is missing."""
    from PIL import ImageFont

    try:
        return ImageFont.truetype(str(path), size, index=index)
    except (OSError, ValueError):
        return None


def scan_faces(path: Path, families: tuple[str, ...], limit: int = 400) -> list[tuple[int, int | None]]:
    """`(regular_index, bold_index)` for each requested family present in a
    TTC, in the order `families` lists them. One pass over the collection
    picks up both styles, so a 300-face file is only walked once.
    `[(0, None)]` when no family filter is given (a plain single-face file).

    Both renderers go through this rather than reading index 0: in
    `Sarasa-SuperTTC.ttc` index 0 is *Sarasa Gothic CL ExtraLight*, a
    proportional light face, while the entry asks for `Sarasa Term SC`. Taking
    index 0 is how `dbox lark preview --png` ended up in a different typeface
    (and weight) from the screenshots next to it in the README.
    """
    if not families:
        return [(0, None)]
    found: dict[str, dict[str, int]] = {}
    for index in range(limit):
        face = load_face(path, index, 16)
        if face is None:
            break
        family, style = face.getname()
        if family in families and style in ("Regular", "Bold"):
            found.setdefault(family, {}).setdefault(style, index)
            if len(found) == len(families) and all(len(s) == 2 for s in found.values()):
                break
    return [(found[name]["Regular"], found[name].get("Bold"))
            for name in families if name in found and "Regular" in found[name]]
