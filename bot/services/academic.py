"""التقويم الأكاديمي الرسمي: مواعيد الكلية (تسجيل، امتحانات، عطل، نتائج) مع تذكير قبل أسبوع وقبل يوم."""

from __future__ import annotations

import html
import logging
from datetime import date, timedelta

from aiogram import Bot
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.context import AppContext
from bot.db.models import APPROVED, CalendarEvent, User
from bot.services import feed
from bot.services.exams import now_local, parse_date
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter
from bot.utils.arabic import to_ascii_digits

log = logging.getLogger(__name__)

MAX_TITLE = 200
REMIND_WEEK = 7


# ---------- القراءة ----------


def parse_event(text: str) -> tuple[date, date | None, str] | None:
    """«20/12/2026 بدء التسجيل» أو «20/12/2026-25/12/2026 عطلة» أو «20/12/2026 25/12/2026 عطلة»."""
    parts = to_ascii_digits(" ".join(text.split())).split(" ", 2)
    if not parts or not parts[0]:
        return None
    first = parts[0]
    start = parse_date(first)
    end: date | None = None
    rest = parts[1:]
    if start is None and "-" in first and ("/" in first or "." in first):
        a, _, b = first.partition("-")
        start, end = parse_date(a), parse_date(b)
        if start is None or end is None:
            return None
    elif start is None:
        return None
    elif rest and (second := parse_date(rest[0])) is not None:
        end, rest = second, rest[1:]
    title = " ".join(rest).strip()[:MAX_TITLE]
    if not title:
        return None
    if end is not None and end < start:
        start, end = end, start
    if end == start:
        end = None
    return start, end, title


# ---------- الاستعلامات ----------


def _last_day(e: CalendarEvent) -> date:
    return e.ends_on or e.starts_on


async def upcoming(session: AsyncSession, today: date, year: int | None = None, *, all_years: bool = False):
    """المواعيد التي لم تنتهِ بعد. للطالب: مواعيد الكلية كلها + مواعيد سنته فقط."""
    q = select(CalendarEvent).where(
        or_(CalendarEvent.ends_on >= today, (CalendarEvent.ends_on.is_(None)) & (CalendarEvent.starts_on >= today))
    )
    if not all_years:
        q = q.where(or_(CalendarEvent.year.is_(None), CalendarEvent.year == year))
    return list((await session.scalars(q.order_by(CalendarEvent.starts_on, CalendarEvent.id))).all())


def countdown(e: CalendarEvent, today: date) -> str:
    days = (e.starts_on - today).days
    if days < 0:
        return "جارٍ الآن"
    if days == 0:
        return "اليوم"
    if days == 1:
        return "غداً"
    return f"بعد {days} يوم"


def _day(d: date) -> str:
    return f"{texts.WEEKDAY_NAMES[texts.WEEKDAY_BY_INDEX[d.weekday()]]} {d:%d/%m/%Y}"


def event_line(e: CalendarEvent, today: date | None = None, *, show_scope: bool = False) -> str:
    when = _day(e.starts_on) + (f" ← {_day(e.ends_on)}" if e.ends_on else "")
    line = f"📌 <b>{html.escape(e.title)}</b>\n🗓 {when}"
    if show_scope:
        line += f"\n🎯 {texts.year_label(e.year) if e.year else 'كل الكلية'}"
    if today is not None:
        line += f" • ⏳ {countdown(e, today)}"
    return line


async def calendar_text(session: AsyncSession, today: date, year: int | None, limit: int = 15) -> str:
    events = await upcoming(session, today, year)
    if not events:
        return "📆 <b>التقويم الأكاديمي</b>\n\n📭 لا توجد مواعيد قادمة مسجّلة."
    body = "\n\n".join(event_line(e, today) for e in events[:limit])
    more = f"\n\n… و{len(events) - limit} موعد آخر" if len(events) > limit else ""
    return f"📆 <b>التقويم الأكاديمي</b>\n\n{body}{more}"


# ---------- الإرسال ----------


async def _students(session: AsyncSession, year: int | None) -> list[int]:
    q = select(User.tg_id).where(User.status == APPROVED, User.university_id != "staff")
    if year is not None:
        q = q.where(User.year == year)
    return list((await session.scalars(q)).all())


async def _broadcast(bot: Bot, user_ids: list[int], text: str) -> int:
    sent = 0
    for uid in user_ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text):
            sent += 1
    return sent


async def send_calendar_reminders(bot: Bot, ctx: AppContext) -> int:
    """يومياً: تذكير قبل أسبوع (أو أقل إن أُضيف الموعد متأخراً) وقبل يوم. كل تذكير مرة واحدة."""
    today = now_local(ctx).date()
    due: list[tuple[CalendarEvent, str]] = []
    async with ctx.session_maker() as s:
        events = (await s.scalars(
            select(CalendarEvent).where(
                CalendarEvent.starts_on > today,
                CalendarEvent.starts_on <= today + timedelta(days=REMIND_WEEK),
                (CalendarEvent.reminded_1.is_(False)) | (CalendarEvent.reminded_7.is_(False)),
            )
        )).all()
        for e in events:
            days = (e.starts_on - today).days
            if days <= 1 and not e.reminded_1:
                e.reminded_1 = e.reminded_7 = True
                due.append((e, "⏰ <b>تذكير: غداً</b>"))
            elif days > 1 and not e.reminded_7:
                e.reminded_7 = True
                due.append((e, f"🗓 <b>تذكير: بعد {days} أيام</b>"))
        await s.commit()
        audiences = [(e, header, await _students(s, e.year)) for e, header in due]
    sent = 0
    for e, header, users in audiences:
        sent += await _broadcast(bot, users, f"{header}\n\n{event_line(e)}\n\n— {html.escape(ctx.faculty_name)}")
    if due:
        log.info("calendar reminders: %s events, %s messages", len(due), sent)
    return sent


async def announce_calendar(bot: Bot, ctx: AppContext) -> int:
    """يرسل لكل طالب المواعيد القادمة التي تخصه (الكلية + سنته)."""
    today = now_local(ctx).date()
    async with ctx.session_maker() as s:
        users = (await s.execute(
            select(User.tg_id, User.year).where(User.status == APPROVED, User.university_id != "staff")
        )).all()
        events = await upcoming(s, today, all_years=True)
    if not events:
        return 0
    await feed.post(bot, ctx, f"📆 <b>التقويم الأكاديمي — {html.escape(ctx.faculty_name)}</b>\n\n"
                    + "\n\n".join(event_line(e, today, show_scope=True) for e in events))
    sent = 0
    for uid, year in users:
        mine = [e for e in events if e.year is None or e.year == year]
        if not mine:
            continue
        body = "\n\n".join(event_line(e, today) for e in mine[:15])
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, f"📆 <b>التقويم الأكاديمي — {html.escape(ctx.faculty_name)}</b>\n\n{body}"):
            sent += 1
    return sent
