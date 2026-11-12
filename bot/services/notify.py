"""إرسال الرسائل للأدمن وللطلاب: طلبات الانتساب، إشعارات الملفات الجديدة، الإذاعة."""

from __future__ import annotations

import asyncio
import html
import logging
from collections import defaultdict

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, Message
from sqlalchemy import func, select

from bot import texts
from bot.callbacks import ReqCB, SecCB
from bot.context import AppContext
from bot.db.models import APPROVED, File, Subject, User
from bot.keyboards import btn, markup, short

log = logging.getLogger(__name__)


def admin_targets(ctx: AppContext) -> list[int]:
    group = ctx.admin_group_id
    if group:
        return [group]
    return sorted(ctx.config.admins)


async def send_to_admins(bot: Bot, ctx: AppContext, text: str, **kwargs) -> list[Message]:
    sent = []
    for chat_id in admin_targets(ctx):
        try:
            sent.append(await bot.send_message(chat_id, text, **kwargs))
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot message admin chat %s: %s", chat_id, e)
    return sent


def request_caption(user: User) -> str:
    username = f"@{user.username}" if user.username else "—"
    return (
        "📝 <b>طلب انتساب جديد</b>\n\n"
        f"👤 الاسم: <b>{html.escape(user.full_name)}</b>\n"
        f"🎫 الرقم الجامعي: <code>{html.escape(user.university_id or '')}</code>\n"
        f"🎓 السنة: {texts.year_label(user.year)}\n"
        f"🔗 الحساب: {username}\n"
        f"🆔 <code>{user.tg_id}</code>"
    )


def request_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return markup(
        [[btn("✅ قبول", ReqCB(a="ok", uid=user_id)), btn("❌ رفض", ReqCB(a="no", uid=user_id))]]
    )


async def send_request(bot: Bot, ctx: AppContext, user: User, chat_ids: list[int] | None = None) -> None:
    for chat_id in chat_ids or admin_targets(ctx):
        try:
            if user.card_photo_file_id:
                await bot.send_photo(
                    chat_id,
                    user.card_photo_file_id,
                    caption=request_caption(user),
                    reply_markup=request_keyboard(user.tg_id),
                )
            else:
                await bot.send_message(
                    chat_id, request_caption(user), reply_markup=request_keyboard(user.tg_id)
                )
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot send request to %s: %s", chat_id, e)


async def safe_send(bot: Bot, chat_id: int, text: str, **kwargs) -> bool:
    for _ in range(2):
        try:
            await bot.send_message(chat_id, text, **kwargs)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramForbiddenError, TelegramBadRequest):
            return False
    return False


async def notify_new_files(bot: Bot, ctx: AppContext, file_ids: list[int]) -> int:
    """يرسل لكل طالب رسالة واحدة بالملفات الجديدة في مواد سنته."""
    if not file_ids:
        return 0
    async with ctx.session_maker() as s:
        groups: list[tuple[int, str, int]] = []
        for i in range(0, len(file_ids), 500):
            part = file_ids[i : i + 500]
            rows = await s.execute(
                select(File.subject_id, File.section, func.count())
                .where(File.id.in_(part), File.is_hidden.is_(False))
                .group_by(File.subject_id, File.section)
            )
            groups.extend((sid, sec, n) for sid, sec, n in rows.all())
        subjects = {
            x.id: x
            for x in (
                await s.scalars(select(Subject).where(Subject.id.in_({g[0] for g in groups})))
            ).all()
        }
        by_year: dict[int, list[tuple[Subject, str, int]]] = defaultdict(list)
        for sid, sec, n in groups:
            subj = subjects.get(sid)
            if subj and subj.year and subj.is_visible and not subj.removed:
                by_year[subj.year].append((subj, sec, n))
        if not by_year:
            return 0
        users = (
            await s.execute(
                select(User.tg_id, User.year).where(
                    User.status == APPROVED,
                    User.notify_new_files.is_(True),
                    User.year.in_(list(by_year)),
                )
            )
        ).all()

    sent = 0
    messages: dict[int, tuple[str, InlineKeyboardMarkup]] = {}
    for year, items in by_year.items():
        lines = ["🆕 <b>محتوى جديد في مواد سنتك</b>\n"]
        buttons = []
        for subj, sec, n in items:
            lines.append(f"• {html.escape(subj.title)} – {texts.SECTION_LABELS[sec]}: {n} ملف")
            if len(buttons) < 8:
                buttons.append(
                    [btn(short(f"{subj.title} – {texts.SECTION_LABELS[sec]}"), SecCB(sid=subj.id, sec=sec))]
                )
        lines.append("\n🔕 لإيقاف الإشعارات: 👤 حسابي")
        messages[year] = ("\n".join(lines), markup(buttons))

    for tg_id, year in users:
        text, kb = messages[year]
        if await safe_send(bot, tg_id, text, reply_markup=kb):
            sent += 1
        await asyncio.sleep(0.05)
    return sent


async def broadcast(
    bot: Bot, user_ids: list[int], from_chat_id: int, message_id: int
) -> tuple[int, int]:
    ok = failed = 0
    for uid in user_ids:
        for _ in range(2):
            try:
                await bot.copy_message(uid, from_chat_id, message_id)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except (TelegramForbiddenError, TelegramBadRequest):
                failed += 1
                break
        else:
            failed += 1
        await asyncio.sleep(0.05)
    return ok, failed
