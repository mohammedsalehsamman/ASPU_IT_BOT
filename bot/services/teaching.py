"""أدوات الكادر مع الطلاب: محتوى الدكتور، إعلانات المادة، والمراسلة في الاتجاهين."""

from __future__ import annotations

import html
import logging
import time

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import TchCB
from bot.context import AppContext
from bot.db.models import (
    APPROVED,
    CONTACT_BOTH,
    CONTACT_DIRECT,
    CONTACT_RELAY,
    CourseMaterial,
    RelayLink,
    Staff,
    StaffPrefs,
    Subject,
    SubjectStaff,
    User,
    UserSubject,
)
from bot.keyboards import btn, markup
from bot.services import feed, groups
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter

log = logging.getLogger(__name__)

# امتدادات ملفات قابلة للتنفيذ لا تُرفع كمحتوى
BLOCKED_EXTENSIONS = (".exe", ".bat", ".cmd", ".msi", ".scr", ".com", ".js", ".vbs", ".ps1", ".apk", ".jar", ".dll")

TEACHING_ROLES = ("doctor", "assistant")
RELAY_COOLDOWN_SECONDS = 600
_last_relay: dict[tuple[int, int], float] = {}

KIND_HEADERS = {
    "ann": "📢 <b>إعلان</b>",
    "cancel": "⛔ <b>إلغاء / تأجيل محاضرة</b>",
}


def is_blocked_file(file_name: str | None) -> bool:
    return bool(file_name) and file_name.lower().endswith(BLOCKED_EXTENSIONS)


def relay_wait(student_id: int, staff_id: int) -> bool:
    return time.monotonic() - _last_relay.get((student_id, staff_id), -1e9) < RELAY_COOLDOWN_SECONDS


def mark_relay(student_id: int, staff_id: int) -> None:
    _last_relay[(student_id, staff_id)] = time.monotonic()


# ---------- إعدادات التواصل ----------


async def get_prefs(session: AsyncSession, staff_id: int) -> StaffPrefs:
    prefs = await session.get(StaffPrefs, staff_id)
    if prefs is None:
        prefs = StaffPrefs(staff_id=staff_id, contact_mode=CONTACT_RELAY, accepting=True)
        session.add(prefs)
        await session.flush()
    return prefs


_NEXT_MODE = {CONTACT_RELAY: CONTACT_DIRECT, CONTACT_DIRECT: CONTACT_BOTH, CONTACT_BOTH: CONTACT_RELAY}
MODE_LABELS = {
    CONTACT_RELAY: "عبر البوت (حسابي مخفي)",
    CONTACT_DIRECT: "مباشرة على حسابي",
    CONTACT_BOTH: "الاثنان",
}


def next_mode(mode: str) -> str:
    return _NEXT_MODE.get(mode, CONTACT_RELAY)


# ---------- إرسال للطلاب ----------


async def subscribers(session: AsyncSession, subject_id: int, only_notifiable: bool, exclude: int = 0) -> list[int]:
    query = (
        select(User.tg_id)
        .join(UserSubject, UserSubject.user_id == User.tg_id)
        .where(UserSubject.subject_id == subject_id, User.status == APPROVED, User.tg_id != exclude)
    )
    if only_notifiable:
        query = query.where(User.notify_new_files.is_(True))
    return list((await session.scalars(query)).all())


def _footer(staff: Staff) -> str:
    return f"👨‍🏫 {html.escape(staff.official_name)} ✅ <i>معتمد من عمادة الكلية</i>"


