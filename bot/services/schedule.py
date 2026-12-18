"""جدولة المهام الدورية بقيم قابلة للتعديل من لوحة الإدارة."""

from __future__ import annotations

import logging

from aiogram import Bot
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from bot.context import AppContext
from bot.services.academic import send_calendar_reminders
from bot.services.coursework import send_assignment_reminders
from bot.services.exams import send_exam_reminders
from bot.services.groups import reconcile
from bot.services.jobs import run_sync, send_backup
from bot.services.moderation import (
    NIGHT_END_HOUR,
    NIGHT_START_HOUR,
    night_close,
    night_open,
)
from bot.services.reports import send_weekly_report
from bot.services.timetable import MORNING_HOUR, MORNING_MINUTE, send_morning
from bot.texts import WEEKDAYS

log = logging.getLogger(__name__)

__all__ = ["WEEKDAYS", "add_jobs", "apply_schedule"]


def _triggers(ctx: AppContext) -> dict:
    tz = ctx.config.timezone
    return {
        "sync": IntervalTrigger(hours=ctx.sync_interval_hours, timezone=tz),
        "backup": CronTrigger(hour=ctx.backup_hour, minute=0, timezone=tz),
        "weekly": CronTrigger(
            day_of_week=ctx.weekly_report_day, hour=ctx.weekly_report_hour, minute=0, timezone=tz
        ),
        "exam_reminder": CronTrigger(hour=ctx.exam_reminder_hour, minute=0, timezone=tz),
        "calendar_reminder": CronTrigger(hour=ctx.exam_reminder_hour, minute=5, timezone=tz),
        # يطرد من غروبات المواد من لم يعد مسموحاً له (بعد النسخة الاحتياطية بساعة)
        "night_close": CronTrigger(hour=NIGHT_START_HOUR, minute=0, timezone=tz),
        "night_open": CronTrigger(hour=NIGHT_END_HOUR, minute=0, timezone=tz),
        "hw_reminder": IntervalTrigger(minutes=30, timezone=tz),
        "morning": CronTrigger(hour=MORNING_HOUR, minute=MORNING_MINUTE, timezone=tz),
        "group_reconcile": CronTrigger(hour=(ctx.backup_hour + 1) % 24, minute=0, timezone=tz),
    }


def add_jobs(scheduler: BaseScheduler, bot: Bot, ctx: AppContext) -> None:
    funcs = {
        "sync": run_sync,
        "backup": send_backup,
        "weekly": send_weekly_report,
        "exam_reminder": send_exam_reminders,
        "calendar_reminder": send_calendar_reminders,
        "night_close": night_close,
        "night_open": night_open,
        "hw_reminder": send_assignment_reminders,
        "morning": send_morning,
        "group_reconcile": reconcile,
    }
    for job_id, trigger in _triggers(ctx).items():
        scheduler.add_job(
            funcs[job_id], trigger, args=[bot, ctx], id=job_id, max_instances=1, coalesce=True,
            replace_existing=True,
        )
    ctx.scheduler = scheduler


def apply_schedule(ctx: AppContext) -> None:
    """إعادة ضبط مواعيد المهام فوراً بعد تغييرها من الإعدادات."""
    if ctx.scheduler is None:
        return
    for job_id, trigger in _triggers(ctx).items():
        if ctx.scheduler.get_job(job_id) is not None:
            ctx.scheduler.reschedule_job(job_id, trigger=trigger)
    log.info(
        "schedule updated: sync every %sh, backup at %s, weekly %s %s",
        ctx.sync_interval_hours, ctx.backup_hour, ctx.weekly_report_day, ctx.weekly_report_hour,
    )
