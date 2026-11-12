"""التحكم بسرعة الإرسال حتى لا يتجاوز البوت حدود تيليغرام.

- RetryAfterMiddleware: على كل الطلبات. إذا طلب تيليغرام التمهّل (429) ننتظر ونعيد تلقائياً.
- bulk_limiter: للإرسال الجماعي فقط (الإذاعة، إشعارات الملفات، تسخين الكاش) بحد ~25 رسالة/ثانية،
  لأن حد تيليغرام (~30/ثانية) يخص الإرسال الجماعي. الردود على ضغطات الطلاب لا تُبطَّأ.
"""

from __future__ import annotations

import asyncio
import logging
import time

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import Response, TelegramMethod
from aiogram.methods.base import TelegramType

log = logging.getLogger(__name__)


class TokenBucket:
    def __init__(self, rate: float, capacity: float) -> None:
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


# مشترك بين كل الإرسال الجماعي
bulk_limiter = TokenBucket(rate=25.0, capacity=25.0)


class RetryAfterMiddleware(BaseRequestMiddleware):
    def __init__(self, max_retries: int = 2) -> None:
        self.max_retries = max_retries

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType[TelegramType],
        bot,
        method: TelegramMethod[TelegramType],
    ) -> Response[TelegramType]:
        for attempt in range(self.max_retries + 1):
            try:
                return await make_request(bot, method)
            except TelegramRetryAfter as e:
                if attempt >= self.max_retries or e.retry_after > 60:
                    raise
                log.warning("flood control on %s: sleeping %ss", type(method).__name__, e.retry_after)
                await asyncio.sleep(e.retry_after + 0.5)
        raise RuntimeError("unreachable")
