"""يفتح جلسة قاعدة بيانات لكل تحديث، ويحمّل الطالب، ويطبق وضع الصيانة."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update, User as TgUser

from bot import texts
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import APPROVED, User


class DbMiddleware(BaseMiddleware):
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user: TgUser | None = data.get("event_from_user")
        async with self.ctx.session_maker() as session:
            data["session"] = session
            data["ctx"] = self.ctx
            db_user: User | None = None
            is_admin = False
            if tg_user and not tg_user.is_bot:
                db_user = await session.get(User, tg_user.id)
                is_admin = self.ctx.is_admin(tg_user.id, db_user)
                now = utcnow()
                if is_admin and db_user is None:
                    db_user = User(
                        tg_id=tg_user.id,
                        full_name=tg_user.full_name,
                        username=tg_user.username,
                        status=APPROVED,
                        university_id="admin",
                        year=None,
                    )
                    session.add(db_user)
                if db_user is not None:
                    if db_user.username != tg_user.username:
                        db_user.username = tg_user.username
                    if not db_user.last_active or now - db_user.last_active > timedelta(minutes=5):
                        self.ctx.activity.touch(tg_user.id)  # يُكتب دفعة واحدة بالخلفية
            # commit يُرجع الاتصال لمجمع الاتصالات (ويُبقي db_user محمّلاً لأن expire_on_commit=False)،
            # حتى لا يحجز كل حدث اتصالاً طوال مدته فيتزاحم مع طلبات أخرى تحتاج اتصالاً ثانياً
            await session.commit()
            data["db_user"] = db_user
            data["is_admin"] = is_admin

            if self.ctx.settings.get_bool("maintenance") and not is_admin and isinstance(event, Update):
                if event.message and event.message.chat.type == "private":
                    await event.message.answer(texts.MAINTENANCE)
                    return None
                if event.callback_query:
                    await event.callback_query.answer(texts.MAINTENANCE, show_alert=True)
                    return None
                if event.inline_query:
                    return None

            result = await handler(event, data)
            # لا نكتب شيئاً إذا لم يتغير شيء (أغلب الضغطات قراءة فقط)
            if session.dirty or session.new or session.deleted:
                await session.commit()
            return result
