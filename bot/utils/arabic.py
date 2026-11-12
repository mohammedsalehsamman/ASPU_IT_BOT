"""أدوات توحيد النص العربي للبحث والمقارنة."""

from __future__ import annotations

import re

_TASHKEEL = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_SPACES = re.compile(r"\s+")
_TRANSLATE = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ة": "ه",
        "ى": "ي",
        "ؤ": "و",
        "ئ": "ي",
        # أرقام هندية → عربية (لاتينية)
        "٠": "0",
        "١": "1",
        "٢": "2",
        "٣": "3",
        "٤": "4",
        "٥": "5",
        "٦": "6",
        "٧": "7",
        "٨": "8",
        "٩": "9",
        "۰": "0",
        "۱": "1",
        "۲": "2",
        "۳": "3",
        "۴": "4",
        "۵": "5",
        "۶": "6",
        "۷": "7",
        "۸": "8",
        "۹": "9",
        "_": " ",
        "-": " ",
    }
)


def normalize(text: str | None) -> str:
    """يحوّل النص إلى صيغة موحدة: بدون تشكيل، همزات موحدة، أحرف صغيرة."""
    if not text:
        return ""
    text = _TASHKEEL.sub("", text)
    text = text.translate(_TRANSLATE).lower()
    return _SPACES.sub(" ", text).strip()


def to_ascii_digits(text: str) -> str:
    """يحوّل الأرقام الهندية (١٢٣) إلى أرقام لاتينية (123) فقط."""
    return "".join(
        ch.translate(_TRANSLATE) if ch.isdigit() else ch for ch in text
    )


_ARABIC_NAME = re.compile(r"^[ء-ي٠-٩\s]+$")


def is_arabic_name(text: str, min_words: int = 3) -> bool:
    text = _TASHKEEL.sub("", text.strip())
    if not _ARABIC_NAME.match(text):
        return False
    return len(text.split()) >= min_words
