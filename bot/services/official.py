"""الإعلانات الرسمية (بموافقة العمادة) وصندوق الشكاوى والمقترحات."""

from __future__ import annotations

import html
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import OffCB
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    ANN_PUBLISHED,
    ANN_REJECTED,
    APPROVED,
    SCOPE_FACULTY,
    SCOPE_SUBJECT,
    SCOPE_YEAR,
    Announcement,
    Complaint,
    Staff,
    Subject,
    User,
    UserSubject,
)
from bot.keyboards import btn, markup
from bot.services import feed, roles
from bot.services.notify import admin_targets, safe_send
from bot.services.ratelimit import bulk_limiter

log = logging.getLogger("audit")

MAX_ANNOUNCEMENT = 2500
MAX_COMPLAINT = 1000
COMPLAINTS_PER_DAY = 3


# ---------- الصلاحيات ----------


async def role_of(session: AsyncSession, user_id: int) -> str | None:
    staff = await session.get(Staff, user_id)
    return staff.role if staff else None


async def can_write(ctx: AppContext, session: AsyncSession, user_id: int) -> bool:
    user = await session.get(User, user_id)
    return roles.has_perm(await role_of(session, user_id), "announce.write", is_admin=ctx.is_admin(user_id, user))


async def can_review(ctx: AppContext, session: AsyncSession, user_id: int, chat_id: int) -> bool:
    """من يعتمد الإعلانات ويرد على الشكاوى: العميد ونائبه ورئيس الدائرة. الأدمن فقط إذا لم تُضبط مجموعة عمادة."""
    role = await role_of(session, user_id)
    if roles.has_perm(role, "announce.approve"):
        return True
    user = await session.get(User, user_id)
    return ctx.is_admin(user_id, user) and not ctx.dean_group_id


def review_targets(ctx: AppContext) -> list[int]:
    return [ctx.dean_group_id] if ctx.dean_group_id else admin_targets(ctx)


# ---------- الإعلانات ----------


async def scope_label(session: AsyncSession, ann: Announcement) -> str:
    if ann.scope == SCOPE_FACULTY:
        return "كل طلاب الكلية"
    if ann.scope == SCOPE_YEAR:
        return texts.year_label(ann.target)
    subject = await session.get(Subject, ann.target)
    return f"مادة {subject.title}" if subject else "مادة محذوفة"


async def audience(session: AsyncSession, ann: Announcement) -> list[int]:
    query = select(User.tg_id).where(User.status == APPROVED, User.university_id != "staff")
    if ann.scope == SCOPE_YEAR:
        query = query.where(User.year == ann.target)
    elif ann.scope == SCOPE_SUBJECT:
        query = query.join(UserSubject, UserSubject.user_id == User.tg_id).where(UserSubject.subject_id == ann.target)
    return list((await session.scalars(query)).all())


def render(ctx: AppContext, ann: Announcement, scope: str) -> str:
    return (
        f"📌 <b>إعلان رسمي</b> — {html.escape(ctx.faculty_name)}\n"
        f"🎯 {html.escape(scope)}\n\n{html.escape(ann.text)}\n\n"
        "<i>صادر عن عمادة الكلية عبر البوت المعتمد</i>"
    )


async def submit(bot: Bot, ctx: AppContext, session: AsyncSession, ann: Announcement) -> None:
    """يرسل الإعلان لمراجعة العمادة مع أزرار الاعتماد والرفض."""
    label = await scope_label(session, ann)
    author = await session.get(Staff, ann.author_id) or await session.get(User, ann.author_id)
    author_name = getattr(author, "official_name", None) or getattr(author, "full_name", "") or str(ann.author_id)
    text = (
        f"📝 <b>إعلان بانتظار الاعتماد</b> #{ann.id}\n✍️ {html.escape(author_name)}\n🎯 {html.escape(label)}\n\n"
        f"{html.escape(ann.text)}"
    )
    kb = markup([[btn("✅ اعتماد ونشر", OffCB(a="ok", id=ann.id)), btn("❌ رفض", OffCB(a="no", id=ann.id))]])
    for chat_id in review_targets(ctx):
        try:
            msg = await bot.send_message(chat_id, text, reply_markup=kb)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot send announcement review to %s: %s", chat_id, e)
            continue
        ann.review_chat_id, ann.review_message_id = chat_id, msg.message_id
    await session.commit()


