"""آخر محطة: أي رسالة لم يلتقطها معالج آخر."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.db.models import APPROVED, BANNED, PENDING, User
from bot.handlers.common import menu_for

router = Router(name="fallback")


def _status_text(db_user: User | None) -> str:
    if db_user and db_user.status == PENDING:
        return texts.PENDING
    if db_user and db_user.status == BANNED:
        return texts.BANNED
    return texts.NOT_REGISTERED


@router.message(F.chat.type == ChatType.PRIVATE)
async def unknown_message(message: Message, db_user: User | None, is_admin: bool, session: AsyncSession) -> None:
    if is_admin or (db_user and db_user.status == APPROVED):
        await message.answer(
            "🤔 لم أفهم الطلب. اختر من القائمة بالأسفل 👇",
            reply_markup=await menu_for(session, message.from_user.id, is_admin),
        )
        return
    await message.answer(_status_text(db_user))


@router.callback_query()
async def unknown_callback(call: CallbackQuery, db_user: User | None, is_admin: bool) -> None:
    if is_admin or (db_user and db_user.status == APPROVED):
        await call.answer("⚠️ هذا الزر لم يعد متاحاً.", show_alert=True)
        return
    await call.answer(_status_text(db_user), show_alert=True)
