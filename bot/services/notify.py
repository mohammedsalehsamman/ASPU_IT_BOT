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
from bot.db.models import APPROVED, File, Subject, User, UserSubject
from bot.keyboards import btn, markup, short
from bot.services.ratelimit import bulk_limiter
from bot.utils.tg import user_link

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
    return (
        "📝 <b>طلب انتساب جديد</b>\n\n"
        f"👤 الاسم: <b>{html.escape(user.full_name)}</b>\n"
        f"🎫 الرقم الجامعي: <code>{html.escape(user.university_id or '')}</code>\n"
        f"🎓 السنة: {texts.year_label(user.year)}\n"
        f"💬 حساب التيليغرام: {user_link(user.tg_id, user.full_name, user.username)}"
    )


def request_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return markup(
        [[btn("✅ قبول", ReqCB(a="ok", uid=user_id)), btn("❌ رفض", ReqCB(a="no", uid=user_id))]]
    )


async def send_request(bot: Bot, ctx: AppContext, user: User, chat_ids: list[int] | None = None) -> None:
    for chat_id in chat_ids or admin_targets(ctx):
        try:
            await bot.send_message(
                chat_id,
                request_caption(user),
                reply_markup=request_keyboard(user.tg_id),
                disable_web_page_preview=True,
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
    """يرسل لكل طالب رسالة واحدة بالملفات الجديدة في «موادي»، أو في مواد سنته إن لم يحدد مواده."""
    if not file_ids:
        return 0
    async with ctx.session_maker() as s:
        counts: dict[tuple[int, str], int] = {}
        for i in range(0, len(file_ids), 500):
            part = file_ids[i : i + 500]
            rows = await s.execute(
                select(File.subject_id, File.section, func.count())
                .where(File.id.in_(part), File.is_hidden.is_(False), File.removed.is_(False))
                .group_by(File.subject_id, File.section)
            )
            for sid, sec, n in rows.all():
                counts[(sid, sec)] = counts.get((sid, sec), 0) + n
        subjects = {
            x.id: x
            for x in (
                await s.scalars(select(Subject).where(Subject.id.in_({k[0] for k in counts})))
            ).all()
            if x.is_visible and not x.removed
        }
        if not subjects:
            return 0
        users = (
            await s.execute(
                select(User.tg_id, User.year).where(
                    User.status == APPROVED, User.notify_new_files.is_(True)
                )
            )
        ).all()
        my_subjects: dict[int, set[int]] = defaultdict(set)
        for uid, sid in (await s.execute(select(UserSubject.user_id, UserSubject.subject_id))).all():
            my_subjects[uid].add(sid)

    by_subject: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for (sid, sec), n in counts.items():
        if sid in subjects:
            by_subject[sid].append((sec, n))
    by_year: dict[int, set[int]] = defaultdict(set)
    for sid, subj in subjects.items():
        if subj.year:
            by_year[subj.year].add(sid)

    sent = 0
    for tg_id, year in users:
        relevant = my_subjects.get(tg_id) or by_year.get(year or 0, set())
        relevant = sorted(relevant & set(by_subject), key=lambda x: subjects[x].title)
        if not relevant:
            continue
        lines = ["🆕 <b>محتوى جديد في موادك</b>\n"]
        buttons = []
        for sid in relevant:
            subj = subjects[sid]
            for sec, n in sorted(by_subject[sid], key=lambda x: texts.SECTION_ORDER.index(x[0])):
                lines.append(f"• {html.escape(subj.title)} – {texts.SECTION_LABELS[sec]}: {n} ملف")
                if len(buttons) < 8:
                    buttons.append(
                        [btn(short(f"{subj.title} – {texts.SECTION_LABELS[sec]}"), SecCB(sid=sid, sec=sec))]
                    )
        lines.append("\n🔕 لإيقاف الإشعارات: 👤 حسابي")
        await bulk_limiter.acquire()
        if await safe_send(bot, tg_id, "\n".join(lines), reply_markup=markup(buttons)):
            sent += 1
    return sent


async def broadcast(
    bot: Bot, user_ids: list[int], from_chat_id: int, message_id: int
) -> tuple[int, int]:
    ok = failed = 0
    for uid in user_ids:
        await bulk_limiter.acquire()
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
    return ok, failed
