"""البرنامج الأسبوعي: المحاضرات الثابتة، تغييرات يوم محدد (إلغاء أو نقل)، والتذكير الصباحي."""

from __future__ import annotations

import html
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from aiogram import Bot
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.context import AppContext
from bot.db.models import (
    APPROVED,
    SLOT_CANCELLED,
    VISIBLE_SUBJECT,
    LectureSlot,
    SlotChange,
    Subject,
    TimetableOptIn,
    User,
    UserSubject,
)
from bot.services.exams import now_local, parse_time, subject_lookup
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter
from bot.utils.arabic import normalize, to_ascii_digits
from bot.utils.csvio import read_table

log = logging.getLogger(__name__)

FRIDAY = 4  # datetime.weekday()
MORNING_HOUR, MORNING_MINUTE = 7, 30

# أسماء الأيام كما قد تُكتب في ملف Excel (تُطابق بعد التوحيد)
_DAY_WORDS = {
    0: ("الاثنين", "الإثنين", "اثنين", "monday", "mon"),
    1: ("الثلاثاء", "ثلاثاء", "tuesday", "tue"),
    2: ("الأربعاء", "الاربعاء", "اربعاء", "wednesday", "wed"),
    3: ("الخميس", "خميس", "thursday", "thu"),
    4: ("الجمعة", "جمعة", "friday", "fri"),
    5: ("السبت", "سبت", "saturday", "sat"),
    6: ("الأحد", "الاحد", "احد", "sunday", "sun"),
}
DAY_LOOKUP = {normalize(w).lower(): d for d, words in _DAY_WORDS.items() for w in words}
# ترتيب الأسبوع الدراسي يبدأ بالسبت
WEEK_ORDER = (5, 6, 0, 1, 2, 3, 4)


def day_name(weekday: int) -> str:
    return texts.WEEKDAY_NAMES[texts.WEEKDAY_BY_INDEX[weekday]]


def parse_day(text: str) -> int | None:
    return DAY_LOOKUP.get(normalize(text.strip()).lower())


def hhmm(text: str) -> str | None:
    t = parse_time(text)
    return f"{t[0]:02d}:{t[1]:02d}" if t else None


# ---------- رفع البرنامج ----------


@dataclass
class SlotParse:
    rows: list[LectureSlot] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def parse_timetable_csv(session: AsyncSession, data: bytes) -> SlotParse:
    """الأعمدة: رمز المادة (أو اسمها)، اليوم، من، إلى، القاعة، النوع، الفئة، المحاضر."""
    result = SlotParse()
    table = read_table(data)
    if not table:
        result.errors.append("الملف فارغ.")
        return result
    lookup = await subject_lookup(session)
    for line_no, row in enumerate(table, start=1):
        row = row + [""] * (8 - len(row))
        key, day_text, start_text, end_text, room, kind, section, lecturer = (c.strip() for c in row[:8])
        weekday, start = parse_day(day_text), hhmm(start_text)
        if weekday is None or start is None:
            if line_no == 1:
                continue  # سطر العناوين
            result.errors.append(f"سطر {line_no}: يوم أو ساعة غير صالحة «{day_text} {start_text}»")
            continue
        end = hhmm(end_text) if end_text else ""
        if end is None:
            result.errors.append(f"سطر {line_no}: ساعة النهاية غير صالحة «{end_text}»")
            continue
        subject_id = lookup.get(key.upper()) or lookup.get(normalize(key))
        if subject_id is None:
            result.errors.append(f"سطر {line_no}: مادة غير معروفة «{key[:30]}»")
            continue
        result.rows.append(LectureSlot(
            subject_id=subject_id, weekday=weekday, start=start, end=end or "",
            room=room[:64], kind=kind[:16], section=section[:32], lecturer=lecturer[:128],
        ))
    return result


async def replace_slots(session: AsyncSession, rows: list[LectureSlot]) -> tuple[int, int]:
    """يستبدل برنامج المواد الموجودة في الملف فقط، ويترك باقي المواد كما هي. يعيد (مواد، محاضرات)."""
    subject_ids = {r.subject_id for r in rows}
    if subject_ids:
        await session.execute(delete(LectureSlot).where(LectureSlot.subject_id.in_(subject_ids)))
    session.add_all(rows)
    await session.commit()
    return len(subject_ids), len(rows)


async def clear_all(session: AsyncSession) -> None:
    await session.execute(delete(LectureSlot))
    await session.commit()


