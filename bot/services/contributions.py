"""مساهمات الطلاب: نصوص العرض وإرسال المساهمة للمراجعة."""

from __future__ import annotations

import html
import io
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.callbacks import CtbCB
from bot.context import AppContext
from bot.db.models import PENDING, Contribution, Subject, User
from bot.keyboards import btn, markup
from bot.services.notify import admin_targets
from bot.utils import pdfscan
from bot.utils.pdfscan import ScanResult
from bot.utils.tg import user_link

log = logging.getLogger(__name__)

MAX_PENDING_PER_USER = 3
MAX_SIZE_MB = 10
MAX_SIZE = MAX_SIZE_MB * 1024 * 1024
PDF_MIME = "application/pdf"


def is_allowed_file(file_name: str | None, mime: str | None) -> bool:
    """PDF فقط: الامتداد .pdf، ونوع الملف (إن أرسله تيليغرام) PDF."""
    return (file_name or "").lower().endswith(".pdf") and (not mime or mime == PDF_MIME)


async def inspect_pdf(bot: Bot, file_id: str) -> ScanResult:
    """ينزّل الملف (أقل من 10MB) ويفحصه في عملية منفصلة. أي فشل = رفض."""
    try:
        buf = await bot.download(file_id, destination=io.BytesIO())
    except Exception as e:  # noqa: BLE001 - شبكة أو ملف غير متاح
        log.warning("cannot download contribution %s for scanning: %s", file_id, e)
        return ScanResult(False, pdfscan.ERROR)
    data = buf.getvalue()
    if len(data) >= MAX_SIZE:
        return ScanResult(False, pdfscan.ERROR, detail="too large")
    return await pdfscan.scan_isolated(data)


def scan_line(pages: int | None, links: int | None) -> str:
    """سطر الفحص في رسالة المراجعة. None = مساهمة قديمة معروضة من اللوحة."""
    if pages is None:
        return "🛡 الفحص الأمني: فُحصت عند الرفع"
    line = f"🛡 الفحص الأمني: سليم • 📄 {pages} صفحة • 🔗 {links or 0} رابط"
    if links:
        line += "\n⚠️ انتبه للروابط قبل النشر"
    return line


def short_name(full_name: str | None) -> str:
    """الاسم الأول + اسم العائلة."""
    parts = (full_name or "").split()
    if len(parts) >= 2:
        return f"{parts[0]} {parts[-1]}"
    return parts[0] if parts else "طالب"


def uploader_label(c: Contribution, user: User | None) -> str:
    return short_name(user.full_name if user else None) if c.show_name else "طالب"


def student_caption(c: Contribution, subject: Subject | None, user: User | None) -> str:
    subject_title = html.escape(subject.title) if subject else ""
    return (
        f"📄 <b>{html.escape(c.title)}</b>\n\n"
        f"📚 {subject_title} • 👥 مساهمة من: {html.escape(uploader_label(c, user))}"
    )


def review_caption(
    c: Contribution, subject: Subject | None, user: User | None,
    pages: int | None = None, links: int | None = None,
) -> str:
    name = user.full_name if user else "—"
    return (
        "📤 <b>مساهمة جديدة للمراجعة</b>\n\n"
        f"📄 العنوان: <b>{html.escape(c.title)}</b>\n"
        f"📚 المادة: {html.escape(subject.title) if subject else '—'}\n"
        f"👤 الطالب: {html.escape(name)}\n"
        f"💬 الحساب: {user_link(c.user_id, name, user.username if user else None)}\n"
        f"🏷 العرض للطلاب: {'باسمه' if c.show_name else 'بدون اسم'}\n"
        f"{scan_line(pages, links)}"
    )


def review_keyboard(contribution_id: int) -> InlineKeyboardMarkup:
    return markup(
        [[btn("✅ نشر", CtbCB(a="ok", id=contribution_id)), btn("❌ رفض", CtbCB(a="no", id=contribution_id))]]
    )


async def pending_count(s: AsyncSession, user_id: int | None = None) -> int:
    q = select(func.count()).where(Contribution.status == PENDING)
    if user_id is not None:
        q = q.where(Contribution.user_id == user_id)
    return await s.scalar(q) or 0


async def send_for_review(
    bot: Bot, ctx: AppContext, c: Contribution, subject: Subject | None, user: User | None,
    chat_ids: list[int] | None = None, pages: int | None = None, links: int | None = None,
) -> None:
    caption = review_caption(c, subject, user, pages, links)
    for chat_id in chat_ids or admin_targets(ctx):
        try:
            await bot.send_document(chat_id, c.tg_file_id, caption=caption, reply_markup=review_keyboard(c.id))
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("cannot send contribution %s to %s: %s", c.id, chat_id, e)
