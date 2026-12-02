"""Minimal JSON-catalog i18n: zh default, en via DBOX_LANG=en."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

_LOCALE_DIR = Path(__file__).parent / "locale"
DEFAULT_LANG = "zh"
SUPPORTED_LANGS = ("zh", "en")


def current_lang() -> str:
    lang = os.environ.get("DBOX_LANG", DEFAULT_LANG).strip().lower()
    return lang if lang in SUPPORTED_LANGS else DEFAULT_LANG


@lru_cache(maxsize=None)
def _catalog(lang: str) -> dict:
    path = _LOCALE_DIR / f"{lang}.json"
    if not path.exists():
        path = _LOCALE_DIR / f"{DEFAULT_LANG}.json"
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def t(key: str, lang: str | None = None, **kwargs) -> str:
    lang = lang or current_lang()
    text = _catalog(lang).get(key)
    if text is None:
        text = _catalog(DEFAULT_LANG).get(key, key)
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError):
            pass
    return text


def tr(zh: str, en: str) -> str:
    """Inline bilingual text for the TUI: the Chinese and English versions sit
    side by side at the call site, so a wording change can't update one
    language and forget the other. Language follows `DBOX_LANG` like `t()`."""
    return en if current_lang() == "en" else zh
