"""📊 التقرير الأسبوعي للإدارة."""

from __future__ import annotations

import html
from datetime import timedelta

from aiogram import Bot
from sqlalchemy import func, select

from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    ANN_PENDING,
    ANN_PUBLISHED,
    APPROVED,
    PENDING,
    Announcement,
    Complaint,
    CourseGroup,
    CourseMaterial,
    DownloadLog,
    File,
    GroupMember,
    Staff,
    Subject,
    SubjectStaff,
    User,
    UserSubject,
)
from bot.keyboards import short
from bot.services.notify import safe_send, send_to_admins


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
        if ctx.dean_group_id and ctx.dean_group_id != ctx.admin_group_id:
            await safe_send(bot, ctx.dean_group_id, await build_dean_report(ctx))
        ctx.stats.clear()


async def build_dean_report(ctx: AppContext) -> str:
    """تقرير أسبوعي لعمادة الكلية: نشاط الكادر والغروبات والشكاوى، بدون بيانات شخصية للطلاب."""
    since = utcnow() - timedelta(days=7)
    async with ctx.session_maker() as s:
        uploads = dict((await s.execute(
            select(CourseMaterial.uploader_id, func.count()).where(CourseMaterial.created_at >= since)
            .group_by(CourseMaterial.uploader_id)
        )).all())
        teachers = (await s.execute(
            select(Staff.tg_id, Staff.official_name).where(Staff.role.in_(("doctor", "assistant")))
            .order_by(Staff.official_name)
        )).all()
        subjects_total = await s.scalar(select(func.count()).select_from(Subject).where(Subject.removed.is_(False))) or 0
        subjects_staffed = await s.scalar(select(func.count(func.distinct(SubjectStaff.subject_id)))) or 0
        groups_active = await s.scalar(select(func.count()).select_from(CourseGroup).where(CourseGroup.status == "active")) or 0
        members = await s.scalar(select(func.count()).select_from(GroupMember)) or 0
        subscribed = await s.scalar(select(func.count(func.distinct(UserSubject.user_id)))) or 0
        students = await s.scalar(select(func.count()).select_from(User).where(User.status == APPROVED, User.university_id != "staff")) or 0
        open_complaints = await s.scalar(select(func.count()).select_from(Complaint).where(Complaint.status == "open")) or 0
        new_complaints = await s.scalar(select(func.count()).select_from(Complaint).where(Complaint.created_at >= since)) or 0
        pending_ann = await s.scalar(select(func.count()).select_from(Announcement).where(Announcement.status == ANN_PENDING)) or 0
        published_ann = await s.scalar(select(func.count()).select_from(Announcement).where(Announcement.status == ANN_PUBLISHED, Announcement.published_at >= since)) or 0
    lines = [
        f"🏛 <b>تقرير العمادة الأسبوعي</b> — {html.escape(ctx.faculty_name)}",
        "",
        "<b>👨‍🏫 الكادر</b>",
        f"• مواد لها دكتور معيّن: {subjects_staffed} من {subjects_total}",
    ]
    active = [(name, uploads[tid]) for tid, name in teachers if uploads.get(tid)]
    idle = [name for tid, name in teachers if not uploads.get(tid)]
    lines += [f"• ✅ {html.escape(n)}: رفع {c} ملف" for n, c in active]
    if idle:
        lines.append("• لم يرفعوا محتوى هذا الأسبوع: " + "، ".join(html.escape(n) for n in idle))
    lines += [
        "",
        "<b>👥 الطلاب والمجموعات</b>",
        f"• الطلاب المقبولون: {students} (حددوا موادهم: {subscribed})",
        f"• مجموعات المواد الفعّالة: {groups_active} • عضويات: {members}",
        "",
        "<b>📮 الشكاوى والإعلانات</b>",
        f"• شكاوى جديدة: {new_complaints} • مفتوحة بلا رد: {open_complaints}",
        f"• إعلانات رسمية نُشرت: {published_ann} • بانتظار الاعتماد: {pending_ann}",
    ]
    return "\n".join(lines)
