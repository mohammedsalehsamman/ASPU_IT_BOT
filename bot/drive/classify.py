"""قواعد تصنيف مجلدات Drive: رمز المادة، الفصل، السنة، والقسم (نظري/عملي/دورات...)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from bot.db.models import EXAMS, GENERAL, INFO, PRACTICAL, THEORY
from bot.utils.arabic import normalize

_SUBJECT_RE = re.compile(r"^\s*([A-Za-z]{2,}\d*)\s*-\s*(.+?)\s*$")
_CODE_RE = re.compile(r"^([A-Z]+)(\d{3})$")

# الترتيب مهم: "دورات عملي" تُصنَّف دورات
_SECTION_RULES: list[tuple[str, tuple[str, ...]]] = [
    (INFO, ("توصيف",)),
    (EXAMS, ("دورة", "دورات", "سلم تصحيح", "سلالم", "امتحان", "أسئلة", "نماذج", "exam")),
    (PRACTICAL, ("عملي", "practical")),
    (THEORY, ("نظري", "theory")),
]


def split_subject_name(folder_name: str) -> tuple[str, str]:
    """'RQITC732-قواعد معطيات 2' → ('RQITC732', 'قواعد معطيات 2')."""
    m = _SUBJECT_RE.match(folder_name)
    if not m:
        return "", folder_name.strip()
    return m.group(1).upper(), m.group(2).strip()


def guess_semester(code: str) -> int | None:
    """أول رقم بعد الحروف هو الفصل: RQITC732 → 7، والصفر يعني الفصل العاشر."""
    m = _CODE_RE.match(code.upper())
    if not m:
        return None
    digit = int(m.group(2)[0])
    return 10 if digit == 0 else digit


def year_from_semester(semester: int | None) -> int | None:
    if not semester:
        return None
    return (semester + 1) // 2


def is_elective_code(code: str) -> bool:
    return code.upper().startswith(("RQITE", "RQFE"))


_NORMALIZED_RULES = [(sec, tuple(normalize(k) for k in kws)) for sec, kws in _SECTION_RULES]


def classify_section(folder_name: str) -> str:
    name = normalize(folder_name)
    for section, keywords in _NORMALIZED_RULES:
        if any(k in name for k in keywords):
            return section
    return GENERAL


def natural_key(text: str) -> list[Any]:
    """ترتيب طبيعي: '2_SQL' قبل '10_Joins'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def load_subject_map(path: str) -> dict[str, dict]:
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    result: dict[str, dict] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            result[str(key).strip()] = value
    return result


def classify_subject(code: str, name: str, subject_map: dict[str, dict]) -> dict:
    """يحدد السنة والفصل: ملف الخريطة أولاً، ثم الاستنتاج من الرمز."""
    entry = subject_map.get(code) or subject_map.get(name) or {}
    semester = entry["semester"] if "semester" in entry else guess_semester(code)
    if "year" in entry:
        year = entry["year"]
    else:
        year = year_from_semester(semester)
    return {
        "year": year,
        "semester": semester,
        "is_elective": bool(entry.get("elective", is_elective_code(code))),
        "display_name": entry.get("name"),
    }
