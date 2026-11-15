"""حماية من الضغط المتكرر والسكربتات (anti-flood).

- أقل من `rate` ثانية بين حدثين ← يُتجاهل الحدث.
- أكثر من `burst` حدث خلال `window` ثانية ← كتم صامت لمدة `mute_seconds` مع تنبيه للأدمن.
- رسالة أطول من `max_text` حرف ← تُرفض.
الأدمن مستثنى من كل ذلك.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, InlineQuery, Message, TelegramObject

from bot import texts

log = logging.getLogger("security")


class ThrottleMiddleware(BaseMiddleware):
    def __init__(
        self,
        rate: float = 0.4,
        burst: int = 25,
        window: float = 10.0,
        mute_seconds: float = 300.0,
        max_text: int = 1000,
    ) -> None:
        self.rate = rate
        self.burst = burst
        self.window = window
        self.mute_seconds = mute_seconds
        self.max_text = max_text
        self._last: dict[int, float] = {}
        self._history: dict[int, deque[float]] = {}
        self._muted_until: dict[int, float] = {}

    def is_muted(self, user_id: int) -> bool:
        return self._muted_until.get(user_id, 0.0) > time.monotonic()

    async def _on_mute(self, user_id: int, data: dict[str, Any]) -> None:
        log.warning("user %s muted for flooding", user_id)
        ctx = data.get("ctx")
        bot = data.get("bot")
        if ctx is None:
            return
        ctx.stats["muted"] += 1
        if bot is None:
            return
        from bot.services.notify import send_to_admins

        await send_to_admins(
            bot,
            ctx,
            f"🛡 <b>نشاط مشبوه</b>\nالحساب <code>{user_id}</code> أرسل أكثر من {self.burst} طلب خلال "
            f"{self.window:.0f} ثوانٍ، فتم كتمه {self.mute_seconds / 60:.0f} دقائق تلقائياً.\n"
            "إذا تكرر يمكنك حظره من 👥 الطلاب.",
        )

    def _cleanup(self, now: float) -> None:
        if len(self._last) > 20000:
            cutoff = now - 60
            self._last = {k: v for k, v in self._last.items() if v > cutoff}
            self._history = {k: v for k, v in self._history.items() if v and v[-1] > cutoff}
            self._muted_until = {k: v for k, v in self._muted_until.items() if v > now}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or data.get("is_admin"):
            return await handler(event, data)
        now = time.monotonic()
        uid = user.id

        if self._muted_until.get(uid, 0.0) > now:
            if isinstance(event, CallbackQuery):
                await event.answer()
            return None

        history = self._history.setdefault(uid, deque())
        history.append(now)
        while history and now - history[0] > self.window:
            history.popleft()
        if len(history) > self.burst:
            self._muted_until[uid] = now + self.mute_seconds
            history.clear()
            await self._on_mute(uid, data)
            return None

        # البحث المضمّن يرسل استعلاماً مع كل حرف: يُحسب في حد الإغراق فقط، لا في الفاصل الزمني
        if isinstance(event, InlineQuery):
            return await handler(event, data)

        if isinstance(event, Message):
            content = event.text or event.caption or ""
            if len(content) > self.max_text:
                await event.answer(texts.TOO_LONG)
                return None
            # الألبومات تصل كعدة رسائل متتالية
            if event.media_group_id:
                return await handler(event, data)

        if now - self._last.get(uid, 0.0) < self.rate:
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ مهلاً…")
            return None
        self._last[uid] = now
        self._cleanup(now)
        return await handler(event, data)
