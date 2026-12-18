"""إعدادات قابلة للتعديل من لوحة الإدارة، محفوظة في قاعدة البيانات مع نسخة في الذاكرة."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.db.models import Setting

DEFAULTS: dict[str, str] = {
    "registration_open": "1",
    "protect_content": "0",
    "maintenance": "0",
    "daily_file_limit": "300",
    "admin_group_id": "",
    "storage_channel_id": "",
    "dean_group_id": "",
    "announce_channel_id": "",
    "announce_group_id": "",
    "announce_group_link": "",
    "backup_channel_id": "",
    "faculty_name": "",
    "last_sync_report": "لم تتم أي مزامنة بعد.",
    "last_sync_at": "",
    # التحقق بقائمة الطلاب: الطالب الموجود بالقائمة يُقبل تلقائياً
    "roster_mode": "0",
    "roster_updated_at": "",
    # المواعيد: الفارغ = القيمة من .env
    "sync_interval_hours": "",
    "backup_hour": "",
    "weekly_report_day": "",
    "weekly_report_hour": "",
    "reapply_cooldown_min": "",
    "exam_reminder_hour": "",
    # مساهمات الطلاب
    "contributions_open": "1",
    # حماية غروبات المواد
    "group_anti_link": "1",
    "group_anti_forward": "0",
    "group_night_mode": "0",
    "group_on_subscribe": "0",
    "group_banned_words": "",
}


class AppSettings:
    def __init__(self, session_maker: async_sessionmaker) -> None:
        self._sm = session_maker
        self._values: dict[str, str] = dict(DEFAULTS)

    async def load(self) -> None:
        async with self._sm() as s:
            for row in (await s.scalars(select(Setting))).all():
                self._values[row.key] = row.value

    def get(self, key: str) -> str:
        return self._values.get(key, DEFAULTS.get(key, ""))

    def get_bool(self, key: str) -> bool:
        return self.get(key) == "1"

    def get_int(self, key: str) -> int | None:
        value = self.get(key)
        try:
            return int(value) if value else None
        except ValueError:
            return None

    async def set(self, key: str, value: str | bool | int | None) -> None:
        if isinstance(value, bool):
            value = "1" if value else "0"
        value = "" if value is None else str(value)
        self._values[key] = value
        async with self._sm() as s:
            row = await s.get(Setting, key)
            if row is None:
                s.add(Setting(key=key, value=value))
            else:
                row.value = value
            await s.commit()

    async def toggle(self, key: str) -> bool:
        new = not self.get_bool(key)
        await self.set(key, new)
        return new
