"""مواعيد الامتحانات: قراءة الجدول، عرضه للطالب، والتذكير مساء اليوم السابق."""

from __future__ import annotations

import html
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.context import AppContext
from bot.db.models import APPROVED, Exam, Subject, User, UserSubject
from bot.services import feed
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter
from bot.utils.arabic import normalize, to_ascii_digits
from bot.utils.csvio import read_table

log = logging.getLogger(__name__)

_DATE_ISO = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_DATE_DMY = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$")
_TIME = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?$")


def now_local(ctx: AppContext) -> datetime:
    return datetime.now(ZoneInfo(ctx.config.timezone)).replace(tzinfo=None)


# ---------- قراءة التاريخ والساعة ----------


def parse_date(text: str) -> date | None:
    text = to_ascii_digits(text.strip())
    if m := _DATE_ISO.match(text):
        y, mo, d = (int(x) for x in m.groups())
    elif m := _DATE_DMY.match(text):
        d, mo, y = (int(x) for x in m.groups())
        if y < 100:
            y += 2000
    else:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_time(text: str) -> tuple[int, int] | None:
    text = to_ascii_digits(text.strip())
    m = _TIME.match(text)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def parse_when(date_text: str, time_text: str) -> datetime | None:
    day, hm = parse_date(date_text), parse_time(time_text)
    if day is None or hm is None:
        return None
    return datetime(day.year, day.month, day.day, *hm)


def parse_when_text(text: str) -> datetime | None:
    """«20/12/2026 10:00» أو «2026-12-20 10» في سطر واحد."""
    parts = to_ascii_digits(text).split()
    if len(parts) != 2:
        return None
    return parse_when(parts[0], parts[1])


# ---------- جدول CSV ----------


@dataclass
class ExamRow:
    subject_id: int
    starts_at: datetime
    place: str = ""
    note: str = ""


@dataclass
class ExamParse:
    rows: list[ExamRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def subject_lookup(s: AsyncSession) -> dict[str, int]:
    """مفاتيح البحث عن مادة: الرمز (بأحرف كبيرة) والاسم الموحّد."""
    lookup: dict[str, int] = {}
    for subj in (await s.scalars(select(Subject).where(Subject.removed.is_(False)))).all():
        for name in (subj.name, subj.display_name):
            if name:
                lookup.setdefault(normalize(name), subj.id)
        if subj.code:
            lookup[subj.code.upper()] = subj.id
    return lookup


def _find(lookup: dict[str, int], key: str) -> int | None:
    key = key.strip()
    return lookup.get(key.upper()) or lookup.get(normalize(key))


async def parse_exam_csv(s: AsyncSession, data: bytes) -> ExamParse:
    """الأعمدة: رمز المادة (أو اسمها)، التاريخ، الساعة، القاعة، ملاحظة (اختيارية)."""
    result = ExamParse()
    table = read_table(data)
    if not table:
        result.errors.append("الملف فارغ.")
        return result
    lookup = await subject_lookup(s)
    for line_no, row in enumerate(table, start=1):
        row = row + [""] * (5 - len(row))
        key, date_text, time_text, place, note = row[:5]
        when = parse_when(date_text, time_text)
        if when is None:
            if line_no == 1:
                continue  # سطر العناوين
            result.errors.append(f"سطر {line_no}: تاريخ أو ساعة غير صالحة «{date_text} {time_text}»")
            continue
        subject_id = _find(lookup, key)
        if subject_id is None:
            result.errors.append(f"سطر {line_no}: مادة غير معروفة «{key[:30]}»")
            continue
        result.rows.append(ExamRow(subject_id, when, place[:64], note[:200]))
    return result


async def upsert_exams(s: AsyncSession, rows: list[ExamRow], now: datetime) -> tuple[int, int]:
    """امتحان قادم لنفس المادة يُعدَّل بدل تكراره. يعيد (جديد، معدّل)."""
    upcoming = {
        e.subject_id: e
        for e in (await s.scalars(select(Exam).where(Exam.starts_at >= now))).all()
    }
    added = updated = 0
    for row in rows:
        exam = upcoming.get(row.subject_id)
        if exam is None:
            exam = Exam(subject_id=row.subject_id)
            s.add(exam)
            upcoming[row.subject_id] = exam
            added += 1
        else:
            updated += 1
        if exam.starts_at != row.starts_at:
            exam.reminded = False
        exam.starts_at, exam.place, exam.note = row.starts_at, row.place, row.note
    await s.commit()
    return added, updated


async def delete_upcoming(s: AsyncSession, now: datetime) -> None:
    await s.execute(delete(Exam).where(Exam.starts_at >= now))
    await s.commit()


# ---------- العرض ----------


async def upcoming_exams(
    s: AsyncSession, now: datetime, subject_ids: set[int] | None = None
) -> list[tuple[Exam, Subject]]:
    """الامتحانات القادمة (من بداية اليوم)، مع موادها الظاهرة."""
    q = (
        select(Exam, Subject)
        .join(Subject, Subject.id == Exam.subject_id)
        .where(
            Exam.starts_at >= datetime(now.year, now.month, now.day),
            Subject.removed.is_(False),
            Subject.is_visible.is_(True),
        )
        .order_by(Exam.starts_at)
    )
    if subject_ids is not None:
        if not subject_ids:
            return []
        q = q.where(Exam.subject_id.in_(subject_ids))
    return [(e, subj) for e, subj in (await s.execute(q)).all()]


def day_label(when: datetime) -> str:
    weekday = texts.WEEKDAY_NAMES[texts.WEEKDAY_BY_INDEX[when.weekday()]]
    return f"{weekday} {when:%d/%m/%Y}"


def countdown(when: datetime, now: datetime) -> str:
    days = (when.date() - now.date()).days
    if days <= 0:
        return "اليوم"
    if days == 1:
        return "غداً"
    return f"بعد {days} يوم"


def exam_line(exam: Exam, subject: Subject, now: datetime | None = None) -> str:
    parts = [f"📚 <b>{html.escape(subject.title)}</b>", f"🗓 {day_label(exam.starts_at)} • 🕘 {exam.starts_at:%H:%M}"]
    if exam.place:
        parts[-1] += f" • 📍 {html.escape(exam.place)}"
    if exam.note:
        parts.append(f"📝 {html.escape(exam.note)}")
    if now is not None:
        parts.append(f"⏳ {countdown(exam.starts_at, now)}")
    return "\n".join(parts)


# ---------- الإرسال الجماعي ----------


async def _students_with_subjects(s: AsyncSession) -> list[tuple[int, set[int]]]:
    """لكل طالب مقبول: موادي، وإلا مواد سنته (نفس قاعدة إشعارات الملفات)."""
    users = (await s.execute(select(User.tg_id, User.year).where(User.status == APPROVED))).all()
    mine: dict[int, set[int]] = defaultdict(set)
    for uid, sid in (await s.execute(select(UserSubject.user_id, UserSubject.subject_id))).all():
        mine[uid].add(sid)
    by_year: dict[int, set[int]] = defaultdict(set)
    for sid, year in (await s.execute(select(Subject.id, Subject.year).where(Subject.removed.is_(False)))).all():
        if year:
            by_year[year].add(sid)
    return [(uid, mine.get(uid) or by_year.get(year or 0, set())) for uid, year in users]


async def _send_personal(bot: Bot, ctx: AppContext, exams: list[tuple[Exam, Subject]], header: str) -> int:
    if not exams:
        return 0
    async with ctx.session_maker() as s:
        students = await _students_with_subjects(s)
    now = now_local(ctx)
    sent = 0
    for uid, subject_ids in students:
        mine = [(e, subj) for e, subj in exams if e.subject_id in subject_ids]
        if not mine:
            continue
        body = "\n\n".join(exam_line(e, subj, now) for e, subj in mine)
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, f"{header}\n\n{body}\n\n🍀 بالتوفيق!"):
            sent += 1
    return sent


