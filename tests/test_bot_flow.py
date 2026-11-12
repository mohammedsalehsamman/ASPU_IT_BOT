"""اختبار تكامل: تحديثات تيليغرام وهمية تمر عبر الـ Dispatcher الحقيقي بدون إنترنت."""

from __future__ import annotations

import itertools
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    AnswerInlineQuery,
    CopyMessage,
    SendDocument,
    SendPhoto,
    TelegramMethod,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    InlineQuery,
    Message,
    MessageId,
    PhotoSize,
    Update,
    User as TgUser,
)
from sqlalchemy import select

import bot.main as main_module
from bot import texts
from bot.callbacks import (
    AdmCB,
    ASjCB,
    BcCB,
    FileCB,
    NavCB,
    RegCB,
    ReqCB,
    SecCB,
    SetCB,
    StuCB,
    SubjCB,
    YearCB,
)
from bot.config import Config
from bot.context import AppContext
from bot.db.base import init_db, make_engine, make_session_maker
from bot.db.models import APPROVED, PENDING, File, Subject, User
from bot.drive.sync import SyncService
from bot.services.delivery import Delivery
from bot.services.settings import AppSettings
from tests.test_sync_and_views import FakeDrive

ADMIN = 1000
STUDENT = 2000
_ids = itertools.count(1)


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        chat = Chat(id=getattr(method, "chat_id", 1) or 1, type="private")
        msg_kwargs = dict(message_id=next(_ids), date=datetime.now(), chat=chat)
        if isinstance(method, SendDocument):
            return Message(**msg_kwargs, document=Document(file_id=f"tg-{next(_ids)}", file_unique_id="u"))
        if isinstance(method, CopyMessage):
            return MessageId(message_id=next(_ids))
        if method.__returning__ is Message:
            return Message(**msg_kwargs, text="ok")
        return True

    async def close(self):
        pass

    async def stream_content(self, *a, **k):  # pragma: no cover
        yield b""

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


class FakeDriveWithDownload(FakeDrive):
    downloads = 0

    async def download(self, drive_id, mime, name):
        self.downloads += 1
        return b"%PDF-1.4 test", name


def tg_user(uid: int) -> TgUser:
    return TgUser(id=uid, is_bot=False, first_name=f"U{uid}", username=f"user{uid}")


def message_update(uid: int, text: str | None = None, photo: bool = False) -> Update:
    n = next(_ids)
    kwargs = {}
    if text is not None:
        kwargs["text"] = text
        if text.startswith("/"):
            from aiogram.types import MessageEntity

            kwargs["entities"] = [MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))]
    if photo:
        kwargs["photo"] = [PhotoSize(file_id="card-photo", file_unique_id="p", width=10, height=10)]
    return Update(
        update_id=n,
        message=Message(
            message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"), from_user=tg_user(uid), **kwargs
        ),
    )


def callback_update(uid: int, data, text: str = "screen", photo: bool = False) -> Update:
    n = next(_ids)
    msg_kwargs = {"caption": text, "photo": [PhotoSize(file_id="x", file_unique_id="x", width=1, height=1)]} if photo else {"text": text}
    return Update(
        update_id=n,
        callback_query=CallbackQuery(
            id=str(n),
            from_user=tg_user(uid),
            chat_instance="ci",
            data=data if isinstance(data, str) else data.pack(),
            message=Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"), **msg_kwargs),
        ),
    )


@pytest.fixture
async def app(tmp_path, monkeypatch):
    errors: list[BaseException] = []

    def capture_errors(dp, ctx):
        @dp.errors()
        async def _err(event):
            errors.append(event.exception)
            return True

    monkeypatch.setattr(main_module, "register_error_handler", capture_errors)

    # كل اختبار يبني Dispatcher جديداً: نفك ارتباط الـ routers من الاختبار السابق
    from bot.handlers import browse, fallback, inline, registration, user_extra
    from bot.handlers.admin import broadcast, panel, requests, settings as adm_settings, students, subjects

    for mod in (browse, fallback, inline, registration, user_extra, broadcast, panel, requests, adm_settings, students, subjects):
        mod.router._parent_router = None

    cfg = Config(
        _env_file=None,
        bot_token="42:TEST",
        admin_ids=str(ADMIN),
        drive_api_key="k",
        database_path=str(tmp_path / "bot.db"),
        subjects_map_path=str(tmp_path / "map.yaml"),
    )
    engine = make_engine(cfg.database_path)
    await init_db(engine)
    sm = make_session_maker(engine)
    settings = AppSettings(sm)
    await settings.load()
    drive = FakeDriveWithDownload()
    sync = SyncService(drive, sm, "root", cfg.subjects_map_path)
    ctx = AppContext(config=cfg, settings=settings, session_maker=sm, drive=drive, sync=sync)
    ctx.delivery = Delivery(drive, sm, settings)
    ctx.bot_username = "test_bot"
    await sync.run()

    session = FakeSession()
    bot = Bot("42:TEST", session=session)
    dp = main_module.build_dispatcher(ctx, throttle_rate=0)

    async def feed(update: Update):
        await dp.feed_update(bot, update)
        # انتظار المهام الخلفية (إرسال الكل، الإذاعة)
        import asyncio

        while ctx.background_tasks:
            await asyncio.gather(*list(ctx.background_tasks))
        if errors:
            raise errors[0]

    yield feed, session, ctx, sm, drive
    await engine.dispose()


