"""قائمة الطلاب الرسمية: قراءة ملف CSV ومطابقة الطالب عند التسجيل."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import RosterStudent
from bot.utils.arabic import normalize, to_ascii_digits

MAX_ROWS = 50_000


@dataclass
class RosterParse:
    rows: dict[str, str] = field(default_factory=dict)  # الرقم الجامعي → الاسم
    errors: list[str] = field(default_factory=list)
    duplicates: int = 0


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_id(value: str) -> str:
    return to_ascii_digits(value.strip()).replace(" ", "")


def _valid_id(value: str) -> bool:
    return value.isdigit() and 3 <= len(value) <= 15


def _detect_dialect(text: str) -> type[csv.Dialect] | csv.Dialect:
    try:
        return csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        return csv.excel


def parse_roster(data: bytes) -> RosterParse:
    """يقرأ CSV فيه عمود للرقم الجامعي وعمود للاسم (بأي ترتيب، مع أو بدون سطر عناوين)."""
    result = RosterParse()
    text = _decode(data)
    table = [row for row in csv.reader(io.StringIO(text), _detect_dialect(text))]
    table = [[cell.strip() for cell in row] for row in table if any(cell.strip() for cell in row)]
    if not table:
        result.errors.append("الملف فارغ.")
        return result

    # عمود الرقم = العمود الذي أغلب قيمه أرقام صالحة
    width = max(len(row) for row in table)
    scores = [sum(1 for row in table if i < len(row) and _valid_id(_clean_id(row[i]))) for i in range(width)]
    id_col = max(range(width), key=lambda i: scores[i])
    if scores[id_col] == 0:
        result.errors.append("لم أجد عموداً للرقم الجامعي (أرقام فقط).")
        return result
    # عمود الاسم = أول عمود آخر فيه نص غير رقمي
    name_col = next(
        (
            i
            for i in range(width)
            if i != id_col and any(i < len(row) and row[i] and not row[i].isdigit() for row in table)
        ),
        None,
    )
    if name_col is None:
        result.errors.append("لم أجد عموداً للاسم.")
        return result

    for line_no, row in enumerate(table, start=1):
        raw_id = row[id_col] if id_col < len(row) else ""
        name = " ".join((row[name_col] if name_col < len(row) else "").split())
        uni_id = _clean_id(raw_id)
        if not _valid_id(uni_id):
            if line_no == 1:
                continue  # سطر العناوين
            result.errors.append(f"سطر {line_no}: رقم جامعي غير صالح «{raw_id[:20]}»")
            continue
        if not name:
            result.errors.append(f"سطر {line_no}: الاسم فارغ")
            continue
        if uni_id in result.rows:
            result.duplicates += 1
        result.rows[uni_id] = name[:128]
        if len(result.rows) > MAX_ROWS:
            result.errors.append(f"تجاوز الحد الأقصى ({MAX_ROWS} طالب).")
            break
    return result


async def replace_roster(session: AsyncSession, rows: dict[str, str]) -> None:
    await session.execute(delete(RosterStudent))
    session.add_all(RosterStudent(university_id=k, full_name=v) for k, v in rows.items())
    await session.commit()


async def clear_roster(session: AsyncSession) -> None:
    await session.execute(delete(RosterStudent))
    await session.commit()


async def roster_count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(RosterStudent)) or 0


def names_match(listed: str, entered: str) -> bool:
    """الاسم الأول واسم العائلة متطابقان بعد توحيد الهمزات والتاء المربوطة."""
    a, b = normalize(listed).split(), normalize(entered).split()
    if len(a) < 2 or len(b) < 2:
        return False
    return a[0] == b[0] and a[-1] == b[-1]


async def matches(session: AsyncSession, uni_id: str, full_name: str) -> bool:
    row = await session.get(RosterStudent, uni_id)
    return row is not None and names_match(row.full_name, full_name)
