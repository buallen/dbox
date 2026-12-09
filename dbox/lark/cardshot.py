"""Rasterizes a card dict (`dbox/engine/larkd.py:decision_card`) into a PNG illustration —
what `dbox lark preview <id> --png` writes, and what the README shows for
"the Lark version" without anyone having to screenshot their own chat.

This is deliberately *not* a pixel-faithful Lark client mock: it draws the
card's own structure (coloured header band, one-sentence description, the
grey supporting line, source links, option buttons) at readable sizes, so a
reader sees what dbox sends and nothing is claimed about Lark's styling.

The font comes from `dbox/fontset.py`, the same `DBOX_SHOT_FONT` /
`shot.font` setting `tools/shot.py` uses for terminal screenshots, so a
README's card illustration and its TUI shots are one typeface. Pillow is an
optional dependency: `render()` raises `RuntimeError` with an install hint
rather than failing at import time.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import fontset as fontset_mod
from ..i18n import tr

PILLOW_HINT = tr("渲染 PNG 需要 Pillow（pip install Pillow 或 pipx inject dbox Pillow）", "rendering a PNG needs Pillow (pip install Pillow, or pipx inject dbox Pillow)")

# A Lark header `template` name -> the band colour drawn for it. Lark's own
# palette isn't published as hex values; these are readable stand-ins for the
# templates the engine's cards use (priority colours, done, confirm).
TEMPLATE_RGB: dict[str, tuple[int, int, int]] = {
    "blue": (54, 110, 202), "orange": (214, 122, 36), "turquoise": (28, 150, 152),
    "purple": (124, 86, 190), "indigo": (77, 92, 182), "grey": (104, 110, 122),
    "red": (200, 64, 56), "green": (46, 148, 84),
}
BG = (255, 255, 255)
PAGE = (240, 241, 244)
TEXT = (28, 31, 38)
DIM = (124, 130, 140)
LINK = (42, 110, 200)
PRIMARY = (54, 110, 202)
BORDER = (214, 217, 224)

# Styles a run of card text can carry. `strong` is the description line,
# `dim` the `<font color='grey'>` detail, `link` a markdown link's label.
STYLE_COLOR: dict[str, tuple[int, int, int]] = {
    "body": TEXT, "strong": TEXT, "dim": DIM, "link": LINK,
}

_TOKEN = re.compile(
    r"\[(?P<link>[^\]]+)\]\((?P<url>[^)]*)\)"
    r"|<font color='(?P<color>[a-z]+)'>(?P<fonted>.*?)</font>"
    r"|\*\*(?P<bold>.+?)\*\*",
    re.S,
)


def runs(content: str) -> list[tuple[str, str]]:
    """One markdown line -> `[(text, style)]`. Lark markdown is only used here
    for bold, `<font color='grey'>` and links, so those three are exactly what
    gets decoded; anything else passes through as body text."""
    out: list[tuple[str, str]] = []
    cursor = 0
    for match in _TOKEN.finditer(content):
        if match.start() > cursor:
            out.append((content[cursor:match.start()], "body"))
        if match.group("link") is not None:
            out.append((match.group("link"), "link"))
        elif match.group("fonted") is not None:
            # the colour wins over bold inside it: `<font color='grey'>**x**</font>` is grey text
            out.append((match.group("fonted").replace("**", ""), "dim" if match.group("color") == "grey" else "body"))
        else:
            out.append((match.group("bold"), "strong"))
        cursor = match.end()
    if cursor < len(content):
        out.append((content[cursor:], "body"))
    return [(text, style) for text, style in out if text]


def flatten(card: dict[str, Any]) -> dict[str, Any]:
    """The engine's cards (schema 2.0: `body.elements`, markdown nested in
    column sets) as header + a flat element list; a flat card passes through."""
    elements: list[dict[str, Any]] = []

    def walk(els: Any) -> None:
        for el in els or []:
            if el.get("tag") == "column_set":
                for col in el.get("columns") or []:
                    walk(col.get("elements"))
            elif el.get("tag") in ("markdown", "action"):
                elements.append(el)

    walk((card.get("body") or {}).get("elements") or card.get("elements"))
    return {"header": card.get("header") or {}, "elements": elements}


def card_blocks(card: dict[str, Any]) -> list[tuple[str, Any]]:
    """The card as drawable blocks, in order: one `("header", title, subtitle,
    template)`, then `("text", runs)` per markdown line and `("buttons",
    [(label, kind)])` per action block."""
    card = flatten(card)
    header = card.get("header") or {}
    blocks: list[tuple[str, Any]] = [(
        "header",
        (str((header.get("title") or {}).get("content") or ""),
         str((header.get("subtitle") or {}).get("content") or ""),
         str(header.get("template") or "grey")),
    )]
    for element in card.get("elements") or []:
        tag = element.get("tag")
        if tag == "markdown":
            for line in str(element.get("content") or "").split("\n"):
                blocks.append(("text", runs(line)))
        elif tag == "action":
            buttons = [(str((b.get("text") or {}).get("content") or ""), str(b.get("type") or "default"))
                       for b in element.get("actions") or []]
            if buttons:
                blocks.append(("buttons", buttons))
    return blocks


def _wrap(items: Iterable[tuple[str, str]], max_w: float, measure: Callable[[str, str], float],
          ) -> list[list[tuple[str, str]]]:
    """Breaks styled runs into lines no wider than `max_w`. Per character, not
    per word: a CJK line has no spaces to break on. An ASCII word is still kept
    whole when the line has a space to fall back to."""
    lines: list[list[tuple[str, str]]] = [[]]
    width = 0.0
    for text, style in items:
        buffer = ""
        for ch in text:
            advance = measure(ch, style)
            if width + advance > max_w and (buffer or lines[-1]):
                head, tail = buffer, ""
                if ch.isascii() and ch.isalnum() and " " in buffer.rstrip():
                    cut = buffer.rstrip().rfind(" ")
                    head, tail = buffer[:cut], buffer[cut + 1:]
                if head:
                    lines[-1].append((head, style))
                lines.append([])
                buffer = tail
                width = measure(tail, style)
            buffer += ch
            width += advance
        if buffer:
            lines[-1].append((buffer, style))
    return [line for line in lines if line]


def _pil_modules():
    from PIL import Image, ImageDraw

    return Image, ImageDraw


def _has_ink(face, ch: str) -> bool:
    """True when `face` actually draws something for `ch` — enough to reject a
    latin-only face before it renders every CJK character as a blank."""
    try:
        return face.getmask(ch).getbbox() is not None
    except Exception:  # noqa: BLE001 - a face that can't mask is a face we skip
        return False


def resolve_face(cfg: dict[str, Any] | None, size: int) -> tuple[Any, str]:
    """`(face, label)`: the pinned `DBOX_SHOT_FONT`/`shot.font` face, else the
    first candidate that can draw CJK, else Pillow's built-in (which can't —
    hence the label, which callers print so a tofu'd image is explainable).

    A candidate that names families resolves them through
    `fontset.scan_faces()`, the same lookup `tools/shot.py` uses — index 0 of
    `Sarasa-SuperTTC.ttc` is a proportional ExtraLight face, so reading it
    directly put card illustrations in a different typeface from the
    screenshots beside them.
    """
    from PIL import ImageFont

    spec = fontset_mod.configured_spec(cfg)
    if spec:
        path, index = fontset_mod.parse_spec(spec)
        face = fontset_mod.load_face(path, index, size) if path.exists() else None
        if face is not None:
            return face, f"{path.name}#{index}"
    for raw, families in fontset_mod.MONO_CJK_CANDIDATES:
        path = fontset_mod.expand(raw)
        if not path.exists():
            continue
        for index, _bold in fontset_mod.scan_faces(path, families):
            face = fontset_mod.load_face(path, index, size)
            if face is not None and _has_ink(face, "决"):
                return face, f"{path.name}#{index}"
    for raw in fontset_mod.COMBO_CJK:
        path = fontset_mod.expand(raw)
        face = fontset_mod.load_face(path, 0, size) if path.exists() else None
        if face is not None and _has_ink(face, "决"):
            return face, f"{path.name}#0"
    return ImageFont.load_default(size=size), "pillow-default"


def render(
    card: dict[str, Any], out_path: str | Path, *, cfg: dict[str, Any] | None = None,
    width: int = 720, size: int = 17,
) -> dict[str, Any]:
    """Writes `card` to `out_path` as a PNG; returns `{"path", "font", "size"}`.

    Raises `RuntimeError` when Pillow isn't installed — this is a docs/preview
    convenience, so it must not turn `dbox lark preview` into a command that
    only works with the dev extras.
    """
    try:
        Image, ImageDraw = _pil_modules()
    except ImportError as exc:  # pragma: no cover - exercised with a stubbed import
        raise RuntimeError(PILLOW_HINT) from exc

    face, font_label = resolve_face(cfg, size)
    small, _ = resolve_face(cfg, size - 3)
    pad, line_h, margin = 20, size + 9, 18
    content_w = width - 2 * (pad + margin)

    scratch = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    def measure(text: str, style: str = "body") -> float:
        return scratch.textlength(text, font=face) if text else 0.0

    # Lay the whole card out first: the image's height is whatever the wrapped
    # text and the button rows add up to, so nothing is ever cut off.
    plan: list[tuple[str, Any]] = []
    height = margin
    for kind, payload in card_blocks(card):
        if kind == "header":
            plan.append(("header", payload))
            height += 2 * line_h + pad // 2
        elif kind == "text":
            lines = _wrap(payload, content_w, measure)
            plan.append(("text", lines))
            height += line_h * max(1, len(lines)) + 4
        else:
            rows: list[list[tuple[str, str]]] = [[]]
            row_w = 0.0
            for label, btn_kind in payload:
                pill = measure(label) + 26
                if row_w + pill > content_w and rows[-1]:
                    rows.append([])
                    row_w = 0.0
                rows[-1].append((label, btn_kind))
                row_w += pill + 8
            plan.append(("buttons", rows))
            height += (line_h + 14) * len(rows)
    height += margin

    img = Image.new("RGB", (width, int(height)), PAGE)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([margin, margin, width - margin, height - margin], radius=10,
                           fill=BG, outline=BORDER)

    y = margin
    for kind, payload in plan:
        if kind == "header":
            title, subtitle, template = payload
            band = 2 * line_h + pad // 2
            draw.rounded_rectangle([margin, y, width - margin, y + band], radius=10,
                                   fill=TEMPLATE_RGB.get(template, TEMPLATE_RGB["grey"]))
            draw.rectangle([margin, y + band - 10, width - margin, y + band],
                           fill=TEMPLATE_RGB.get(template, TEMPLATE_RGB["grey"]))
            draw.text((margin + pad, y + 8), title, font=face, fill=BG)
            if subtitle:
                draw.text((margin + pad, y + 8 + line_h), subtitle, font=small, fill=(232, 236, 244))
            y += band + pad // 2
        elif kind == "text":
            for line in payload:
                x = margin + pad
                for text, style in line:
                    draw.text((x, y), text, font=face, fill=STYLE_COLOR.get(style, TEXT))
                    advance = measure(text)
                    if style == "link":
                        draw.line([x, y + line_h - 5, x + advance, y + line_h - 5], fill=LINK)
                    x += advance
                y += line_h
            y += 4
        else:
            for row in payload:
                x = margin + pad
                for label, btn_kind in row:
                    pill = measure(label) + 26
                    primary = btn_kind == "primary"
                    draw.rounded_rectangle([x, y, x + pill, y + line_h + 4], radius=6,
                                           fill=PRIMARY if primary else BG, outline=PRIMARY if primary else BORDER)
                    draw.text((x + 13, y + 3), label, font=face, fill=BG if primary else TEXT)
                    x += pill + 8
                y += line_h + 14

    out = Path(out_path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return {"path": out, "font": font_label, "size": (img.width, img.height)}
