"""اختبار تكامل: تحديثات تيليغرام وهمية تمر عبر الـ Dispatcher الحقيقي بدون إنترنت."""

from __future__ import annotations

import itertools
from datetime import timedelta

import pytest
from aiogram.methods import AnswerInlineQuery, CopyMessage, SendDocument, SendMessage
from aiogram.types import InlineQuery, Update
from sqlalchemy import select

from bot import texts
from bot.callbacks import (
    AdmCB,
    AllCB,
    ASjCB,
    BcCB,
    FileCB,
    FoldCB,
    MyCB,
    NavCB,
    RegCB,
    ReqCB,
    SecCB,
    SetCB,
    StuCB,
    SubjCB,
    YearCB,
)
from bot.db.base import utcnow
from bot.db.models import APPROVED, PENDING, REJECTED, File, Folder, Subject, User, UserSubject
from bot.services.notify import notify_new_files
from bot.services.reports import build_weekly_report
from tests.fakes import build_app, callback_update, message_update, tg_user

ADMIN = 1000
STUDENT = 2000
OTHER = 3000
_ids = itertools.count(10_000)


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _approved_student(app, uid=STUDENT, year=4, name="سارة محمد علي", username="sara"):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=year, status=APPROVED, username=username))
        await s.commit()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _file(app, drive_id="t2") -> File:
    async with app.sm() as s:
        return await s.scalar(select(File).where(File.drive_id == drive_id))


async def test_registration_approval_and_browsing(app):
    feed, session = app.feed, app.session

    # غير مسجل: لا يستطيع التصفح
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert texts.NOT_REGISTERED in session.texts_to(STUDENT)

    # طلب الانتساب: اسم ← رقم جامعي ← سنة ← تأكيد (بدون صورة)
    await feed(message_update(STUDENT, "/start"))
    assert texts.WELCOME in session.texts_to(STUDENT)
    await feed(callback_update(STUDENT, RegCB(a="begin")))
    await feed(message_update(STUDENT, "Mohammad Ali"))
    assert any("بالأحرف العربية" in t for t in session.texts_to(STUDENT))
    await feed(message_update(STUDENT, "محمد أحمد الخطيب"))
    await feed(message_update(STUDENT, "٢٠٢٤١٢٣"))
    await feed(callback_update(STUDENT, RegCB(a="year", v=4)))
    assert "✅ تأكيد وإرسال" in session.last_markup_labels()
    await feed(callback_update(STUDENT, RegCB(a="confirm")))

    async with app.sm() as s:
        u = await s.get(User, STUDENT)
        assert (u.status, u.university_id, u.year, u.full_name) == (PENDING, "2024123", 4, "محمد أحمد الخطيب")

    # الطلب وصل للأدمن كنص فيه حساب التيليغرام، بدون رقم التعريف
    req = [m for m in session.calls if isinstance(m, SendMessage) and m.chat_id == ADMIN and "طلب انتساب" in m.text][-1]
    assert "@user2000" in req.text and "https://t.me/user2000" in req.text
    assert "🆔" not in req.text and f"<code>{STUDENT}</code>" not in req.text

    # قيد المراجعة: ما زال ممنوعاً
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert session.texts_to(STUDENT)[-1] == texts.PENDING

    # الأدمن يقبل
    await feed(callback_update(ADMIN, ReqCB(a="ok", uid=STUDENT), text=req.text))
    async with app.sm() as s:
        assert (await s.get(User, STUDENT)).status == APPROVED
    assert any("تم قبول طلبك" in t for t in session.texts_to(STUDENT))
    assert "📌 اختر موادك" in session.last_markup_labels()
    await feed(callback_update(ADMIN, ReqCB(a="ok", uid=STUDENT)))
    assert "تمت معالجة هذا الطلب مسبقاً" in session.alerts()[-1]

    # التصفح
    db2 = await _subject(app)
    t2 = await _file(app)
    await feed(message_update(STUDENT, texts.BTN_SUBJECTS))
    assert "قواعد معطيات 2" in session.last_markup_labels()
    await feed(callback_update(STUDENT, NavCB(to="years")))
    await feed(callback_update(STUDENT, YearCB(year=4)))
    await feed(callback_update(STUDENT, SubjCB(id=db2.id)))
    assert "📖 نظري (3)" in session.last_markup_labels()
    assert "📌 أضف لموادي" in session.last_markup_labels()
    await feed(callback_update(STUDENT, SecCB(sid=db2.id, sec="theory")))
    assert "📕 2_SQL.pdf" in session.last_markup_labels()

    # تحميل: أول مرة من Drive، ثاني مرة من الكاش
    await feed(callback_update(STUDENT, FileCB(a="g", id=t2.id)))
    await feed(callback_update(STUDENT, FileCB(a="g", id=t2.id)))
    docs = [m for m in session.calls if isinstance(m, SendDocument) and m.chat_id == STUDENT]
    assert len(docs) == 2 and app.drive.downloads == 1
    assert isinstance(docs[1].document, str)

    # المفضلة، إرسال الكل، البحث، آخر الإضافات، حسابي
    await feed(callback_update(STUDENT, FileCB(a="f", id=t2.id)))
    await feed(message_update(STUDENT, texts.BTN_FAVS))
    assert any("2_SQL" in x for x in session.last_markup_labels())
    await feed(callback_update(STUDENT, AllCB(kind="s", id=db2.id, sec="theory")))
    assert any("تم إرسال 2 من 2" in t for t in session.texts_to(STUDENT))
    await feed(message_update(STUDENT, "قواعد"))
    assert any("قواعد معطيات 2" in x for x in session.last_markup_labels())
    await feed(message_update(STUDENT, texts.BTN_LATEST))
    await feed(message_update(STUDENT, texts.BTN_ACCOUNT))
    assert any("2024123" in t for t in session.texts_to(STUDENT))

    # طالب مقبول يرسل أمر أدمن ← رسالة مناسبة وليس «سجّل أولاً»
    await feed(message_update(STUDENT, "/admin"))
    assert "لم أفهم" in session.texts_to(STUDENT)[-1]

    # التواصل مع الإدارة: الرأس فيه الحساب وليس الرقم
    await feed(message_update(STUDENT, texts.BTN_SUPPORT))
    await feed(message_update(STUDENT, "عندي سؤال"))
    header = [m for m in session.calls if isinstance(m, SendMessage) and m.chat_id == ADMIN and "رسالة من طالب" in m.text][-1]
    assert "@user2000" in header.text and "🆔" not in header.text and f"<code>{STUDENT}</code>" not in header.text
    copy = next(m for m in session.calls if isinstance(m, CopyMessage) and m.chat_id == ADMIN)
    assert copy.from_chat_id == STUDENT
    # رسالة ثانية فوراً ← مهلة
    await feed(message_update(STUDENT, texts.BTN_SUPPORT))
    assert session.texts_to(STUDENT)[-1] == texts.SUPPORT_COOLDOWN