async def test_registration_approval_and_browsing(app):
    feed, session, ctx, sm, drive = app

    # غير مسجل: لا يستطيع التصفح
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert texts.NOT_REGISTERED in session.texts_to(STUDENT)

    # طلب الانتساب
    await feed(message_update(STUDENT, "/start"))
    assert texts.WELCOME in session.texts_to(STUDENT)
    await feed(callback_update(STUDENT, RegCB(a="begin")))
    await feed(message_update(STUDENT, "Mohammad Ali"))  # اسم غير عربي
    assert any("بالأحرف العربية" in t for t in session.texts_to(STUDENT))
    await feed(message_update(STUDENT, "محمد أحمد الخطيب"))
    await feed(message_update(STUDENT, "٢٠٢٤١٢٣"))
    await feed(callback_update(STUDENT, RegCB(a="year", v=4)))
    await feed(message_update(STUDENT, "not a photo"))
    await feed(message_update(STUDENT, photo=True))
    await feed(callback_update(STUDENT, RegCB(a="confirm"), photo=True))

    async with sm() as s:
        u = await s.get(User, STUDENT)
        assert (u.status, u.university_id, u.year, u.full_name) == (PENDING, "2024123", 4, "محمد أحمد الخطيب")
    # الطلب وصل للأدمن كصورة مع زري القبول/الرفض
    assert any(isinstance(m, SendPhoto) and m.chat_id == ADMIN for m in session.calls)

    # قيد المراجعة: ما زال ممنوعاً
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert session.texts_to(STUDENT)[-1] == texts.PENDING

    # الأدمن يقبل
    await feed(callback_update(ADMIN, ReqCB(a="ok", uid=STUDENT), photo=True))
    async with sm() as s:
        assert (await s.get(User, STUDENT)).status == APPROVED
    assert any("تم قبول طلبك" in t for t in session.texts_to(STUDENT))
    # ضغطة ثانية على القبول لا تكرر
    await feed(callback_update(ADMIN, ReqCB(a="ok", uid=STUDENT), photo=True))
    assert "تمت معالجة هذا الطلب مسبقاً" in session.alerts()[-1]

    # التصفح: المواد ← سنة الطالب مباشرة
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert "قواعد معطيات 2" in session.last_markup_labels()
    async with sm() as s:
        db2 = await s.scalar(select(Subject).where(Subject.code == "RQITC732"))
        t2 = await s.scalar(select(File).where(File.drive_id == "t2"))
    await feed(callback_update(STUDENT, NavCB(to="years")))
    await feed(callback_update(STUDENT, YearCB(year=4)))
    await feed(callback_update(STUDENT, SubjCB(id=db2.id)))
    assert "📖 نظري (3)" in session.last_markup_labels()
    await feed(callback_update(STUDENT, SecCB(sid=db2.id, sec="theory")))
    assert "📕 2_SQL.pdf" in session.last_markup_labels()

    # تحميل ملف: أول مرة من Drive، ثاني مرة من الكاش
    await feed(callback_update(STUDENT, FileCB(a="g", id=t2.id)))
    await feed(callback_update(STUDENT, FileCB(a="g", id=t2.id)))
    docs = [m for m in session.calls if isinstance(m, SendDocument) and m.chat_id == STUDENT]
    assert len(docs) == 2 and drive.downloads == 1
    assert isinstance(docs[1].document, str)  # أُرسل بالـ file_id

    # المفضلة
    await feed(callback_update(STUDENT, FileCB(a="f", id=t2.id)))
    await feed(message_update(STUDENT, texts.BTN_FAVS))
    assert any("2_SQL" in x for x in session.last_markup_labels())

    # إرسال كل ملفات القسم
    await feed(callback_update(STUDENT, f"al:s:{db2.id}:theory"))
    assert any("تم إرسال 2 من 2" in t for t in session.texts_to(STUDENT))

    # البحث النصي وآخر الإضافات وحسابي
    await feed(message_update(STUDENT, "قواعد"))
    assert any("قواعد معطيات 2" in x for x in session.last_markup_labels())
    await feed(message_update(STUDENT, texts.BTN_LATEST))
    await feed(message_update(STUDENT, texts.BTN_ACCOUNT))
    assert any("2024123" in t for t in session.texts_to(STUDENT))

    # الطالب لا يملك لوحة الإدارة
    await feed(message_update(STUDENT, "/admin"))
    await feed(callback_update(STUDENT, AdmCB(a="home")))

    # التواصل مع الإدارة ثم رد الأدمن
    await feed(message_update(STUDENT, texts.BTN_SUPPORT))
    await feed(message_update(STUDENT, "عندي سؤال"))
    copy = next(m for m in session.calls if isinstance(m, CopyMessage) and m.chat_id == ADMIN)
    assert copy.from_chat_id == STUDENT