# ---------- العرض ----------


async def has_slots(session: AsyncSession, subject_id: int) -> bool:
    return await session.scalar(select(LectureSlot.id).where(LectureSlot.subject_id == subject_id).limit(1)) is not None


async def slots_for(session: AsyncSession, subject_ids: set[int]) -> list[tuple[LectureSlot, Subject]]:
    if not subject_ids:
        return []
    rows = await session.execute(
        select(LectureSlot, Subject)
        .join(Subject, Subject.id == LectureSlot.subject_id)
        .where(LectureSlot.subject_id.in_(subject_ids), VISIBLE_SUBJECT)
        .order_by(LectureSlot.weekday, LectureSlot.start)
    )
    return [(slot, subj) for slot, subj in rows.all()]


async def changes_on(session: AsyncSession, slot_ids: list[int], day: date) -> dict[int, SlotChange]:
    if not slot_ids:
        return {}
    rows = await session.scalars(
        select(SlotChange).where(SlotChange.slot_id.in_(slot_ids), SlotChange.on_date == day)
    )
    return {c.slot_id: c for c in rows.all()}


def slot_line(slot: LectureSlot, subject: Subject, change: SlotChange | None = None) -> str:
    time = slot.start + (f"–{slot.end}" if slot.end else "")
    extra = " • ".join(x for x in (slot.kind, slot.section) if x)
    line = f"🕘 {time} • <b>{html.escape(subject.title)}</b>" + (f" ({html.escape(extra)})" if extra else "")
    details = []
    if slot.room:
        details.append(f"📍 {html.escape(slot.room)}")
    if slot.lecturer:
        details.append(f"👨‍🏫 {html.escape(slot.lecturer)}")
    if details:
        line += "\n    " + " • ".join(details)
    if change is not None:
        if change.status == SLOT_CANCELLED:
            line = f"<s>{line}</s>\n    ⛔ <b>ملغاة اليوم</b>"
        else:
            moved = []
            if change.new_start:
                moved.append(f"الساعة {change.new_start}")
            if change.new_room:
                moved.append(f"قاعة {html.escape(change.new_room)}" if not change.new_room.startswith("قاعة")
                             else html.escape(change.new_room))
            line += f"\n    🔁 <b>نُقلت إلى {' • '.join(moved)}</b>"
        if change.note:
            line += f"\n    📝 {html.escape(change.note)}"
    return line


async def day_text(session: AsyncSession, subject_ids: set[int], day: date, title: str) -> str:
    items = [(sl, sb) for sl, sb in await slots_for(session, subject_ids) if sl.weekday == day.weekday()]
    if not items:
        return f"{title}\n\n🎉 لا محاضرات."
    changes = await changes_on(session, [sl.id for sl, _ in items], day)
    body = "\n\n".join(slot_line(sl, sb, changes.get(sl.id)) for sl, sb in items)
    return f"{title}\n\n{body}"


async def week_text(session: AsyncSession, subject_ids: set[int], today: date) -> str:
    items = await slots_for(session, subject_ids)
    if not items:
        return "🗓 <b>برنامج الأسبوع</b>\n\n📭 لم يُرفع برنامج لموادك بعد."
    by_day: dict[int, list] = defaultdict(list)
    for sl, sb in items:
        by_day[sl.weekday].append((sl, sb))
    # تغييرات هذا الأسبوع (من اليوم حتى 6 أيام قادمة)
    days_ahead = {(today + timedelta(days=i)).weekday(): today + timedelta(days=i) for i in range(7)}
    parts = ["🗓 <b>برنامج الأسبوع</b>"]
    for wd in WEEK_ORDER:
        if wd not in by_day:
            continue
        on = days_ahead[wd]
        changes = await changes_on(session, [sl.id for sl, _ in by_day[wd]], on)
        lines = "\n".join(slot_line(sl, sb, changes.get(sl.id)) for sl, sb in by_day[wd])
        parts.append(f"<b>{day_name(wd)}</b> {on:%d/%m}\n{lines}")
    return "\n\n".join(parts)


# ---------- تغييرات الدكتور ----------


def next_occurrences(slots: list[LectureSlot], now: datetime, count: int = 6) -> list[tuple[LectureSlot, date]]:
    """أقرب مواعيد قادمة لمحاضرات مادة (لم تبدأ بعد اليوم)."""
    out: list[tuple[datetime, LectureSlot, date]] = []
    for week in range(3):
        for slot in slots:
            day = now.date() + timedelta(days=(slot.weekday - now.weekday()) % 7 + 7 * week)
            h, m = (int(x) for x in slot.start.split(":"))
            starts = datetime(day.year, day.month, day.day, h, m)
            if starts > now:
                out.append((starts, slot, day))
    out.sort(key=lambda x: x[0])
    return [(slot, day) for _, slot, day in out[:count]]