async def test_user_without_username_gets_profile_link(app):
    await app.feed(message_update(OTHER, "/start", username=None))
    await app.feed(callback_update(OTHER, RegCB(a="begin"), username=None))
    await app.feed(message_update(OTHER, "علي حسن يوسف", username=None))
    await app.feed(message_update(OTHER, "777", username=None))
    await app.feed(callback_update(OTHER, RegCB(a="year", v=1), username=None))
    await app.feed(callback_update(OTHER, RegCB(a="confirm"), username=None))
    req = [m for m in app.session.calls if isinstance(m, SendMessage) and m.chat_id == ADMIN][-1]
    assert f'tg://user?id={OTHER}' in req.text and "علي حسن يوسف" in req.text


async def test_reapply_cooldown(app):
    async with app.sm() as s:
        s.add(User(tg_id=OTHER, full_name="x y z", university_id="1", year=1, status=REJECTED, requested_at=utcnow()))
        await s.commit()
    await app.feed(callback_update(OTHER, RegCB(a="begin")))
    assert "يمكنك إعادة التقديم بعد" in app.session.alerts()[-1]
    async with app.sm() as s:
        (await s.get(User, OTHER)).requested_at = utcnow() - timedelta(minutes=31)
        await s.commit()
    await app.feed(callback_update(OTHER, RegCB(a="begin")))
    assert "اسمك الثلاثي" in app.session.texts_to(OTHER)[-1]


