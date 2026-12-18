"""المهام الدورية: المزامنة والنسخ الاحتياطي."""

from __future__ import annotations

import asyncio
import html
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import FSInputFile
from sqlalchemy import select

from bot.context import AppContext
from bot.db.models import File
from bot.drive.sync import SyncReport
from bot.services.notify import notify_new_files, send_to_admins

log = logging.getLogger(__name__)

KEEP_BACKUPS = 7


async def run_sync(bot: Bot, ctx: AppContext, report_chat_id: int | None = None) -> SyncReport | None:
    """تشغيل المزامنة. report_chat_id = إرسال التقرير لهذه المحادثة دائماً (مزامنة يدوية)."""
    if ctx.sync.lock.locked():
        return None
    log.info("sync started")
    report = await ctx.sync.run()
    log.info("sync finished: %s new, %s updated, %s removed, %s errors",
             len(report.new_file_ids), report.updated, report.removed, len(report.errors))
    summary = report.summary()
    if not report.fatal:
        summary += await empty_files_note(ctx)
    await ctx.settings.set("last_sync_report", summary)
    await ctx.settings.set("last_sync_at", datetime.now().strftime("%Y-%m-%d %H:%M"))

    notified = 0
    if report.new_file_ids and not report.initial:
        notified = await notify_new_files(bot, ctx, report.new_file_ids)
    if notified:
        summary += f"\n📣 أُرسل إشعار لـ {notified} طالب."

    # تسخين تلقائي: الملفات الجديدة/المعدلة تُرفع لقناة التخزين لتصل للطلاب فوراً
    channel = ctx.storage_channel_id
    if channel and (report.new_file_ids or report.updated) and not ctx.delivery.warming:
        summary += "\n🔥 بدأ رفع الملفات الجديدة لقناة التخزين بالخلفية."

        async def quiet(text: str) -> None:
            log.info("auto-warm: %s", text)

        ctx.spawn(ctx.delivery.warm_cache(bot, channel, quiet))

    if report_chat_id:
        try:
            await bot.send_message(report_chat_id, summary)
        except (TelegramBadRequest, TelegramForbiddenError):
            pass
    elif report.has_changes or report.errors:
        await send_to_admins(bot, ctx, summary)
    return report


async def empty_files_note(ctx: AppContext, shown: int = 5) -> str:
    """ملفات حجمها 0 على Drive: تيليغرام يرفضها، فننبّه الإدارة لاستبدالها أو حذفها."""
    async with ctx.session_maker() as s:
        names = (await s.scalars(
            select(File.name).where(File.size == 0, File.removed.is_(False)).order_by(File.name)
        )).all()
    if not names:
        return ""
    lines = [f"\n⚠️ ملفات فارغة على Drive (لا تصل للطلاب): {len(names)}"]
    lines += [f"• {html.escape(n)}" for n in names[:shown]]
    if len(names) > shown:
        lines.append(f"… و{len(names) - shown} أخرى")
    return "\n".join(lines)


class BackupCorrupt(Exception):
    """النسخة الاحتياطية لم تجتز فحص السلامة."""


def check_backup(path: Path) -> None:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = con.execute("PRAGMA integrity_check").fetchone()
    finally:
        con.close()
    if not result or result[0] != "ok":
        raise BackupCorrupt(str(result[0] if result else "no result"))


def make_backup(db_path: str) -> Path:
    src_path = Path(db_path)
    backup_dir = src_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst_path = backup_dir / f"bot-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    for old in sorted(backup_dir.glob("bot-*.db"))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    check_backup(dst_path)
    return dst_path


async def send_backup(bot: Bot, ctx: AppContext, chat_ids: list[int] | None = None) -> None:
    """chat_ids = طلب يدوي لهذه المحادثات فقط. بدونها: الأدمن وقناة النسخ الاحتياطية (إن ضُبطت)."""
    try:
        path = await asyncio.to_thread(make_backup, ctx.config.database_path)
    except BackupCorrupt as e:
        log.error("backup failed integrity check: %s", e)
        await send_to_admins(bot, ctx, f"⚠️ <b>فشل فحص سلامة النسخة الاحتياطية</b>\n<code>{html.escape(str(e))[:300]}</code>\n"
                             "لم تُرسل النسخة. راجع قاعدة البيانات على السيرفر.")
        return
    caption = f"💾 نسخة احتياطية لقاعدة البيانات\n🕒 {datetime.now():%Y-%m-%d %H:%M}"
    targets = list(chat_ids or sorted(ctx.config.admins))
    if chat_ids is None and ctx.backup_channel_id:
        targets.append(ctx.backup_channel_id)
    for chat_id in targets:
        try:
            await bot.send_document(chat_id, FSInputFile(path), caption=caption)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            log.warning("backup send failed to %s: %s", chat_id, e)
