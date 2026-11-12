"""حماية من الضغط المتكرر السريع (anti-flood)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject


class ThrottleMiddleware(BaseMiddleware):
    def __init__(self, rate: float = 0.5) -> None:
        self.rate = rate
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or data.get("is_admin"):
            return await handler(event, data)
        # رسائل الألبومات/الملفات المتعددة لا تُحسب
        if isinstance(event, Message) and event.media_group_id:
            return await handler(event, data)
        now = time.monotonic()
        last = self._last.get(user.id, 0.0)
        if now - last < self.rate:
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ مهلاً…")
            return None
        self._last[user.id] = now
        if len(self._last) > 20000:
            cutoff = now - 60
            self._last = {k: v for k, v in self._last.items() if v > cutoff}
        return await handler(event, data)