async def announce(bot: Bot, ctx: AppContext, subject: Subject, staff: Staff, kind: str, body: str) -> int:
    """إعلان نصي لمشتركي المادة وفي غروبها. يتجاوز إيقاف الإشعارات لأنه مهم (مثل إلغاء محاضرة)."""
    text = (
        f"{KIND_HEADERS[kind]}\n📚 {html.escape(subject.title)}\n\n"
        f"{html.escape(body)}\n\n{_footer(staff)}"
    )
    async with ctx.session_maker() as s:
        ids = await subscribers(s, subject.id, only_notifiable=False, exclude=staff.tg_id)
        group = await groups.get_group(s, subject.id)
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text):
            sent += 1
    if group is not None and group.chat_id < 0 and group.status == "active":
        await safe_send(bot, group.chat_id, text)
    await feed.post(bot, ctx, text)
    log.info("staff %s sent %s to %d subscribers of subject %s", staff.tg_id, kind, sent, subject.id)
    return sent


async def notify_material(bot: Bot, ctx: AppContext, material: CourseMaterial, subject: Subject, staff: Staff) -> int:
    """يُعلم المشتركين بمحتوى جديد (مع زر تحميل)، وينشر الملف نفسه في غروب المادة."""
    text = (
        f"🆕 <b>محتوى جديد من الدكتور</b>\n📚 {html.escape(subject.title)}\n"
        f"📄 {html.escape(material.title)}\n\n{_footer(staff)}"
    )
    kb = markup([[btn("📥 تحميل", TchCB(a="get", id=material.id))]])
    async with ctx.session_maker() as s:
        ids = await subscribers(s, subject.id, only_notifiable=True, exclude=staff.tg_id)
        group = await groups.get_group(s, subject.id)
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text, reply_markup=kb):
            sent += 1
    if group is not None and group.chat_id < 0 and group.status == "active":
        try:
            await bot.send_document(
                group.chat_id, material.tg_file_id, caption=f"{html.escape(material.title)}\n\n{_footer(staff)}"
            )
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot post material %s to group %s: %s", material.id, group.chat_id, e)
    return sent


# ---------- المراسلة ----------


async def deliver(
    bot: Bot, session: AsyncSession, message: Message, *, target: int, header: str, subject_id: int,
    reply_to: int, to_staff: bool,
) -> bool:
    """يرسل ترويسة ثم نسخة الرسالة للطرف الآخر، ويربط الاثنتين ليصل ردّه إلى المرسل."""
    try:
        h = await bot.send_message(target, header, disable_web_page_preview=True)
        c = await message.copy_to(target)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("relay to %s failed: %s", target, e)
        return False
    for mid in (h.message_id, c.message_id):
        session.add(
            RelayLink(chat_id=target, message_id=mid, reply_to_user=reply_to, subject_id=subject_id, to_staff=to_staff)
        )
    await session.commit()
    return True


def relay_header_to_staff(student: User, subject: Subject) -> str:
    return (
        f"✉️ <b>رسالة من طالب</b>\n📚 {html.escape(subject.title)}\n"
        f"👤 {html.escape(student.full_name)} • {texts.year_label(student.year)}\n\n"
        "↩️ ردّ (Reply) على هذه الرسالة أو التالية ليصله ردك."
    )


def relay_header_to_student(staff: Staff, subject: Subject) -> str:
    return (
        f"💬 <b>رد من {html.escape(staff.official_name)}</b> ✅\n📚 {html.escape(subject.title)}\n\n"
        "↩️ يمكنك الرد (Reply) على الرسالة التالية لمتابعة المحادثة."
    )


async def staff_for_subject(session: AsyncSession, subject_id: int) -> list[tuple[Staff, StaffPrefs | None, str | None]]:
    """الكادر المعيّن للمادة مع إعداداتهم واسم حسابهم. الاستقبال للأدوار في TEACHING_ROLES فقط."""
    rows = (await session.execute(
        select(Staff, StaffPrefs, User.username)
        .join(SubjectStaff, SubjectStaff.staff_id == Staff.tg_id)
        .outerjoin(StaffPrefs, StaffPrefs.staff_id == Staff.tg_id)
        .outerjoin(User, User.tg_id == Staff.tg_id)
        .where(SubjectStaff.subject_id == subject_id)
        .order_by(Staff.official_name)
    )).all()
    return [(st, pr, un) for st, pr, un in rows]
