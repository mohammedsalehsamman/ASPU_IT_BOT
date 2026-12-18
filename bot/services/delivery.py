"""إرسال الملفات للطلاب مع كاش file_id: كل ملف يُنزَّل من Drive مرة واحدة فقط."""

from __future__ import annotations

import asyncio
import html
import logging
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile
from aiogram.utils.chat_action import ChatActionSender
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot import texts
from bot.db.models import Favorite, File, Subject
from bot.drive.client import (
    MAX_UPLOAD_BYTES,
    DriveClient,
    DriveError,
    FileTooLarge,
    drive_view_url,
)
from bot.keyboards import file_actions, markup, url_btn
from bot.services.activity import ActivityBuffer
from bot.services.settings import AppSettings

log = logging.getLogger(__name__)


class Delivery:
    def __init__(
        self,
        drive: DriveClient,
        session_maker: async_sessionmaker,
        settings: AppSettings,
        stats: Counter | None = None,
        activity: ActivityBuffer | None = None,
    ) -> None:
        self.drive = drive
        self.sm = session_maker
        self.settings = settings
        self.stats = stats if stats is not None else Counter()
        self.activity = activity or ActivityBuffer(session_maker)
        self._locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.warming = False
        self._batch_users: set[int] = set()

    # ---------- حدود الطالب ----------

    def remaining_quota(self, user_id: int) -> int | None:
        """كم ملف يستطيع الطالب تحميله خلال آخر 24 ساعة. None = بلا حد."""
        limit = self.settings.get_int("daily_file_limit")
        if not limit:
            return None
        return max(0, limit - self.activity.downloads_last_24h(user_id))

    def start_batch(self, user_id: int) -> bool:
        """«إرسال الكل»: مهمة واحدة فقط لكل طالب في نفس الوقت."""
        if user_id in self._batch_users:
            return False
        self._batch_users.add(user_id)
        return True

    def end_batch(self, user_id: int) -> None:
        self._batch_users.discard(user_id)

    @staticmethod
    def caption(f: File, subject: Subject | None) -> str:
        section = texts.SECTION_LABELS.get(f.section, "")
        subject_title = html.escape(subject.title) if subject else ""
        return f"{html.escape(f.name)}\n\n📚 {subject_title} • {section}"

    async def _upload(self, bot: Bot, chat_id: int, f: File, caption: str, **kwargs):
        data, filename = await self.drive.download(f.drive_id, f.mime, f.name)
        return await bot.send_document(
            chat_id, BufferedInputFile(data, filename=filename), caption=caption, **kwargs
        )

    async def send(
        self,
        bot: Bot,
        chat_id: int,
        file_pk: int,
        *,
        user_id: int | None = None,
        is_admin: bool = False,
        check_quota: bool = True,
    ) -> bool:
        # 1) القراءة من قاعدة البيانات ثم تحرير الاتصال قبل أي اتصال بالشبكة
        async with self.sm() as s:
            f = await s.get(File, file_pk)
            subject = await s.get(Subject, f.subject_id) if f else None
            is_fav = bool(f and user_id and await s.get(Favorite, (user_id, f.id)))
        if (
            f is None
            or f.removed
            or subject is None
            or subject.removed
            or (not is_admin and (f.is_hidden or not subject.is_visible))
        ):
            await bot.send_message(chat_id, texts.FILE_UNAVAILABLE)
            return False
        if check_quota and user_id and not is_admin and self.remaining_quota(user_id) == 0:
            await bot.send_message(chat_id, texts.DAILY_LIMIT.format(limit=self.settings.get_int("daily_file_limit")))
            return False

        kwargs = {
            "reply_markup": file_actions(f.id, is_fav, is_admin, f.is_hidden),
            "protect_content": self.settings.get_bool("protect_content"),
        }
        caption = self.caption(f, subject)
        link_kb = markup([[url_btn("🔗 فتح في Drive", drive_view_url(f.drive_id))]])

        # 2) الإرسال
        sent = await self._send_cached(bot, chat_id, f, caption, kwargs)
        if not sent:
            if f.size == 0:  # تيليغرام يرفض الملفات الفارغة
                await bot.send_message(chat_id, f"{texts.EMPTY_FILE}\n{html.escape(f.name)}", reply_markup=link_kb)
                return False
            if f.size and f.size > MAX_UPLOAD_BYTES:
                await bot.send_message(chat_id, f"{texts.TOO_LARGE}\n{html.escape(f.name)}", reply_markup=link_kb)
                return True
            async with self._locks[f.id]:
                # ربما رفعه طلب آخر أثناء انتظارنا
                async with self.sm() as s:
                    f.tg_file_id = await s.scalar(select(File.tg_file_id).where(File.id == f.id))
                sent = await self._send_cached(bot, chat_id, f, caption, kwargs)
                if not sent:
                    try:
                        async with ChatActionSender.upload_document(bot=bot, chat_id=chat_id):
                            msg = await self._upload(bot, chat_id, f, caption, **kwargs)
                    except FileTooLarge:
                        await bot.send_message(chat_id, f"{texts.TOO_LARGE}\n{html.escape(f.name)}", reply_markup=link_kb)
                        return True
                    except DriveError as e:
                        log.warning("download failed %s: %s", f.drive_id, e)
                        self.stats["download_failed"] += 1
                        await bot.send_message(chat_id, texts.DOWNLOAD_FAILED, reply_markup=link_kb)
                        return False
                    if msg.document:
                        await self._save_file_id(f.id, msg.document.file_id)
                    sent = True

        # 3) التسجيل في الذاكرة (يُكتب دفعة واحدة بالخلفية)
        if sent:
            self.activity.record_download(user_id, f.id)
        return sent

    async def _save_file_id(self, file_id: int, tg_file_id: str | None) -> None:
        async with self.sm() as s:
            await s.execute(update(File).where(File.id == file_id).values(tg_file_id=tg_file_id))
            await s.commit()

    async def _send_cached(self, bot: Bot, chat_id: int, f: File, caption: str, kwargs: dict) -> bool:
        if not f.tg_file_id:
            return False
        try:
            await bot.send_document(chat_id, f.tg_file_id, caption=caption, **kwargs)
            return True
        except TelegramBadRequest as e:
            log.info("cached file_id invalid for %s: %s", f.id, e)
            f.tg_file_id = None
            await self._save_file_id(f.id, None)
            return False

    async def send_many(
        self, bot: Bot, chat_id: int, file_ids: list[int], *, user_id: int, is_admin: bool
    ) -> int:
        ok = 0
        if not is_admin:
            remaining = self.remaining_quota(user_id)
            if remaining is not None:
                if remaining < len(file_ids):
                    limit = self.settings.get_int("daily_file_limit")
                    await bot.send_message(chat_id, texts.DAILY_LIMIT.format(limit=limit))
                file_ids = file_ids[:remaining]
        for fid in file_ids:
            kwargs = {"user_id": user_id, "is_admin": is_admin, "check_quota": False}
            try:
                if await self.send(bot, chat_id, fid, **kwargs):
                    ok += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
                if await self.send(bot, chat_id, fid, **kwargs):
                    ok += 1
            await asyncio.sleep(0.35)
        return ok

    async def warm_cache(
        self,
        bot: Bot,
        channel_id: int,
        progress: Callable[[str], Awaitable[None]],
    ) -> None:
        """يرفع كل الملفات غير المرفوعة مسبقاً إلى قناة التخزين حتى تصل للطلاب فوراً."""
        if self.warming:
            await progress("⏳ تسخين الكاش يعمل مسبقاً.")
            return
        self.warming = True
        done = failed = 0
        try:
            async with self.sm() as s:
                pending = (
                    await s.scalars(
                        select(File.id).where(
                            File.tg_file_id.is_(None),
                            File.removed.is_(False),
                            # الملفات الفارغة يرفضها تيليغرام في كل مرة، فلا داعي لمحاولتها
                            (File.size.is_(None)) | ((File.size > 0) & (File.size <= MAX_UPLOAD_BYTES)),
                        )
                    )
                ).all()
            await progress(f"🔥 بدأ تسخين الكاش: {len(pending)} ملف…")
            for i, fid in enumerate(pending, 1):
                async with self.sm() as s, self._locks[fid]:
                    f = await s.get(File, fid)
                    if f is None or f.tg_file_id:
                        continue
                    subject = await s.get(Subject, f.subject_id)
                    try:
                        msg = await self._upload(
                            bot, channel_id, f, self.caption(f, subject), disable_notification=True
                        )
                        if msg.document:
                            f.tg_file_id = msg.document.file_id
                            done += 1
                        await s.commit()
                    except TelegramRetryAfter as e:
                        await asyncio.sleep(e.retry_after + 1)
                        failed += 1
                    except (DriveError, TelegramBadRequest) as e:
                        log.warning("warm failed %s: %s", fid, e)
                        failed += 1
                if i % 50 == 0:
                    await progress(f"🔥 التقدم: {i}/{len(pending)}")
                await asyncio.sleep(1.5)
            await progress(f"✅ انتهى تسخين الكاش: {done} ملف، فشل {failed}.")
        finally:
            self.warming = False
