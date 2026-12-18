"""غروبات المواد: الإنشاء، ربط المجموعة بالمادة، قبول الطلاب وطردهم حسب «موادي».

لماذا طلب انضمام؟ بوت تيليغرام لا يستطيع إضافة شخص لمجموعة، فنضع رابط دعوة بخيار «طلب انضمام»
ويوافق عليه البوت فقط إذا كانت المادة في «موادي» عند الطالب. فلا يدخل أحد برابط مسرّب.
"""

from __future__ import annotations

import asyncio
import html
import logging
import random
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    APPROVED,
    GROUP_ACTIVE,
    GROUP_CREATING,
    VISIBLE_SUBJECT,
    CourseGroup,
    GroupMember,
    Staff,
    Subject,
    SubjectStaff,
    User,
    UserSubject,
)
from bot.services.notify import safe_send
from bot.services.roles import GROUP_ADMIN_ROLES

log = logging.getLogger("audit")


class GroupCreator(Protocol):
    """ينشئ مجموعة خارقة (supergroup) ويضيف البوت إليها كمشرف، ويعيد رقمها كما يراه Bot API."""

    async def create_group(self, title: str, about: str, bot_username: str) -> int: ...


# ---------- استعلامات ----------


async def get_group(session: AsyncSession, subject_id: int) -> CourseGroup | None:
    return await session.get(CourseGroup, subject_id)


async def group_by_chat(session: AsyncSession, chat_id: int) -> CourseGroup | None:
    return await session.scalar(select(CourseGroup).where(CourseGroup.chat_id == chat_id))


async def _is_admin(session: AsyncSession, ctx: AppContext, user_id: int) -> bool:
    return ctx.is_admin(user_id, await session.get(User, user_id))


def group_title(subject: Subject) -> str:
    return f"IT • {subject.title}" + (f" • {subject.code}" if subject.code else "")


# ---------- قرار الدخول ----------


async def join_decision(session: AsyncSession, ctx: AppContext, group: CourseGroup, user_id: int) -> tuple[bool, str]:
    """هل يُقبل طلب انضمام هذا الشخص لغروب المادة؟ يعيد (مقبول، سبب الرفض)."""
    if group.status != GROUP_ACTIVE:
        return False, "هذه المجموعة مؤرشفة حالياً."
    if await _is_admin(session, ctx, user_id):
        return True, ""
    if await session.get(SubjectStaff, (group.subject_id, user_id)) is not None:
        return True, ""
    user = await session.get(User, user_id)
    if user is None or user.status != APPROVED:
        return False, "حسابك غير مقبول في البوت بعد."
    if await session.get(UserSubject, (user_id, group.subject_id)) is None:
        return False, "أضف المادة إلى «📌 موادي» أولاً ثم اطلب الانضمام من جديد."
    return True, ""


async def record_member(session: AsyncSession, chat_id: int, user_id: int) -> None:
    if await session.get(GroupMember, (chat_id, user_id)) is None:
        session.add(GroupMember(chat_id=chat_id, user_id=user_id, joined_at=utcnow()))


async def forget_member(session: AsyncSession, chat_id: int, user_id: int) -> None:
    await session.execute(
        delete(GroupMember).where(GroupMember.chat_id == chat_id, GroupMember.user_id == user_id)
    )


# ---------- عمليات تيليغرام ----------


async def kick(bot: Bot, chat_id: int, user_id: int) -> bool:
    """طرد مع إمكانية العودة لاحقاً (حظر ثم فك الحظر)."""
    for _ in range(2):
        try:
            await bot.ban_chat_member(chat_id, user_id)
            await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot kick %s from %s: %s", user_id, chat_id, e)
            return False
    return False


async def promote_staff(bot: Bot, chat_id: int, user_id: int, promote: bool = True, role: str | None = None) -> bool:
    """يرقّي الدكتور/المعيد مشرفاً في غروب مادته، أو يسحب الإشراف. المندوب: حذف وكتم فقط."""
    full = promote and role != "rep"
    try:
        await bot.promote_chat_member(
            chat_id,
            user_id,
            can_manage_chat=promote,
            can_delete_messages=promote,
            can_restrict_members=promote,
            can_pin_messages=full,
            can_invite_users=full,
        )
        return True
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        # غالباً لم ينضم للمجموعة بعد، وسيُرقّى عند قبول طلب انضمامه
        log.info("cannot %s %s in %s: %s", "promote" if promote else "demote", user_id, chat_id, e)
        return False


