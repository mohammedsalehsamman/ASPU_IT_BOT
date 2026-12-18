"""أدوات وهمية مشتركة بين الاختبارات وسكربت قياس التحمّل: تيليغرام وDrive بدون إنترنت."""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    CopyMessage,
    CreateChatInviteLink,
    GetFile,
    SendDocument,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    ChatInviteLink,
    Document,
    Message,
    MessageEntity,
    MessageId,
    Update,
)
from aiogram.types import (
    File as TgFile,
)
from aiogram.types import (
    User as TgUser,
)
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from bot.config import Config
from bot.context import AppContext
from bot.db.base import init_db, make_engine, make_session_maker
from bot.drive.client import FOLDER_MIME, DriveItem
from bot.drive.sync import SyncService
from bot.services.activity import ActivityBuffer
from bot.services.delivery import Delivery
from bot.services.settings import AppSettings

_ids = itertools.count(1)
PDF = "application/pdf"


def make_pdf(js: str | None = None, links: tuple[str, ...] = (), attachment: bool = False) -> bytes:
    """ملف PDF حقيقي صغير للاختبارات، مع إمكانية إضافة JavaScript أو روابط أو ملف مضمّن."""
    import io

    from pypdf import PdfWriter
    from pypdf.annotations import Link

    w = PdfWriter()
    w.add_blank_page(200, 200)
    for i, url in enumerate(links):
        w.add_annotation(0, Link(rect=(10 + 40 * i, 10, 40 + 40 * i, 40), url=url))
    if js:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            w.add_js(js)
    if attachment:
        w.add_attachment("payload.exe", b"MZ")
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def folder(i: str, name: str) -> DriveItem:
    return DriveItem(id=i, name=name, mime=FOLDER_MIME)


def pdf(i: str, name: str, modified: str = "2024-01-01T00:00:00Z") -> DriveItem:
    return DriveItem(id=i, name=name, mime=PDF, size=1000, modified=modified, created=modified)


class FakeDrive:
    """نفس بنية مجلد Drive الحقيقي بشكل مصغّر."""

    def __init__(self, tree: dict | None = None) -> None:
        self.downloads = 0
        self.tree = tree or {
            "root": [folder("s1", "RQITC732-قواعد معطيات 2"), folder("s2", "RQF104- رياضيات 1"), pdf("x", "readme.pdf")],
            "s1": [
                folder("s1t", "المحتوى العلمي للقسم النظري"),
                folder("s1p", "المحتوى العلمي للعملي"),
                folder("s1d", "توصيف المادة"),
                folder("s1e", "سلم تصحيح دورة الفصل الثاني 2024-2025"),
                folder("s1e2", "سلم تصحيح دورة الفصل الصيفي 2024-2025"),
                pdf("s1g", "قائمة إنذار الحرمان.pdf"),
            ],
            "s1t": [pdf("t10", "10_ Joins Algorithms.pdf"), pdf("t2", "2_SQL.pdf"), folder("s1tr", "المراجع")],
            "s1tr": [pdf("ref", "book.pdf")],
            "s1p": [folder("s1pw", "وظائف ومشاريع"), pdf("p1", "lab1.pdf")],
            "s1pw": [],
            "s1d": [pdf("d1", "توصيف.pdf")],
            "s1e": [pdf("e1", "سلم 1.pdf")],
            "s1e2": [pdf("e2", "سلم 2.pdf")],
            "s2": [folder("s2t", "المحتوى العلمي للقسم النظري")],
            "s2t": [pdf("m1", "محاضرة 1.pdf")],
        }

    async def list_children(self, folder_id: str) -> list[DriveItem]:
        return list(self.tree.get(folder_id, []))

    async def download(self, drive_id: str, mime: str, name: str) -> tuple[bytes, str]:
        self.downloads += 1
        return b"%PDF-1.4 test", name


