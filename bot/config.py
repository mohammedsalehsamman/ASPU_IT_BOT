from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ROOT_FOLDER = "1yHSrgiBMkLAdM1DN3aY0gzDiyxVa-OYU"


class Config(BaseSettings):
    """إعدادات البوت، تُقرأ من ملف .env أو من متغيرات البيئة."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    bot_token: str = ""
    # أرقام حسابات الأدمن على تيليغرام مفصولة بفواصل: 123,456
    admin_ids: str = ""
    drive_api_key: str = ""
    drive_root_folder_id: str = DEFAULT_ROOT_FOLDER

    # اختياريان: يمكن ضبطهما أيضاً من داخل البوت
    admin_group_id: int | None = None
    storage_channel_id: int | None = None
    dean_group_id: int | None = None

    # حساب مساعد (Telethon) ينشئ مجموعات المواد. بدونه يعمل البوت بالربط اليدوي فقط
    tg_api_id: int | None = None
    tg_api_hash: str = ""
    tg_userbot_session: str = ""

    database_path: str = "data/bot.db"
    subjects_map_path: str = "data/subjects_map.yaml"
    log_path: str = "data/bot.log"

    sync_interval_hours: int = 6
    backup_hour: int = 3
    # التقرير الأسبوعي: اليوم (mon..sun) والساعة
    weekly_report_day: str = "sat"
    weekly_report_hour: int = 9
    timezone: str = "Asia/Damascus"
    log_level: str = "INFO"

    @property
    def admins(self) -> set[int]:
        result: set[int] = set()
        for part in self.admin_ids.replace(" ", "").split(","):
            if part.lstrip("-").isdigit():
                result.add(int(part))
        return result