async def register_group(
    bot: Bot, ctx: AppContext, session: AsyncSession, subject_id: int, chat_id: int, via: str
) -> CourseGroup:
    """يربط مجموعة موجودة بمادة وينشئ لها رابط طلب انضمام. يستبدل الربط السابق للمادة."""
    existing_chat = await group_by_chat(session, chat_id)
    if existing_chat is not None and existing_chat.subject_id != subject_id:
        await session.delete(existing_chat)
        await session.flush()
    group = await session.get(CourseGroup, subject_id)
    if group is None:
        group = CourseGroup(subject_id=subject_id, chat_id=chat_id, created_via=via)
        session.add(group)
    else:
        group.chat_id = chat_id
        group.created_via = via
    group.status = GROUP_ACTIVE
    subject = await session.get(Subject, subject_id)
    link = await bot.create_chat_invite_link(
        chat_id, name=(subject.title if subject else "course")[:32], creates_join_request=True
    )
    group.invite_link = link.invite_link
    await session.commit()
    log.info("group %s linked to subject %s (%s)", chat_id, subject_id, via)

    # من عُيّن للمادة قبل وجود الغروب يصله رابط الانضمام
    staff_ids = (await session.scalars(select(SubjectStaff.staff_id).where(SubjectStaff.subject_id == subject_id))).all()
    for staff_id in staff_ids:
        staff = await session.get(Staff, staff_id)
        if staff and staff.role in GROUP_ADMIN_ROLES:
            await safe_send(
                bot, staff_id,
                f"👥 تم إنشاء مجموعة مادة <b>{html.escape(subject.title if subject else '')}</b>، انضم إليها من هنا:\n"
                f"{group.invite_link}",
            )
    return group


async def create_group_for_subject(bot: Bot, ctx: AppContext, subject_id: int) -> CourseGroup | None:
    """ينشئ غروب المادة بالحساب المساعد. يعيد None إذا لم يُفعَّل أو فشل."""
    creator = ctx.group_creator
    if creator is None:
        return None
    async with ctx.session_maker() as s:
        subject = await s.get(Subject, subject_id)
        if subject is None or subject.removed:
            return None
        if await get_group(s, subject_id) is not None:
            return await get_group(s, subject_id)
        title = group_title(subject)
        about = f"مجموعة مادة {subject.title} — كلية الهندسة المعلوماتية. الدخول لمن أضاف المادة إلى «موادي» في البوت."
        # حجز مسبق يمنع إنشاء مجموعتين لنفس المادة إذا طُلب الإنشاء مرتين معاً
        try:
            s.add(CourseGroup(subject_id=subject_id, chat_id=-subject_id, status=GROUP_CREATING, created_via="userbot"))
            await s.commit()
        except IntegrityError:  # طلب آخر حجز المادة قبلنا
            await s.rollback()
            return await get_group(s, subject_id)
        try:
            chat_id = await creator.create_group(title, about, ctx.bot_username)
        except Exception:  # أي فشل من الحساب المساعد يجب ألا يوقف البوت
            log.exception("group creation failed for subject %s", subject_id)
            await s.execute(delete(CourseGroup).where(CourseGroup.subject_id == subject_id))
            await s.commit()
            return None
        await s.execute(delete(CourseGroup).where(CourseGroup.subject_id == subject_id))
        await s.commit()
        return await register_group(bot, ctx, s, subject_id, chat_id, via="userbot")


async def missing_subject_ids(session: AsyncSession) -> list[int]:
    have = select(CourseGroup.subject_id)
    rows = await session.scalars(
        select(Subject.id)
        .where(VISIBLE_SUBJECT, Subject.id.not_in(have))
        # المواد بلا سنة (اختيارية أو غير مصنفة) في الآخر، فلا تقع عليها «التجربة»
        .order_by(Subject.year.is_(None), Subject.year, Subject.code)
    )
    return list(rows.all())


