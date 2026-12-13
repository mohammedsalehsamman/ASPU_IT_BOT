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


class IsTeacher(Filter):
    """كادر يرفع المحتوى ويراسل الطلاب (دكتور أو معيد). يمرر السجل باسم staff."""

    async def __call__(self, event: TelegramObject, session: AsyncSession) -> bool | dict[str, Any]:
        from bot.db.models import Staff
        from bot.services.roles import has_perm

        user = getattr(event, "from_user", None)
        if user is None:
            return False
        staff = await session.get(Staff, user.id)
        if staff is None or not has_perm(staff.role, "material.upload"):
            return False
        return {"staff": staff}


class RelayReply(Filter):
    """رد على رسالة مراسلة بين طالب وكادر (في الاتجاهين)."""

    async def __call__(self, message: Message, session: AsyncSession) -> bool | dict[str, Any]:
        from bot.db.models import RelayLink

        reply = message.reply_to_message
        if reply is None:
            return False
        link = await session.get(RelayLink, (message.chat.id, reply.message_id))
        return {"relay": link} if link else False