async def publish(bot: Bot, ctx: AppContext, session: AsyncSession, ann: Announcement, approver: int) -> None:
    """يعتمد الإعلان ويرسله بالخلفية للمستهدفين وإلى قناة الإعلانات."""
    ann.status = ANN_PUBLISHED
    ann.approved_by = approver
    ann.published_at = utcnow()
    label = await scope_label(session, ann)
    ids = await audience(session, ann)
    await session.commit()
    log.info("announcement %s approved by %s for %d users", ann.id, approver, len(ids))
    ctx.spawn(_deliver(bot, ctx, ann.id, render(ctx, ann, label), ids))


async def _deliver(bot: Bot, ctx: AppContext, ann_id: int, text: str, ids: list[int]) -> None:
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text):
            sent += 1
    if ctx.announce_channel_id:
        await safe_send(bot, ctx.announce_channel_id, text)
    await feed.post(bot, ctx, text)
    async with ctx.session_maker() as s:
        ann = await s.get(Announcement, ann_id)
        if ann:
            ann.sent_count = sent
            await s.commit()
            author = ann.author_id
    await safe_send(bot, author, f"✅ نُشر إعلانك #{ann_id} ووصل إلى {sent} طالب.")


async def reject(bot: Bot, session: AsyncSession, ann: Announcement, reviewer: int) -> None:
    ann.status = ANN_REJECTED
    ann.approved_by = reviewer
    await session.commit()
    log.info("announcement %s rejected by %s", ann.id, reviewer)
    await safe_send(bot, ann.author_id, f"❌ لم تعتمد العمادة إعلانك #{ann.id}.")


# ---------- الشكاوى ----------


async def complaints_today(session: AsyncSession, user_id: int) -> int:
    since = utcnow() - timedelta(days=1)
    return await session.scalar(
        select(func.count()).select_from(Complaint).where(Complaint.user_id == user_id, Complaint.created_at >= since)
    ) or 0


def complainant_line(user: User | None) -> str:
    """الشكاوى تصل للعمادة باسم الطالب حصراً: الاسم والرقم الجامعي والسنة."""
    if user is None:
        return "👤 —"
    return f"👤 {html.escape(user.full_name)} • 🆔 {html.escape(user.university_id)} • {texts.year_label(user.year)}"


async def file_complaint(bot: Bot, ctx: AppContext, session: AsyncSession, user: User, text: str) -> Complaint | None:
    c = Complaint(user_id=user.tg_id, text=text)
    session.add(c)
    await session.flush()
    who = complainant_line(user)
    body = (
        f"📮 <b>شكوى / مقترح</b> #{c.id}\n{who}\n\n{html.escape(text)}\n\n"
        "↩️ ردّ (Reply) على هذه الرسالة ليصل الرد للطالب."
    )
    for chat_id in review_targets(ctx):
        try:
            msg = await bot.send_message(chat_id, body)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot send complaint to %s: %s", chat_id, e)
            continue
        c.review_chat_id, c.review_message_id = chat_id, msg.message_id
        break
    await session.commit()
    if c.review_message_id is None:
        return None
    return c


async def answer_complaint(bot: Bot, session: AsyncSession, c: Complaint, reply_text: str) -> bool:
    ok = await safe_send(
        bot, c.user_id, f"📬 <b>رد إدارة الكلية على شكواك #{c.id}</b>\n\n{html.escape(reply_text)}"
    )
    if ok:
        c.status = "answered"
        c.reply = reply_text
        await session.commit()
    return ok


async def find_complaint(session: AsyncSession, chat_id: int, message_id: int) -> Complaint | None:
    return await session.scalar(
        select(Complaint).where(Complaint.review_chat_id == chat_id, Complaint.review_message_id == message_id)
    )