async def test_forged_callbacks_cannot_open_hidden_subject(app):
    await _approved_student(app)
    db2 = await _subject(app)
    t2 = await _file(app)
    async with app.sm() as s:
        (await s.get(Subject, db2.id)).is_visible = False
        refs = await s.scalar(select(Folder).where(Folder.drive_id == "s1tr"))
        await s.commit()

    before = len([m for m in app.session.calls if isinstance(m, SendDocument)])
    for cb in [
        SubjCB(id=db2.id),
        SecCB(sid=db2.id, sec="theory"),
        FoldCB(id=refs.id),
    ]:
        await app.feed(callback_update(STUDENT, cb))
        assert texts.SUBJECT_UNAVAILABLE in app.session.calls[-2].text or "غير متاح" in app.session.calls[-2].text
    await app.feed(callback_update(STUDENT, FileCB(a="g", id=t2.id)))
    assert app.session.texts_to(STUDENT)[-1] == texts.FILE_UNAVAILABLE
    await app.feed(callback_update(STUDENT, AllCB(kind="s", id=db2.id, sec="theory")))
    await app.feed(callback_update(STUDENT, FileCB(a="f", id=t2.id)))
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=db2.id)))
    assert len([m for m in app.session.calls if isinstance(m, SendDocument)]) == before

    # أزرار الأدمن المزوّرة من طالب لا تعمل
    await app.feed(callback_update(STUDENT, ReqCB(a="ok", uid=STUDENT)))
    await app.feed(callback_update(STUDENT, SetCB(a="reg")))
    assert app.ctx.settings.get_bool("registration_open")

    # الأدمن يستطيع
    await app.feed(callback_update(ADMIN, FileCB(a="g", id=t2.id)))
    assert any(isinstance(m, SendDocument) and m.chat_id == ADMIN for m in app.session.calls)


async def test_daily_limit(app):
    await _approved_student(app)
    await app.ctx.settings.set("daily_file_limit", 2)
    ids = [(await _file(app, d)).id for d in ("t2", "t10", "ref")]
    for fid in ids:
        await app.feed(callback_update(STUDENT, FileCB(a="g", id=fid)))
    docs = [m for m in app.session.calls if isinstance(m, SendDocument) and m.chat_id == STUDENT]
    assert len(docs) == 2
    assert "للحد اليومي" in app.session.texts_to(STUDENT)[-1]
    # إرسال الكل يتوقف عند الحد أيضاً
    db2 = await _subject(app)
    await app.feed(callback_update(STUDENT, AllCB(kind="s", id=db2.id, sec="theory")))
    assert len([m for m in app.session.calls if isinstance(m, SendDocument) and m.chat_id == STUDENT]) == 2


async def test_send_all_one_job_per_student(app):
    await _approved_student(app)
    db2 = await _subject(app)
    assert app.ctx.delivery.start_batch(STUDENT)
    await app.feed(callback_update(STUDENT, AllCB(kind="s", id=db2.id, sec="theory")))
    assert app.session.alerts()[-1] == texts.SEND_ALL_BUSY


async def test_flood_mutes_user(tmp_path):
    a = await build_app(str(tmp_path / "b.db"), ADMIN, throttle_rate=0, burst=5)
    try:
        await _approved_student(a)
        for _ in range(8):
            await a.feed(callback_update(STUDENT, NavCB(to="years")))
        assert a.ctx.stats["muted"] == 1
        assert any("نشاط مشبوه" in t for t in a.session.texts_to(ADMIN))
        n = len(a.session.calls)
        await a.feed(message_update(STUDENT, texts.BTN_SUBJECTS))
        assert len(a.session.calls) == n  # مكتوم: لا رد
        # رسالة طويلة جداً من طالب آخر تُرفض
        await _approved_student(a, uid=OTHER, username="o")
        await a.feed(message_update(OTHER, "ب" * 1500))
        assert a.session.texts_to(OTHER)[-1] == texts.TOO_LONG
    finally:
        await a.close()


async def test_my_subjects_and_notifications(app):
    await _approved_student(app, uid=STUDENT, year=4)
    await _approved_student(app, uid=OTHER, year=4, username="o")
    db2 = await _subject(app)
    math1 = await _subject(app, "RQF104")

    # الطالب يختار «رياضيات 1» من السنة الأولى فقط
    await app.feed(message_update(STUDENT, texts.BTN_MY))
    assert "✏️ تعديل موادي" in app.session.last_markup_labels()
    await app.feed(callback_update(STUDENT, MyCB(a="edit")))
    await app.feed(callback_update(STUDENT, MyCB(a="year", v=1)))
    await app.feed(callback_update(STUDENT, MyCB(a="t", id=math1.id, v=1)))
    assert any(x.startswith("✅") and "رياضيات 1" in x for x in app.session.last_markup_labels())
    await app.feed(message_update(STUDENT, texts.BTN_MY))
    assert "رياضيات 1" in app.session.last_markup_labels()
    # إضافة وإزالة من شاشة المادة
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=db2.id)))
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=db2.id)))
    async with app.sm() as s:
        mine = set((await s.scalars(select(UserSubject.subject_id).where(UserSubject.user_id == STUDENT))).all())
    assert mine == {math1.id}

    # ملفات جديدة في قواعد معطيات 2 (سنة 4) ورياضيات 1 (سنة 1)
    files = [(await _file(app, "t2")).id, (await _file(app, "m1")).id]
    app.session.calls.clear()
    await notify_new_files(app.bot, app.ctx, files)
    to_student = " ".join(app.session.texts_to(STUDENT))
    to_other = " ".join(app.session.texts_to(OTHER))
    assert "رياضيات 1" in to_student and "قواعد معطيات 2" not in to_student
    assert "قواعد معطيات 2" in to_other and "رياضيات 1" not in to_other