class FakeSession(BaseSession):
    """يسجّل كل طلب يرسله البوت لتيليغرام ويعيد ردوداً وهمية."""

    def __init__(self, latency: float = 0.0, record: bool = True) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.latency = latency  # محاكاة زمن الشبكة لتيليغرام
        self.record = record
        self.count = 0
        self.file_contents: dict[str, bytes] = {}

    async def make_request(self, bot, method, timeout=None):
        self.count += 1
        if self.record:
            self.calls.append(method)
        if self.latency:
            await asyncio.sleep(self.latency)
        if isinstance(method, GetFile):
            return TgFile(file_id=method.file_id, file_unique_id="u", file_path=f"documents/{method.file_id}")
        chat = Chat(id=getattr(method, "chat_id", 1) or 1, type="private")
        msg_kwargs = dict(message_id=next(_ids), date=datetime.now(), chat=chat)
        if isinstance(method, SendDocument):
            return Message(**msg_kwargs, document=Document(file_id=f"tg-{next(_ids)}", file_unique_id="u"))
        if isinstance(method, CopyMessage):
            return MessageId(message_id=next(_ids))
        if isinstance(method, CreateChatInviteLink):
            return ChatInviteLink(
                invite_link=f"https://t.me/+join{next(_ids)}", creator=tg_user(42, "test_bot"),
                creates_join_request=bool(method.creates_join_request), is_primary=False, is_revoked=False,
            )
        if method.__returning__ is Message:
            return Message(**msg_kwargs, text="ok")
        return True

    async def close(self):
        pass

    async def stream_content(self, url, *a, **k):
        """محتوى الملفات المرفوعة (bot.download): PDF سليم افتراضياً، أو ما يُحدد في file_contents."""
        file_id = url.rsplit("/", 1)[-1]
        yield self.file_contents.get(file_id) or make_pdf()

    def texts_to(self, chat_id: int) -> list[str]:
        out = []
        for m in self.calls:
            if getattr(m, "chat_id", None) == chat_id:
                out.append(getattr(m, "text", None) or getattr(m, "caption", None) or type(m).__name__)
        return out

    def last_markup_labels(self) -> list[str]:
        for m in reversed(self.calls):
            kb = getattr(m, "reply_markup", None)
            if kb is not None and hasattr(kb, "inline_keyboard"):
                return [b.text for row in kb.inline_keyboard for b in row]
        return []

    def alerts(self) -> list[str]:
        return [m.text for m in self.calls if isinstance(m, AnswerCallbackQuery) and m.text]


def tg_user(uid: int, username: str | None = "default") -> TgUser:
    if username == "default":
        username = f"user{uid}"
    return TgUser(id=uid, is_bot=False, first_name=f"U{uid}", username=username)


def message_update(uid: int, text: str | None = None, username: str | None = "default") -> Update:
    n = next(_ids)
    kwargs = {}
    if text is not None:
        kwargs["text"] = text
        if text.startswith("/"):
            kwargs["entities"] = [MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))]
    return Update(
        update_id=n,
        message=Message(
            message_id=n,
            date=datetime.now(),
            chat=Chat(id=uid, type="private"),
            from_user=tg_user(uid, username),
            **kwargs,
        ),
    )


def document_update(uid: int, file_name: str, file_id: str = "doc", size: int = 100) -> Update:
    n = next(_ids)
    return Update(
        update_id=n,
        message=Message(
            message_id=n,
            date=datetime.now(),
            chat=Chat(id=uid, type="private"),
            from_user=tg_user(uid),
            document=Document(
                file_id=file_id, file_unique_id=f"u{n}", file_name=file_name, file_size=size,
                mime_type="application/pdf" if file_name.endswith(".pdf") else None,
            ),
        ),
    )


def callback_update(uid: int, data, text: str = "screen", username: str | None = "default") -> Update:
    n = next(_ids)
    return Update(
        update_id=n,
        callback_query=CallbackQuery(
            id=str(n),
            from_user=tg_user(uid, username),
            chat_instance="ci",
            data=data if isinstance(data, str) else data.pack(),
            message=Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"), text=text),
        ),
    )