async def send_exam_reminders(bot: Bot, ctx: AppContext) -> int:
    """تذكير بامتحانات الغد (يُشغَّل يومياً بساعة exam_reminder_hour)."""
    now = now_local(ctx)
    tomorrow = datetime(now.year, now.month, now.day) + timedelta(days=1)
    async with ctx.session_maker() as s:
        rows = (
            await s.execute(
                select(Exam, Subject)
                .join(Subject, Subject.id == Exam.subject_id)
                .where(
                    Exam.starts_at >= tomorrow,
                    Exam.starts_at < tomorrow + timedelta(days=1),
                    Exam.reminded.is_(False),
                    Subject.removed.is_(False),
                    Subject.is_visible.is_(True),
                )
                .order_by(Exam.starts_at)
            )
        ).all()
        exams = [(e, subj) for e, subj in rows]
        for e, _ in exams:
            e.reminded = True
        await s.commit()
    sent = await _send_personal(bot, ctx, exams, "⏰ <b>تذكير: عندك امتحان غداً</b>")
    if exams:
        log.info("exam reminders: %s exams, %s students", len(exams), sent)
    return sent


async def announce_schedule(bot: Bot, ctx: AppContext) -> int:
    """يرسل لكل طالب جدول امتحاناته القادمة."""
    async with ctx.session_maker() as s:
        exams = await upcoming_exams(s, now_local(ctx))
    if exams:
        await feed.post(bot, ctx, full_schedule_text(exams))
    return await _send_personal(bot, ctx, exams, "📅 <b>جدول امتحاناتك</b>")


def full_schedule_text(exams: list[tuple[Exam, Subject]]) -> str:
    """الجدول كاملاً لغروب الإعلانات، مرتباً حسب السنة ثم الموعد."""
    by_year: dict[int | None, list[str]] = {}
    for exam, subject in exams:
        by_year.setdefault(subject.year, []).append(exam_line(exam, subject))
    blocks = [
        f"🎓 <b>{texts.year_label(year)}</b>\n\n" + "\n\n".join(lines)
        for year, lines in sorted(by_year.items(), key=lambda kv: (kv[0] is None, kv[0] or 0))
    ]
    return "📅 <b>جدول الامتحانات</b>\n\n" + "\n\n".join(blocks)
