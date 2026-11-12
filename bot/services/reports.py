"""📊 التقرير الأسبوعي للإدارة."""

from __future__ import annotations

import html
from datetime import timedelta

from aiogram import Bot
from sqlalchemy import func, select

from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import APPROVED, PENDING, DownloadLog, File, Subject, User
from bot.keyboards import short
from bot.services.notify import send_to_admins


async def build_weekly_report(ctx: AppContext) -> str:
    since = utcnow() - timedelta(days=7)
    async with ctx.session_maker() as s:
        new_requests = await s.scalar(select(func.count()).where(User.requested_at >= since))
        approved_week = await s.scalar(
            select(func.count()).where(User.status == APPROVED, User.requested_at >= since)
        )
        pending = await s.scalar(select(func.count()).where(User.status == PENDING))
        total_students = await s.scalar(select(func.count()).where(User.status == APPROVED))
        active = await s.scalar(select(func.count()).where(User.last_active >= since))
        downloads = await s.scalar(select(func.count()).where(DownloadLog.ts >= since))
        top_subjects = (
            await s.execute(
                select(Subject.name, func.count().label("n"))
                .join(File, File.subject_id == Subject.id)
                .join(DownloadLog, DownloadLog.file_id == File.id)
                .where(DownloadLog.ts >= since)
                .group_by(Subject.id)
                .order_by(func.count().desc())
                .limit(5)
            )
        ).all()
        top_files = (
            await s.execute(
                select(File.name, func.count().label("n"))
                .join(DownloadLog, DownloadLog.file_id == File.id)
                .where(DownloadLog.ts >= since)
                .group_by(File.id)
                .order_by(func.count().desc())
                .limit(5)
            )
        ).all()

    lines = [
        "📊 <b>التقرير الأسبوعي</b> (آخر 7 أيام)\n",
        "<b>👥 الطلاب</b>",
        f"• طلبات جديدة: {new_requests or 0} (قُبل منها: {approved_week or 0})",
        f"• طلبات معلقة الآن: {pending or 0}",
        f"• إجمالي المقبولين: {total_students or 0}",
        f"• النشطون هذا الأسبوع: {active or 0}",
        "",
        f"<b>📥 التحميلات:</b> {downloads or 0}",
    ]
    if top_subjects:
        lines.append("\n<b>🏆 أكثر المواد طلباً</b>")
        lines += [f"{i}. {html.escape(short(n, 40))} — {c}" for i, (n, c) in enumerate(top_subjects, 1)]
    if top_files:
        lines.append("\n<b>🔥 أكثر الملفات طلباً</b>")
        lines += [f"{i}. {html.escape(short(n, 40))} — {c}" for i, (n, c) in enumerate(top_files, 1)]
    lines += [
        "",
        "<b>🛡 الأمان والأعطال</b>",
        f"• حسابات كُتمت بسبب نشاط مشبوه: {ctx.stats['muted']}",
        f"• فشل تحميل من Drive: {ctx.stats['download_failed']}",
        f"• أخطاء غير متوقعة: {ctx.stats['errors']}",
        f"• آخر مزامنة: {ctx.settings.get('last_sync_at') or '—'}",
    ]
    return "\n".join(lines)


async def send_weekly_report(bot: Bot, ctx: AppContext, chat_id: int | None = None) -> None:
    text = await build_weekly_report(ctx)
    if chat_id:
        await bot.send_message(chat_id, text)
    else:
        await send_to_admins(bot, ctx, text)
        ctx.stats.clear()
