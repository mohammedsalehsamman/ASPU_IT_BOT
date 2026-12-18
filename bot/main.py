"""نقطة تشغيل البوت: python -m bot.main"""

from __future__ import annotations

import asyncio
import html
import logging
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    ErrorEvent,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, select

from bot.config import Config
from bot.context import AppContext
from bot.db.base import init_db, make_engine, make_session_maker
from bot.db.models import DEAN_ROLES, Subject
from bot.drive.client import DriveClient
from bot.drive.sync import SyncService
from bot.handlers import (
    browse,
    contributions,
    coursework,
    dean,
    exams,
    fallback,
    groups,
    inline,
    my_subjects,
    official,
    registration,
    staff,
    staff_menu,
    timetable,
    user_extra,
)
from bot.handlers.admin import build_admin_router
from bot.handlers.admin import staff as admin_staff
from bot.middlewares.db import DbMiddleware
from bot.middlewares.throttle import ThrottleMiddleware
from bot.services import groups as group_service
from bot.services import uptime
from bot.services.activity import ActivityBuffer
from bot.services.delivery import Delivery
from bot.services.jobs import run_sync
from bot.services.ratelimit import RetryAfterMiddleware
from bot.services.schedule import add_jobs
from bot.services.settings import AppSettings

log = logging.getLogger("bot")


def setup_logging(cfg: Config) -> None:
    Path(cfg.log_path).parent.mkdir(parents=True, exist_ok=True)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(cfg.log_path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(cfg.log_level.upper())
    root.addHandler(file_handler)
    root.addHandler(console)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


def register_error_handler(dp: Dispatcher, ctx: AppContext) -> None:
    last_notice = {"t": 0.0}

    @dp.errors()
    async def on_error(event: ErrorEvent, bot: Bot) -> bool:
        log.exception("unhandled error", exc_info=event.exception)
        ctx.stats["errors"] += 1
        if time.monotonic() - last_notice["t"] < 60:
            return True
        last_notice["t"] = time.monotonic()
        tb = "".join(traceback.format_exception(event.exception))[-1500:]
        for admin_id in sorted(ctx.config.admins)[:1]:
            try:
                await bot.send_message(
                    admin_id, f"⚠️ <b>خطأ في البوت</b>\n<pre>{html.escape(tb)}</pre>"
                )
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
        return True


def build_dispatcher(ctx: AppContext, throttle_rate: float | None = 0.4, burst: int = 25) -> Dispatcher:
    """throttle_rate=None يعطّل الحماية من الإغراق (للاختبارات فقط)."""
    dp = Dispatcher(storage=MemoryStorage())
    dp["ctx"] = ctx
    dp.update.outer_middleware(DbMiddleware(ctx))
    if throttle_rate is not None:
        throttle = ThrottleMiddleware(rate=throttle_rate, burst=burst)
        dp.message.outer_middleware(throttle)
        dp.callback_query.outer_middleware(throttle)
        dp.inline_query.outer_middleware(throttle)  # كل استعلام مضمّن = بحث في قاعدة البيانات
    dp.include_routers(
        build_admin_router(),
        admin_staff.manage_router,  # إدارة الكادر: الأدمن والعمادة
        dean.router,
        groups.router,
        groups.admin_router,
        official.router,
        registration.router,
        browse.router,
        my_subjects.router,
        contributions.router,
        exams.router,
        timetable.student_router,
        coursework.manager_router,
        coursework.student_router,
        official.student_router,  # الزر نصي: قبل البحث النصي
        staff.student_router,  # قبل user_extra: ردود المراسلة لا يلتقطها البحث النصي
        staff_menu.router,  # أزرار الدكتور نصوص: قبل البحث النصي (يطابق النص قبل أي استعلام)
        user_extra.router,
        inline.router,
        staff.router,
        timetable.teacher_router,
        coursework.teacher_router,  # متأخر: فلتر الكادر يستعلم قاعدة البيانات
        fallback.router,
    )
    register_error_handler(dp, ctx)
    return dp


async def set_commands(bot: Bot, ctx: AppContext) -> None:
    base = [
        BotCommand(command="start", description="القائمة الرئيسية"),
        BotCommand(command="help", description="المساعدة"),
        BotCommand(command="cancel", description="إلغاء العملية الحالية"),
    ]
    await bot.set_my_commands(base, scope=BotCommandScopeDefault())
    admin_cmds = base + [BotCommand(command="admin", description="لوحة الإدارة")]
    await set_staff_commands(bot, ctx)
    for admin_id in ctx.config.admins:
        try:
            await bot.set_my_commands(admin_cmds, scope=BotCommandScopeChat(chat_id=admin_id))
        except (TelegramBadRequest, TelegramForbiddenError):
            log.info("admin %s has not started the bot yet", admin_id)


async def start_userbot(cfg: Config):
    """الحساب المساعد الذي ينشئ مجموعات المواد. اختياري: بدونه يبقى الربط يدوياً."""
    if not (cfg.tg_api_id and cfg.tg_api_hash and cfg.tg_userbot_session):
        log.info("userbot not configured: course groups must be linked manually")
        return None
    try:
        from bot.userbot.client import TelethonGroupCreator

        creator = TelethonGroupCreator(cfg.tg_api_id, cfg.tg_api_hash, cfg.tg_userbot_session)
        await creator.start()
        return creator
    except Exception:
        log.exception("userbot failed to start: course groups must be linked manually")
        return None


async def set_staff_commands(bot: Bot, ctx: AppContext) -> None:
    """/staff للدكتور والمعيد، و/dean للعميد ونائبه ورئيس الدائرة، في قائمة أوامرهم فقط."""
    from sqlalchemy import select as _select

    from bot.db.models import Staff

    async with ctx.session_maker() as s:
        rows = (await s.execute(_select(Staff.tg_id, Staff.role))).all()
    for staff_id, role in rows:
        await bot_staff_commands(bot, staff_id, role)


STAFF_COMMANDS = {
    "doctor": ("staff", "لوحة الكادر"),
    "assistant": ("staff", "لوحة الكادر"),
    **{role: ("dean", "لوحة العمادة") for role in DEAN_ROLES},
}


async def bot_staff_commands(bot: Bot, chat_id: int, role: str = "doctor") -> None:
    extra = STAFF_COMMANDS.get(role)
    if extra is None:
        return
    cmds = [
        BotCommand(command="start", description="القائمة الرئيسية"),
        BotCommand(command=extra[0], description=extra[1]),
        BotCommand(command="cancel", description="إلغاء العملية الحالية"),
    ]
    try:
        await bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=chat_id))
    except (TelegramBadRequest, TelegramForbiddenError):
        log.info("staff %s has not started the bot yet", chat_id)


