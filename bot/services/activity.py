"""تجميع الكتابات المتكررة (سجل التحميل، آخر نشاط) وكتابتها دفعة واحدة كل بضع ثوانٍ.

السبب: SQLite يسمح بكاتب واحد في نفس اللحظة. لو كتبت كل ضغطة مباشرة لتزاحمت الطلبات تحت الضغط.
هكذا تبقى ضغطات الطلاب قراءة فقط، وكاتب واحد بالخلفية يكتب كل شيء بمعاملة واحدة.
حساب الحد اليومي يتم من الذاكرة (ويُحمَّل من قاعدة البيانات عند التشغيل).
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.db.base import utcnow
from bot.db.models import Contribution, DownloadLog, File, User

log = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)


class ActivityBuffer:
    def __init__(self, session_maker: async_sessionmaker, flush_interval: float = 3.0) -> None:
        self.sm = session_maker
        self.flush_interval = flush_interval
        self._downloads: list[tuple[int, int, datetime]] = []
        self._touched: dict[int, datetime] = {}
        self._recent: dict[int, deque[datetime]] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None

    # ---------- التسجيل (من الذاكرة، فوري) ----------

    def record_download(self, user_id: int | None, file_id: int) -> None:
        now = utcnow()
        self._downloads.append((user_id or 0, file_id, now))
        if user_id:
            self._recent.setdefault(user_id, deque()).append(now)

    def record_contribution_download(self, user_id: int | None, contribution_id: int) -> None:
        """مساهمات الطلاب تُسجَّل في نفس سجل التحميل برقم سالب (انظر DownloadLog)."""
        self.record_download(user_id, -contribution_id)

    def touch(self, user_id: int) -> None:
        self._touched[user_id] = utcnow()

    def downloads_last_24h(self, user_id: int) -> int:
        q = self._recent.get(user_id)
        if not q:
            return 0
        cutoff = utcnow() - WINDOW
        while q and q[0] < cutoff:
            q.popleft()
        return len(q)

    # ---------- التحميل والكتابة ----------

    async def load(self) -> None:
        """عند التشغيل: استرجاع تحميلات آخر 24 ساعة حتى لا يتصفّر الحد اليومي بإعادة التشغيل."""
        async with self.sm() as s:
            rows = await s.execute(
                select(DownloadLog.user_id, DownloadLog.ts)
                .where(DownloadLog.ts >= utcnow() - WINDOW)
                .order_by(DownloadLog.ts)
            )
            for uid, ts in rows.all():
                self._recent.setdefault(uid, deque()).append(ts)

    async def flush(self) -> None:
        async with self._lock:
            downloads, self._downloads = self._downloads, []
            touched, self._touched = self._touched, {}
            if not downloads and not touched:
                return
            try:
                async with self.sm() as s:
                    if downloads:
                        s.add_all(
                            [DownloadLog(user_id=u, file_id=f, ts=ts) for u, f, ts in downloads if u]
                        )
                        for file_id, n in Counter(f for _, f, _ in downloads).items():
                            if file_id > 0:
                                stmt = update(File).where(File.id == file_id).values(downloads=File.downloads + n)
                            else:
                                stmt = (
                                    update(Contribution)
                                    .where(Contribution.id == -file_id)
                                    .values(downloads=Contribution.downloads + n)
                                )
                            await s.execute(stmt)
                    for uid, ts in touched.items():
                        await s.execute(update(User).where(User.tg_id == uid).values(last_active=ts))
                    await s.commit()
            except Exception:
                log.exception("activity flush failed; will retry")
                # نعيدها للمحاولة القادمة
                self._downloads = downloads + self._downloads
                for uid, ts in touched.items():
                    self._touched.setdefault(uid, ts)

    def _prune(self) -> None:
        if len(self._recent) < 5000:
            return
        cutoff = utcnow() - WINDOW
        self._recent = {u: q for u, q in self._recent.items() if q and q[-1] >= cutoff}

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_interval)
            await self.flush()
            self._prune()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        await self.flush()
