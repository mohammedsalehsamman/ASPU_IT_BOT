"""تنبيه انقطاع الاتصال بتيليغرام.

أثناء الانقطاع لا يستطيع البوت إرسال أي شيء، لذلك نراقب سجل aiogram: أول «Failed to fetch updates»
يسجّل بداية الانقطاع، و«Connection established» يعني عودته. إذا طال الانقطاع أكثر من الحد
نرسل للأدمن تنبيهاً واحداً بعد عودة الاتصال، فيه وقت البداية والنهاية والمدة.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from aiogram import Bot

from bot.context import AppContext
from bot.services.notify import send_to_admins

log = logging.getLogger(__name__)

OUTAGE_ALERT_SECONDS = 10 * 60

FAILED_PREFIX = "Failed to fetch updates"
RESTORED_PREFIX = "Connection established"

Notify = Callable[[datetime, datetime, float], Awaitable[None]]


def duration_label(seconds: float) -> str:
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} ساعة و{minutes} دقيقة"
    return f"{minutes} دقيقة"


class OutageWatcher(logging.Handler):
    """يُركّب على logger «aiogram.dispatcher». clock وnow قابلان للاستبدال في الاختبارات."""

    def __init__(
        self,
        notify: Notify,
        threshold: float = OUTAGE_ALERT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        super().__init__(level=logging.INFO)
        self.notify = notify
        self.threshold = threshold
        self.clock = clock
        self.now = now
        self.down_since: float | None = None
        self.down_wall: datetime | None = None
        self._tasks: set[asyncio.Task] = set()

    def emit(self, record: logging.LogRecord) -> None:
        msg = str(record.msg)
        if msg.startswith(FAILED_PREFIX):
            if self.down_since is None:
                self.down_since = self.clock()
                self.down_wall = self.now()
            return
        if msg.startswith(RESTORED_PREFIX) and self.down_since is not None:
            duration = self.clock() - self.down_since
            started = self.down_wall or self.now()
            self.down_since = self.down_wall = None
            if duration < self.threshold:
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            task = loop.create_task(self._safe_notify(started, self.now(), duration))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _safe_notify(self, started: datetime, ended: datetime, duration: float) -> None:
        try:
            await self.notify(started, ended, duration)
        except Exception:  # تنبيه فاشل يجب ألا يُسقط البوت
            log.exception("outage notification failed")


def outage_text(started: datetime, ended: datetime, duration: float) -> str:
    return (
        "⚠️ <b>انقطع اتصال البوت بتيليغرام</b>\n\n"
        f"🕒 من {started:%Y-%m-%d %H:%M} إلى {ended:%H:%M}\n"
        f"⏱ المدة: {duration_label(duration)}\n\n"
        "عاد الاتصال الآن. الرسائل التي أرسلها الطلاب أثناء الانقطاع تُعالج تلقائياً، "
        "والانقطاع غالباً من جهة تيليغرام أو شبكة السيرفر."
    )


def install(bot: Bot, ctx: AppContext) -> OutageWatcher:
    async def notify(started: datetime, ended: datetime, duration: float) -> None:
        log.warning("telegram outage %s -> %s (%.0fs)", started, ended, duration)
        await send_to_admins(bot, ctx, outage_text(started, ended, duration))

    watcher = OutageWatcher(notify)
    logging.getLogger("aiogram.dispatcher").addHandler(watcher)
    return watcher