async def main() -> None:
    cfg = Config()
    setup_logging(cfg)
    if not cfg.bot_token:
        raise SystemExit("❌ ضع BOT_TOKEN في ملف .env")
    if not cfg.admins:
        raise SystemExit("❌ ضع رقم حسابك في ADMIN_IDS داخل ملف .env")
    if not cfg.drive_api_key:
        raise SystemExit("❌ ضع DRIVE_API_KEY في ملف .env")

    engine = make_engine(cfg.database_path)
    await init_db(engine)
    sm = make_session_maker(engine)
    async with sm() as s:
        await group_service.clear_stale_reservations(s)

    settings = AppSettings(sm)
    await settings.load()
    drive = DriveClient(cfg.drive_api_key)
    sync = SyncService(drive, sm, cfg.drive_root_folder_id, cfg.subjects_map_path)
    ctx = AppContext(config=cfg, settings=settings, session_maker=sm, drive=drive, sync=sync)
    ctx.activity = ActivityBuffer(sm)
    await ctx.activity.load()
    ctx.activity.start()
    ctx.delivery = Delivery(drive, sm, settings, ctx.stats, ctx.activity)

    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(RetryAfterMiddleware())
    me = await bot.get_me()
    ctx.bot_username = me.username or ""
    log.info("bot @%s starting", ctx.bot_username)
    userbot = await start_userbot(cfg)
    ctx.group_creator = userbot

    dp = build_dispatcher(ctx)
    uptime.install(bot, ctx)  # تنبيه الأدمن بعد عودة الاتصال إذا انقطع طويلاً

    scheduler = AsyncIOScheduler(timezone=cfg.timezone)
    add_jobs(scheduler, bot, ctx)
    scheduler.start()

    await set_commands(bot, ctx)

    async with sm() as s:
        has_subjects = await s.scalar(select(func.count()).select_from(Subject))
    if not has_subjects:
        log.info("empty database: running first sync")
        admins = sorted(cfg.admins)
        ctx.spawn(run_sync(bot, ctx, report_chat_id=admins[0] if admins else None))

    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler.shutdown(wait=False)
        if userbot is not None:
            await userbot.stop()
        await ctx.activity.stop()  # كتابة آخر دفعة قبل الإغلاق
        await drive.close()
        await bot.session.close()
        await engine.dispose()


def run() -> None:
    try:
        # uvloop (على لينكس فقط) يضاعف تقريباً سرعة حلقة الأحداث
        import uvloop  # type: ignore[import-not-found]

        runner = uvloop.run
    except ImportError:
        runner = asyncio.run
    try:
        runner(main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
