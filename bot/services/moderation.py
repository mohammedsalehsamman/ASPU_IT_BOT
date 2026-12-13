"""حماية غروبات المواد: روابط، توجيه، كلمات محظورة، تحذيرات وكتم، وأرشفة الفصل والوضع الليلي."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import ChatPermissions, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    GROUP_ACTIVE,
    GROUP_ARCHIVED,
    CourseGroup,
    GroupWarn,
    SubjectStaff,
    User,
)
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter
from bot.utils.arabic import normalize

log = logging.getLogger("audit")

WARN_LIMIT = 3
NIGHT_START_HOUR = 0  # يُغلق الكتابة منتصف الليل
NIGHT_END_HOUR = 6  # ويُفتح الساعة 6 صباحاً (بتوقيت TIMEZONE)
MUTE_HOURS = 24

OPEN_PERMISSIONS = ChatPermissions(
    can_send_messages=True, can_send_audios=True, can_send_documents=True, can_send_photos=True,
    can_send_videos=True, can_send_video_notes=True, can_send_voice_notes=True, can_send_polls=True,
    can_send_other_messages=True, can_add_web_page_previews=True,
)
CLOSED_PERMISSIONS = ChatPermissions(can_send_messages=False)


# ---------- كشف المخالفات (بدون قاعدة بيانات) ----------


def banned_words(ctx: AppContext) -> list[str]:
    raw = ctx.settings.get("group_banned_words").replace("،", ",").replace("\n", ",")
    return [w for w in (normalize(x).strip() for x in raw.split(",")) if w]


def _has_link(message: Message) -> bool:
    entities = (message.entities or []) + (message.caption_entities or [])
    return any(e.type in ("url", "text_link") for e in entities)


def detect_violation(message: Message, ctx: AppContext) -> str | None:
    if ctx.settings.get_bool("group_anti_link") and _has_link(message):
        return "الروابط الخارجية ممنوعة"
    if ctx.settings.get_bool("group_anti_forward") and message.forward_origin is not None:
        return "إعادة توجيه الرسائل ممنوعة"
    words = banned_words(ctx)
    if words:
        text = f" {normalize(message.text or message.caption or '')} "
        if any(f" {w} " in text for w in words):
            return "كلمة غير لائقة"
    return None


# ---------- الصلاحيات ----------


async def is_exempt(session: AsyncSession, ctx: AppContext, group: CourseGroup, user_id: int) -> bool:
    """الأدمن وكادر المادة (دكتور، معيد، مندوب) لا تُطبَّق عليهم القيود ولا يُحذَّرون."""
    if ctx.is_admin(user_id, await session.get(User, user_id)):
        return True
    return await session.get(SubjectStaff, (group.subject_id, user_id)) is not None


# ---------- التحذير والكتم ----------


async def mute(bot: Bot, chat_id: int, user_id: int, hours: int = MUTE_HOURS) -> bool:
    try:
        await bot.restrict_chat_member(
            chat_id, user_id, permissions=CLOSED_PERMISSIONS, until_date=timedelta(hours=hours)
        )
        return True
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("cannot mute %s in %s: %s", user_id, chat_id, e)
        return False


async def unmute(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        await bot.restrict_chat_member(chat_id, user_id, permissions=OPEN_PERMISSIONS)
        return True
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.warning("cannot unmute %s in %s: %s", user_id, chat_id, e)
        return False


async def warn(bot: Bot, session: AsyncSession, chat_id: int, user_id: int) -> tuple[int, bool]:
    """يضيف تحذيراً. عند بلوغ الحد يُكتم 24 ساعة ويُصفَّر العداد. يعيد (العدد، هل كُتم)."""
    row = await session.get(GroupWarn, (chat_id, user_id))
    if row is None:
        row = GroupWarn(chat_id=chat_id, user_id=user_id, count=0)
        session.add(row)
    row.count += 1
    row.updated_at = utcnow()
    count = row.count
    muted = False
    if count >= WARN_LIMIT:
        muted = await mute(bot, chat_id, user_id)
        row.count = 0
    await session.commit()
    return count, muted


async def delete_message(bot: Bot, chat_id: int, message_id: int) -> bool:
    try:
        await bot.delete_message(chat_id, message_id)
        return True
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        log.info("cannot delete %s in %s: %s", message_id, chat_id, e)
        return False


# ---------- أرشفة الفصل والوضع الليلي ----------


async def _set_permissions(bot: Bot, chat_id: int, permissions: ChatPermissions) -> bool:
    for _ in range(2):
        try:
            await bot.set_chat_permissions(chat_id, permissions)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot set permissions in %s: %s", chat_id, e)
            return False
    return False


async def _real_groups(session: AsyncSession, status: str) -> list[CourseGroup]:
    rows = (await session.scalars(select(CourseGroup).where(CourseGroup.status == status))).all()
    return [g for g in rows if g.chat_id < 0]


async def archive_groups(bot: Bot, ctx: AppContext) -> int:
    """نهاية الفصل: كل الغروبات للقراءة فقط ولا تقبل أعضاء جدداً."""
    done = 0
    async with ctx.session_maker() as s:
        for g in await _real_groups(s, GROUP_ACTIVE):
            await bulk_limiter.acquire()
            if await _set_permissions(bot, g.chat_id, CLOSED_PERMISSIONS):
                g.status = GROUP_ARCHIVED
                done += 1
                await safe_send(bot, g.chat_id, "📦 انتهى الفصل، أُرشفت هذه المجموعة وأصبحت للقراءة فقط.")
        await s.commit()
    log.info("archived %d groups", done)
    return done


async def restore_groups(bot: Bot, ctx: AppContext) -> int:
    done = 0
    async with ctx.session_maker() as s:
        for g in await _real_groups(s, GROUP_ARCHIVED):
            await bulk_limiter.acquire()
            if await _set_permissions(bot, g.chat_id, OPEN_PERMISSIONS):
                g.status = GROUP_ACTIVE
                done += 1
        await s.commit()
    log.info("restored %d groups", done)
    return done


async def _night(bot: Bot, ctx: AppContext, permissions: ChatPermissions) -> int:
    done = 0
    async with ctx.session_maker() as s:
        for g in await _real_groups(s, GROUP_ACTIVE):
            await bulk_limiter.acquire()
            if await _set_permissions(bot, g.chat_id, permissions):
                done += 1
    return done


async def night_close(bot: Bot, ctx: AppContext) -> int:
    """يُغلق الكتابة في الغروبات ليلاً إذا كان الوضع الليلي مفعّلاً."""
    return await _night(bot, ctx, CLOSED_PERMISSIONS) if ctx.settings.get_bool("group_night_mode") else 0


async def night_open(bot: Bot, ctx: AppContext) -> int:
    return await _night(bot, ctx, OPEN_PERMISSIONS) if ctx.settings.get_bool("group_night_mode") else 0


async def night_off(bot: Bot, ctx: AppContext) -> int:
    """عند إيقاف الوضع الليلي نفتح الغروبات فوراً."""
    return await _night(bot, ctx, OPEN_PERMISSIONS)
