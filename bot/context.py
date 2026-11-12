from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.config import Config
from bot.db.models import User
from bot.drive.client import DriveClient
from bot.drive.sync import SyncService
from bot.services.settings import AppSettings

if TYPE_CHECKING:
    from bot.services.activity import ActivityBuffer
    from bot.services.delivery import Delivery


@dataclass
class AppContext:
    """كل الخدمات المشتركة. تصل للـ handlers كمعامل اسمه ctx."""

    config: Config
    settings: AppSettings
    session_maker: async_sessionmaker
    drive: DriveClient
    sync: SyncService
    delivery: Delivery = None  # type: ignore[assignment]
    activity: ActivityBuffer = None  # type: ignore[assignment]
    bot_username: str = ""
    background_tasks: set = field(default_factory=set)
    # عدادات تتصفر مع كل تقرير أسبوعي: download_failed, muted, errors
    stats: Counter = field(default_factory=Counter)

    def is_admin(self, user_id: int, db_user: User | None = None) -> bool:
        return user_id in self.config.admins or bool(db_user and db_user.is_admin)

    @property
    def admin_group_id(self) -> int | None:
        return self.settings.get_int("admin_group_id") or self.config.admin_group_id

    @property
    def storage_channel_id(self) -> int | None:
        return self.settings.get_int("storage_channel_id") or self.config.storage_channel_id

    def spawn(self, coro) -> None:
        """تشغيل مهمة بالخلفية مع الاحتفاظ بمرجع لها."""
        import asyncio

        task = asyncio.create_task(coro)
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