def parse_move(text: str) -> tuple[str, str] | None:
    """«12:00 قاعة 4» أو «قاعة 4» أو «12:00». يعيد (ساعة جديدة، قاعة جديدة)."""
    words = to_ascii_digits(" ".join(text.split())).split(" ")
    if not words or not words[0]:
        return None
    start = hhmm(words[0]) if ":" in words[0] or words[0].isdigit() else None
    room = " ".join(words[1:] if start else words).strip()[:64]
    if not start and not room:
        return None
    return start or "", room


async def set_change(
    session: AsyncSession, slot_id: int, day: date, status: str, by: int,
    *, new_start: str = "", new_room: str = "", note: str = "",
) -> SlotChange:
    change = await session.get(SlotChange, (slot_id, day))
    if change is None:
        change = SlotChange(slot_id=slot_id, on_date=day)
        session.add(change)
    change.status, change.created_by = status, by
    change.new_start, change.new_room, change.note = new_start, new_room[:64], note[:300]
    await session.commit()
    return change


def change_announcement(slot: LectureSlot, subject: Subject, day: date, change: SlotChange) -> str:
    when = f"{day_name(day.weekday())} {day:%d/%m} • {slot.start}"
    if change.status == SLOT_CANCELLED:
        body = f"⛔ أُلغيت محاضرة {when}"
    else:
        parts = []
        if change.new_start:
            parts.append(f"الساعة {change.new_start}")
        if change.new_room:
            parts.append(change.new_room)
        body = f"🔁 محاضرة {when} نُقلت إلى: {' • '.join(parts)}"
    if slot.kind or slot.section:
        body += f" ({' • '.join(x for x in (slot.kind, slot.section) if x)})"
    if change.note:
        body += f"\n📝 {change.note}"
    return body


# ---------- التذكير الصباحي ----------


async def _optin_students(s: AsyncSession) -> list[tuple[int, int | None]]:
    rows = await s.execute(
        select(User.tg_id, User.year)
        .join(TimetableOptIn, TimetableOptIn.user_id == User.tg_id)
        .where(User.status == APPROVED)
    )
    return list(rows.all())


async def _subjects_by_user(s: AsyncSession, user_ids: list[int]) -> dict[int, set[int]]:
    mine: dict[int, set[int]] = defaultdict(set)
    if user_ids:
        for uid, sid in (await s.execute(
            select(UserSubject.user_id, UserSubject.subject_id).where(UserSubject.user_id.in_(user_ids))
        )).all():
            mine[uid].add(sid)
    return mine


async def send_morning(bot: Bot, ctx: AppContext) -> int:
    """محاضرات اليوم للمشتركين بالتذكير فقط. لا شيء يوم الجمعة أو لمن ليس عنده محاضرات."""
    now = now_local(ctx)
    today = now.date()
    if today.weekday() == FRIDAY:
        return 0
    async with ctx.session_maker() as s:
        students = await _optin_students(s)
        mine = await _subjects_by_user(s, [uid for uid, _ in students])
        year_cache: dict[int, set[int]] = {}
        messages: list[tuple[int, str]] = []
        for uid, year in students:
            subject_ids = mine.get(uid)
            if not subject_ids and year:
                if year not in year_cache:
                    year_cache[year] = set((await s.scalars(
                        select(Subject.id).where(Subject.year == year, VISIBLE_SUBJECT)
                    )).all())
                subject_ids = year_cache[year]
            items = [x for x in await slots_for(s, subject_ids or set()) if x[0].weekday == today.weekday()]
            if not items:
                continue
            messages.append((uid, await day_text(s, subject_ids, today, "☀️ <b>محاضراتك اليوم</b>")))
    sent = 0
    for uid, text in messages:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text):
            sent += 1
    if messages:
        log.info("morning timetable: %s students", sent)
    return sent


async def toggle_optin(session: AsyncSession, user_id: int) -> bool:
    row = await session.get(TimetableOptIn, user_id)
    if row:
        await session.delete(row)
        await session.commit()
        return False
    session.add(TimetableOptIn(user_id=user_id))
    await session.commit()
    return True

