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
    from apscheduler.schedulers.base import BaseScheduler

    from bot.services.activity import ActivityBuffer
    from bot.services.delivery import Delivery
    from bot.services.groups import GroupCreator


DEFAULT_REAPPLY_COOLDOWN = 30  # دقيقة
DEFAULT_EXAM_REMINDER_HOUR = 20  # مساء اليوم السابق للامتحان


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
    scheduler: BaseScheduler | None = None
    bot_username: str = ""
    # منشئ غروبات المواد (حساب Telethon). None = غير مفعّل
    group_creator: GroupCreator | None = None
    provisioning: bool = False
    background_tasks: set = field(default_factory=set)
    # عدادات تتصفر مع كل تقرير أسبوعي: download_failed, muted, errors
    stats: Counter = field(default_factory=Counter)

    def is_admin(self, user_id: int, db_user: User | None = None) -> bool:
        return user_id in self.config.admins or bool(db_user and db_user.is_admin)

    @property
    def admin_group_id(self) -> int | None:
        return self.settings.get_int("admin_group_id") or self.config.admin_group_id

    @property
    def dean_group_id(self) -> int | None:
        return self.settings.get_int("dean_group_id") or self.config.dean_group_id

    @property
    def announce_channel_id(self) -> int | None:
        return self.settings.get_int("announce_channel_id")

    @property
    def announce_group_id(self) -> int | None:
        """غروب الإعلانات العامة (انظر services/feed.py)."""
        return self.settings.get_int("announce_group_id")

    @property
    def announce_group_link(self) -> str:
        return self.settings.get("announce_group_link")

    @property
    def backup_channel_id(self) -> int | None:
        return self.settings.get_int("backup_channel_id")

    @property
    def faculty_name(self) -> str:
        return self.settings.get("faculty_name") or "كلية الهندسة المعلوماتية"

    @property
    def storage_channel_id(self) -> int | None:
        return self.settings.get_int("storage_channel_id") or self.config.storage_channel_id

    # ----- المواعيد: من الإعدادات، وإلا من .env -----

    @property
    def sync_interval_hours(self) -> int:
        return self.settings.get_int("sync_interval_hours") or self.config.sync_interval_hours

    @property
    def backup_hour(self) -> int:
        value = self.settings.get_int("backup_hour")
        return self.config.backup_hour if value is None else value

    @property
    def weekly_report_day(self) -> str:
        return self.settings.get("weekly_report_day") or self.config.weekly_report_day

    @property
    def weekly_report_hour(self) -> int:
        value = self.settings.get_int("weekly_report_hour")
        return self.config.weekly_report_hour if value is None else value

    @property
    def exam_reminder_hour(self) -> int:
        value = self.settings.get_int("exam_reminder_hour")
        return DEFAULT_EXAM_REMINDER_HOUR if value is None else value

    @property
    def reapply_cooldown_minutes(self) -> int:
        value = self.settings.get_int("reapply_cooldown_min")
        return DEFAULT_REAPPLY_COOLDOWN if value is None else value

    def spawn(self, coro) -> None:
        """تشغيل مهمة بالخلفية مع الاحتفاظ بمرجع لها."""
        import asyncio

        task = asyncio.create_task(coro)
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)

