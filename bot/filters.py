from __future__ import annotations

from typing import Any

from aiogram.filters import Filter
from aiogram.types import Message, TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import APPROVED, SupportLink, User


class IsApproved(Filter):
    async def __call__(
        self, event: TelegramObject, db_user: User | None = None, is_admin: bool = False
    ) -> bool:
        return is_admin or (db_user is not None and db_user.status == APPROVED)


class IsAdmin(Filter):
    async def __call__(self, event: TelegramObject, is_admin: bool = False) -> bool:
        return is_admin


class SupportReply(Filter):
    """رد الأدمن على رسالة دعم وصلت من طالب."""

    async def __call__(self, message: Message, session: AsyncSession) -> bool | dict[str, Any]:
        reply = message.reply_to_message
        if reply is None:
            return False
        link = await session.get(SupportLink, (message.chat.id, reply.message_id))
        if link is None:
            return False
        return {"support_user_id": link.user_id}