async def provision_missing(
    bot: Bot, ctx: AppContext, report_chat_id: int | None = None, delay: tuple[float, float] = (90, 120),
    *, subject_ids: list[int] | None = None,
) -> int:
    """ينشئ غروبات المواد الناقصة تدريجياً (فاصل بين كل مجموعة حتى لا يقيّد تيليغرام الحساب)."""
    if ctx.group_creator is None:
        return 0
    async with ctx.session_maker() as s:
        todo = await missing_subject_ids(s)
    if subject_ids is not None:
        selected = set(subject_ids)
        todo = [sid for sid in todo if sid in selected]
    created = 0
    for i, sid in enumerate(todo):
        group = await create_group_for_subject(bot, ctx, sid)
        if group is not None:
            created += 1
        if report_chat_id and (i + 1) % 10 == 0:
            await safe_send(bot, report_chat_id, f"👥 إنشاء الغروبات: {created} من {len(todo)}")
        if i < len(todo) - 1:
            await asyncio.sleep(random.uniform(*delay))
    if report_chat_id:
        await safe_send(bot, report_chat_id, f"✅ انتهى إنشاء الغروبات: {created} من {len(todo)}")
    return created


# ---------- ربط «موادي» بالغروب ----------


async def on_subscribe(bot: Bot, ctx: AppContext, session: AsyncSession, subject_id: int) -> None:
    """طالب أضاف المادة: إن لم يكن لها غروب يُنشأ بالخلفية (إذا فُعّل الحساب المساعد)."""
    if not ctx.settings.get_bool("group_on_subscribe"):
        return
    if ctx.group_creator is None or await get_group(session, subject_id) is not None:
        return
    ctx.spawn(create_group_for_subject(bot, ctx, subject_id))


async def on_unsubscribe(bot: Bot, ctx: AppContext, session: AsyncSession, user_id: int, subject_id: int) -> bool:
    """طالب أزال المادة: يُطرد من غروبها إن كان عضواً (إلا الكادر والأدمن). يعيد True إذا طُرد."""
    group = await get_group(session, subject_id)
    if group is None or await session.get(GroupMember, (group.chat_id, user_id)) is None:
        return False
    if await _is_admin(session, ctx, user_id) or await session.get(SubjectStaff, (subject_id, user_id)):
        return False
    await kick(bot, group.chat_id, user_id)
    await forget_member(session, group.chat_id, user_id)
    await session.commit()
    log.info("user %s removed subject %s: kicked from group %s", user_id, subject_id, group.chat_id)
    return True


async def kick_everywhere(bot: Bot, session: AsyncSession, user_id: int) -> int:
    """يطرد الشخص من كل الغروبات (عند الحظر أو الحذف). يعيد عدد الغروبات."""
    chat_ids = (await session.scalars(select(GroupMember.chat_id).where(GroupMember.user_id == user_id))).all()
    for chat_id in chat_ids:
        await kick(bot, chat_id, user_id)
    await session.execute(delete(GroupMember).where(GroupMember.user_id == user_id))
    await session.commit()
    if chat_ids:
        log.info("user %s kicked from %d groups", user_id, len(chat_ids))
    return len(chat_ids)


async def reconcile(bot: Bot, ctx: AppContext) -> int:
    """مهمة ليلية: يطرد كل عضو لم يعد مسموحاً له (أزال المادة أو حُظر وفاته الطرد الفوري)."""
    kicked = 0
    async with ctx.session_maker() as s:
        rows = (await s.execute(
            select(GroupMember.chat_id, GroupMember.user_id, CourseGroup)
            .join(CourseGroup, CourseGroup.chat_id == GroupMember.chat_id)
        )).all()
        for chat_id, user_id, group in rows:
            if group.status != GROUP_ACTIVE:
                continue
            allowed, _ = await join_decision(s, ctx, group, user_id)
            if allowed:
                continue
            await kick(bot, chat_id, user_id)
            await forget_member(s, chat_id, user_id)
            kicked += 1
        await s.commit()
    if kicked:
        log.info("group reconcile kicked %d members", kicked)
    return kicked


async def clear_stale_reservations(session: AsyncSession) -> None:
    """حجوزات «قيد الإنشاء» تبقى إن توقف البوت أثناء الإنشاء: نحذفها عند التشغيل."""
    await session.execute(delete(CourseGroup).where(CourseGroup.status == GROUP_CREATING))
    await session.commit()
