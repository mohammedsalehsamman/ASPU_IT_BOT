"""قبول ورفض الطالب: مشترك بين لوحة الإدارة والقبول التلقائي من قائمة الطلاب."""

from __future__ import annotations

import html
import logging

from aiogram import Bot

from bot import texts
from bot.callbacks import MyCB
from bot.context import AppContext
from bot.db.models import APPROVED, REJECTED, User
from bot.keyboards import btn, main_menu, markup
from bot.services import feed
from bot.services.notify import safe_send

log = logging.getLogger("audit")


async def approve_user(bot: Bot, user: User, admin_id: int | None, ctx: AppContext) -> None:
    """admin_id = None يعني قبولاً تلقائياً من قائمة الطلاب."""
    user.status = APPROVED
    user.approved_by = admin_id
    user.reject_reason = None
    if admin_id is None:
        log.info("auto-approved %s (%s) via roster", user.tg_id, user.university_id)
    else:
        log.info("admin %s approved %s (%s)", admin_id, user.tg_id, user.university_id)
    if await safe_send(
        bot,
        user.tg_id,
        texts.approved_message(html.escape(user.full_name.split()[0] if user.full_name else "")),
        reply_markup=main_menu(ctx.is_admin(user.tg_id, user)),
    ):
        await safe_send(
            bot,
            user.tg_id,
            "📌 <b>خطوة أخيرة (اختيارية):</b> اختر المواد المسجل بها هذا الفصل، "
            "لتظهر لك مباشرة وتصلك إشعاراتها فقط.",
            reply_markup=markup([[btn("📌 اختر موادك", MyCB(a="edit"))]]),
        )
        if (kb := feed.join_markup(ctx)) is not None:
            await safe_send(bot, user.tg_id, "📢 تصل كل إعلانات الكلية أيضاً على غروب الإعلانات العامة:",
                            reply_markup=kb)


async def reject_user(bot: Bot, user: User, reason: str | None, admin_id: int = 0) -> None:
    log.info("admin %s rejected %s (%s): %s", admin_id, user.tg_id, user.university_id, reason)
    user.status = REJECTED
    user.reject_reason = reason
    await safe_send(bot, user.tg_id, texts.rejected_message(html.escape(reason) if reason else None))