def _detach_routers() -> None:
    """كل Dispatcher جديد يحتاج routers غير مرتبطة بسابق."""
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
        staff_menu,
        timetable,
        user_extra,
    )
    from bot.handlers import (
        staff as teaching_handlers,
    )
    from bot.handlers.admin import (
        broadcast,
        panel,
        protection,
        requests,
        settings,
        staff,
        students,
        subjects,
    )
    from bot.handlers.admin import contributions as admin_contributions
    from bot.handlers.admin import exams as admin_exams
    from bot.handlers.admin import timetable as admin_timetable

    for mod in (browse, contributions, exams, fallback, groups, inline, my_subjects, registration, user_extra,
                teaching_handlers, staff_menu, official, dean,
                broadcast, panel, protection, requests, settings, staff, students, subjects, admin_contributions, admin_exams,
                admin_timetable):
        mod.router._parent_router = None
    groups.admin_router._parent_router = None
    staff.manage_router._parent_router = None
    timetable.student_router._parent_router = None
    timetable.teacher_router._parent_router = None
    teaching_handlers.student_router._parent_router = None
    official.student_router._parent_router = None
    coursework.student_router._parent_router = None
    coursework.teacher_router._parent_router = None
    coursework.manager_router._parent_router = None


@dataclass
class FakeApp:
    ctx: AppContext
    dp: Dispatcher
    bot: Bot
    session: FakeSession
    drive: FakeDrive
    engine: AsyncEngine
    errors: list[BaseException] = field(default_factory=list)

    @property
    def sm(self) -> async_sessionmaker:
        return self.ctx.session_maker

    async def feed(self, update: Update, raise_errors: bool = True) -> None:
        await self.dp.feed_update(self.bot, update)
        while self.ctx.background_tasks:
            await asyncio.gather(*list(self.ctx.background_tasks))
        await self.ctx.activity.flush()
        if raise_errors and self.errors:
            raise self.errors[0]

    async def close(self) -> None:
        await self.engine.dispose()


async def build_app(
    db_path: str,
    admin_id: int,
    *,
    drive: FakeDrive | None = None,
    throttle_rate: float | None = None,
    burst: int = 25,
    sync: bool = True,
    tg_latency: float = 0.0,
    record_calls: bool = True,
) -> FakeApp:
    import bot.main as main_module

    _detach_routers()
    errors: list[BaseException] = []

    def capture_errors(dp, ctx):
        @dp.errors()
        async def _err(event):
            errors.append(event.exception)
            return True

    cfg = Config(
        _env_file=None,
        bot_token="42:TEST",
        admin_ids=str(admin_id),
        drive_api_key="k",
        database_path=db_path,
        subjects_map_path=db_path + ".map.yaml",
    )
    engine = make_engine(cfg.database_path)
    await init_db(engine)
    sm = make_session_maker(engine)
    settings = AppSettings(sm)
    await settings.load()
    drive = drive or FakeDrive()
    sync_service = SyncService(drive, sm, "root", cfg.subjects_map_path)
    ctx = AppContext(config=cfg, settings=settings, session_maker=sm, drive=drive, sync=sync_service)
    ctx.activity = ActivityBuffer(sm)
    ctx.delivery = Delivery(drive, sm, settings, ctx.stats, ctx.activity)
    ctx.bot_username = "test_bot"
    if sync:
        await sync_service.run()

    session = FakeSession(latency=tg_latency, record=record_calls)
    bot = Bot("42:TEST", session=session)
    original = main_module.register_error_handler
    main_module.register_error_handler = capture_errors
    try:
        dp = main_module.build_dispatcher(ctx, throttle_rate=throttle_rate, burst=burst)
    finally:
        main_module.register_error_handler = original
    return FakeApp(ctx=ctx, dp=dp, bot=bot, session=session, drive=drive, engine=engine, errors=errors)