async def test_admin_panel(app):
    feed, session, ctx, sm, drive = app
    async with sm() as s:
        s.add(User(tg_id=STUDENT, full_name="سارة محمد علي", university_id="555", year=2, status=APPROVED))
        await s.commit()
        db2 = await s.scalar(select(Subject).where(Subject.code == "RQITC732"))

    await feed(message_update(ADMIN, "/start"))
    await feed(message_update(ADMIN, "/admin"))
    assert any("الطلبات المعلقة" in x for x in session.last_markup_labels())
    for cb in [
        AdmCB(a="home"),
        AdmCB(a="stats"),
        AdmCB(a="drive"),
        AdmCB(a="settings"),
        SetCB(a="reg"),
        SetCB(a="admins"),
        AdmCB(a="students"),
        StuCB(a="list", v=2),
        StuCB(a="card", uid=STUDENT),
        StuCB(a="year", uid=STUDENT),
        StuCB(a="sety", uid=STUDENT, v=3),
        StuCB(a="ban", uid=STUDENT),
        StuCB(a="ban", uid=STUDENT),
        StuCB(a="csv"),
        AdmCB(a="subjects"),
        ASjCB(a="year", v=4),
        ASjCB(a="card", id=db2.id),
        ASjCB(a="sets", id=db2.id, v=4 * 100 + 8),
        ASjCB(a="folders", id=db2.id),
        ASjCB(a="hidden", id=db2.id),
        ASjCB(a="vis", id=db2.id),
        ASjCB(a="vis", id=db2.id),
        AdmCB(a="backup"),
        AdmCB(a="requests"),
    ]:
        await feed(callback_update(ADMIN, cb))
    assert not ctx.settings.get_bool("registration_open")
    async with sm() as s:
        assert (await s.get(User, STUDENT)).year == 3
        subj = await s.get(Subject, db2.id)
        assert (subj.year, subj.semester, subj.manual) == (4, 8, True)

    # البحث عن طالب
    await feed(callback_update(ADMIN, StuCB(a="search")))
    await feed(message_update(ADMIN, "ساره"))
    assert any("سارة" in x for x in session.last_markup_labels())

    # إذاعة لطلاب السنة الثالثة
    await feed(callback_update(ADMIN, BcCB(a="t", v=3)))
    await feed(message_update(ADMIN, "إعلان مهم"))
    await feed(callback_update(ADMIN, BcCB(a="go")))
    assert any(isinstance(m, CopyMessage) and m.chat_id == STUDENT for m in session.calls)
    assert any("انتهت الإذاعة" in t for t in session.texts_to(ADMIN))

    # المزامنة اليدوية
    await feed(callback_update(ADMIN, AdmCB(a="sync")))
    assert any("تقرير المزامنة" in t for t in session.texts_to(ADMIN))


async def test_inline_query_requires_approval(app):
    feed, session, ctx, sm, drive = app
    n = next(_ids)
    await feed(Update(update_id=n, inline_query=InlineQuery(id="q", from_user=tg_user(STUDENT), query="sql", offset="")))
    ans = [m for m in session.calls if isinstance(m, AnswerInlineQuery)][-1]
    assert ans.results == []
    n = next(_ids)
    await feed(Update(update_id=n, inline_query=InlineQuery(id="q2", from_user=tg_user(ADMIN), query="sql", offset="")))
    ans = [m for m in session.calls if isinstance(m, AnswerInlineQuery)][-1]
    assert any("2_SQL" in r.title for r in ans.results)