async def test_admin_panel(app):
    await _approved_student(app, year=2)
    db2 = await _subject(app)

    await app.feed(message_update(ADMIN, "/start"))
    await app.feed(message_update(ADMIN, "/admin"))
    assert any("الطلبات المعلقة" in x for x in app.session.last_markup_labels())
    for cb in [
        AdmCB(a="home"), AdmCB(a="stats"), AdmCB(a="weekly"), AdmCB(a="drive"), AdmCB(a="settings"),
        SetCB(a="reg"), SetCB(a="admins"), AdmCB(a="students"), StuCB(a="list", v=2),
        StuCB(a="card", uid=STUDENT), StuCB(a="year", uid=STUDENT), StuCB(a="sety", uid=STUDENT, v=3),
        StuCB(a="ban", uid=STUDENT), StuCB(a="ban", uid=STUDENT), StuCB(a="csv"), AdmCB(a="subjects"),
        ASjCB(a="year", v=4), ASjCB(a="card", id=db2.id), ASjCB(a="sets", id=db2.id, v=4 * 100 + 8),
        ASjCB(a="folders", id=db2.id), ASjCB(a="hidden", id=db2.id), ASjCB(a="vis", id=db2.id),
        ASjCB(a="vis", id=db2.id), AdmCB(a="backup"), AdmCB(a="requests"),
    ]:
        await app.feed(callback_update(ADMIN, cb))
    assert not app.ctx.settings.get_bool("registration_open")
    assert any("التقرير الأسبوعي" in t for t in app.session.texts_to(ADMIN))
    async with app.sm() as s:
        assert (await s.get(User, STUDENT)).year == 3
        subj = await s.get(Subject, db2.id)
        assert (subj.year, subj.semester, subj.manual) == (4, 8, True)

    # بطاقة الطالب تعرض الحساب ولا تعرض زر صورة البطاقة
    await app.feed(callback_update(ADMIN, StuCB(a="card", uid=STUDENT)))
    card = [m for m in app.session.calls if hasattr(m, "text") and m.text and "بطاقة الطالب" in m.text][-1]
    assert "@sara" in card.text
    assert not any("صورة البطاقة" in x for x in app.session.last_markup_labels())

    # الحد اليومي من الإعدادات
    await app.feed(callback_update(ADMIN, SetCB(a="limit")))
    await app.feed(message_update(ADMIN, "150"))
    assert app.ctx.settings.get_int("daily_file_limit") == 150

    # البحث عن طالب
    await app.feed(callback_update(ADMIN, StuCB(a="search")))
    await app.feed(message_update(ADMIN, "ساره"))
    assert any("سارة" in x for x in app.session.last_markup_labels())

    # إذاعة لطلاب السنة الثالثة
    await app.feed(callback_update(ADMIN, BcCB(a="t", v=3)))
    await app.feed(message_update(ADMIN, "إعلان مهم"))
    await app.feed(callback_update(ADMIN, BcCB(a="go")))
    assert any(isinstance(m, CopyMessage) and m.chat_id == STUDENT for m in app.session.calls)
    assert any("انتهت الإذاعة" in t for t in app.session.texts_to(ADMIN))

    # المزامنة اليدوية
    await app.feed(callback_update(ADMIN, AdmCB(a="sync")))
    assert any("تقرير المزامنة" in t for t in app.session.texts_to(ADMIN))


async def test_weekly_report(app):
    await _approved_student(app)
    app.ctx.stats["muted"] = 2
    text = await build_weekly_report(app.ctx)
    assert "التقرير الأسبوعي" in text and "كُتمت بسبب نشاط مشبوه: 2" in text


async def test_inline_query_requires_approval(app):
    await app.feed(Update(update_id=next(_ids), inline_query=InlineQuery(id="q", from_user=tg_user(STUDENT), query="sql", offset="")))
    ans = [m for m in app.session.calls if isinstance(m, AnswerInlineQuery)][-1]
    assert ans.results == []
    await app.feed(Update(update_id=next(_ids), inline_query=InlineQuery(id="q2", from_user=tg_user(ADMIN), query="sql", offset="")))
    ans = [m for m in app.session.calls if isinstance(m, AnswerInlineQuery)][-1]
    assert any("2_SQL" in r.title for r in ans.results)
