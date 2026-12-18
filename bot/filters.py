from __future__ import annotations

from typing import Any

from aiogram.filters import Filter
from aiogram.types import CallbackQuery, Message, TelegramObject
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


class CanManage(Filter):
    """الأدمن، أو العميد ونائبه ورئيس الدائرة (صلاحية staff.manage): لوحة العمادة وإدارة الكادر والتقويم.

    الراوتر الذي يحمله يأتي قبل راوترات الطلاب، فيمر به كل حدث. لذلك يُستبعد أولاً
    بلا قاعدة بيانات ما لا يخص الراوتر: ضغطة ببادئة أخرى، أو رسالة ليست أمره ولا أحد أزراره
    وصاحبها خارج أي حالة FSM. ما تبقى يُفحص فعلياً، فكل handlers الراوتر تبقى محمية."""

    def __init__(self, *prefixes: str, commands: tuple[str, ...] = (), texts: tuple[str, ...] = ()) -> None:
        self.prefixes = tuple(f"{p}:" for p in prefixes)
        self.commands = commands
        self.texts = frozenset(texts)

    def _concerns(self, event: TelegramObject, raw_state: str | None) -> bool:
        if isinstance(event, CallbackQuery):
            return not self.prefixes or (event.data or "").startswith(self.prefixes)
        if raw_state is not None:
            return True
        text = (getattr(event, "text", None) or "").strip()
        if text in self.texts:
            return True
        if not text.startswith("/"):
            return False
        return text.split(maxsplit=1)[0][1:].split("@")[0].lower() in self.commands

    async def __call__(
        self,
        event: TelegramObject,
        session: AsyncSession,
        is_admin: bool = False,
        raw_state: str | None = None,
    ) -> bool:
        if not self._concerns(event, raw_state):
            return False
        if is_admin:
            return True
        from bot.db.models import Staff
        from bot.services.roles import has_perm

        user = getattr(event, "from_user", None)
        if user is None:
            return False
        staff = await session.get(Staff, user.id)
        return staff is not None and has_perm(staff.role, "staff.manage")
