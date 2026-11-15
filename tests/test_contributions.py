"""مساهمات الطلاب: الرفع، المراجعة، العرض."""

from __future__ import annotations

import pytest
from aiogram.methods import SendDocument
from sqlalchemy import func, select

from bot.callbacks import AdmCB, CtbCB, SubjCB
from bot.db.models import APPROVED, PENDING, REJECTED, Contribution, Subject, User
from tests.fakes import (
    build_app,
    callback_update,
    document_update,
    make_pdf,
    message_update,
)

ADMIN = 1000
STUDENT = 2000
OTHER = 3000
STRANGER = 4000


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    async with a.sm() as s:
        for uid, name, user in ((STUDENT, "سارة محمد علي", "sara"), (OTHER, "خالد أحمد يوسف", "khaled")):
            s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=4, status=APPROVED, username=user))
        await s.commit()
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _contributions(app) -> list[Contribution]:
    async with app.sm() as s:
        return list((await s.scalars(select(Contribution).order_by(Contribution.id))).all())


def _docs_to(app, chat_id):
    return [m for m in app.session.calls if isinstance(m, SendDocument) and m.chat_id == chat_id]


async def _upload(app, subject_id, file_name="summary.pdf", file_id="F1", title="-", show_name=0, uid=STUDENT):
    await app.feed(callback_update(uid, CtbCB(a="new", sid=subject_id)))
    await app.feed(document_update(uid, file_name, file_id=file_id))
    await app.feed(message_update(uid, title))
    await app.feed(callback_update(uid, CtbCB(a="send", v=show_name)))


async def test_upload_review_and_browse(app):
    db2 = await _subject(app)

    # زر الرفع يظهر، ولا توجد مساهمات بعد
    await app.feed(callback_update(OTHER, SubjCB(id=db2.id)))
    labels = app.session.last_markup_labels()
    assert "📤 ساهم بملف" in labels and not any("مساهمات الطلاب" in x for x in labels)

    # PDF فقط، وأقل من 10MB
    await app.feed(callback_update(STUDENT, CtbCB(a="new", sid=db2.id)))
    for bad in ("virus.exe", "notes.docx", "slides.pptx", "fake.pdf.exe"):
        await app.feed(document_update(STUDENT, bad))
        assert "PDF</b> فقط" in app.session.texts_to(STUDENT)[-1], bad
    await app.feed(document_update(STUDENT, "big.pdf", size=10 * 1024 * 1024))
    assert "أقل من 10MB" in app.session.texts_to(STUDENT)[-1]
    # ملف تنفيذي باسم .pdf ونوع PDF مزيّفين: يُكشف من محتواه
    app.session.file_contents["EVIL"] = b"MZ\x90\x00 this program cannot be run in DOS mode"
    await app.feed(document_update(STUDENT, "lecture.pdf", file_id="EVIL"))
    assert "ليس PDF حقيقياً" in app.session.texts_to(STUDENT)[-1]
    # PDF حقيقي فيه JavaScript أو ملف مضمّن: مرفوض مع شرح
    app.session.file_contents["JS"] = make_pdf(js="app.alert('x');")
    await app.feed(document_update(STUDENT, "summary.pdf", file_id="JS"))
    assert "محتوى تفاعلي" in app.session.texts_to(STUDENT)[-1]
    app.session.file_contents["ATT"] = make_pdf(attachment=True)
    await app.feed(document_update(STUDENT, "summary.pdf", file_id="ATT"))
    assert "محتوى تفاعلي" in app.session.texts_to(STUDENT)[-1]
    assert not await _contributions(app)

    # رفع صحيح: ملف ← عنوان «-» (اسم الملف) ← بدون اسم
    await app.feed(document_update(STUDENT, "summary.pdf", file_id="F1"))
    await app.feed(message_update(STUDENT, "-"))
    assert "🕶 إرسال بدون اسم" in app.session.last_markup_labels()
    await app.feed(callback_update(STUDENT, CtbCB(a="send", v=0)))

    [c] = await _contributions(app)
    assert (c.status, c.title, c.tg_file_id, c.show_name, c.subject_id) == (PENDING, "summary", "F1", False, db2.id)
    review = _docs_to(app, ADMIN)[-1]
    assert review.document == "F1" and "مساهمة جديدة" in review.caption and "سارة محمد علي" in review.caption
    assert "الفحص الأمني: سليم" in review.caption and "🔗 0 رابط" in review.caption

    # قبل النشر لا تظهر للطلاب
    await app.feed(callback_update(OTHER, CtbCB(a="get", id=c.id)))
    assert not _docs_to(app, OTHER)

    # الأدمن ينشر
    await app.feed(callback_update(ADMIN, CtbCB(a="ok", id=c.id), text=review.caption))
    assert (await _contributions(app))[0].status == APPROVED
    assert any("نُشرت مساهمتك" in t for t in app.session.texts_to(STUDENT))
    await app.feed(callback_update(ADMIN, CtbCB(a="ok", id=c.id)))
    assert "مسبقاً" in app.session.alerts()[-1]

    # تظهر في المادة ويستطيع طالب آخر تحميلها، بدون اسم الرافع
    await app.feed(callback_update(OTHER, SubjCB(id=db2.id)))
    assert "👥 مساهمات الطلاب (1)" in app.session.last_markup_labels()
    await app.feed(callback_update(OTHER, CtbCB(a="list", sid=db2.id)))
    assert "📕 summary" in app.session.last_markup_labels()
    await app.feed(callback_update(OTHER, CtbCB(a="get", id=c.id)))
    sent = _docs_to(app, OTHER)[-1]
    assert sent.document == "F1" and "مساهمة من: طالب" in sent.caption and "سارة" not in sent.caption
    assert (await _contributions(app))[0].downloads == 1


def test_is_allowed_file():
    from bot.services.contributions import is_allowed_file

    assert is_allowed_file("Summary.PDF", "application/pdf")
    assert is_allowed_file("a.pdf", None)
    assert not is_allowed_file("a.pdf", "application/x-msdownload")  # امتداد مزيّف
    assert not is_allowed_file("a.docx", None)
    assert not is_allowed_file(None, "application/pdf")


async def test_show_name_and_reject(app):
    db2 = await _subject(app)
    await _upload(app, db2.id, title="حل الوظيفة 2", show_name=1)
    c = (await _contributions(app))[-1]
    assert c.show_name and c.title == "حل الوظيفة 2"

    await app.feed(callback_update(ADMIN, CtbCB(a="no", id=c.id)))
    assert "❌ رفض بدون سبب" in app.session.last_markup_labels()
    await app.feed(callback_update(ADMIN, CtbCB(a="rs", id=c.id, v=0)))
    c = (await _contributions(app))[-1]
    assert c.status == REJECTED and c.reject_reason
    assert "مكرر" in app.session.texts_to(STUDENT)[-1]

    # مساهمة أخرى منشورة باسمه: يظهر الاسم الأول + العائلة
    await _upload(app, db2.id, file_id="F2", title="ملخص", show_name=1)
    c2 = (await _contributions(app))[-1]
    await app.feed(callback_update(ADMIN, CtbCB(a="ok", id=c2.id)))
    await app.feed(callback_update(OTHER, CtbCB(a="get", id=c2.id)))
    assert "مساهمة من: سارة علي" in _docs_to(app, OTHER)[-1].caption

    # الأدمن يحذفها
    await app.feed(callback_update(ADMIN, CtbCB(a="del", id=c2.id)))
    await app.feed(callback_update(ADMIN, CtbCB(a="delyes", id=c2.id)))
    async with app.sm() as s:
        assert await s.get(Contribution, c2.id) is None


async def test_links_shown_to_admin(app):
    db2 = await _subject(app)
    app.session.file_contents["LNK"] = make_pdf(links=("https://example.com", "https://youtube.com/x"))
    await _upload(app, db2.id, file_id="LNK", title="مع روابط")
    review = _docs_to(app, ADMIN)[-1]
    assert "🔗 2 رابط" in review.caption and "انتبه للروابط" in review.caption


async def test_contribution_downloads_count_toward_daily_limit(app):
    from bot.db.models import DownloadLog, File

    db2 = await _subject(app)
    ids = []
    for i in range(2):
        await _upload(app, db2.id, file_id=f"D{i}", title=f"ملف {i}")
        ids.append((await _contributions(app))[-1].id)
        await app.feed(callback_update(ADMIN, CtbCB(a="ok", id=ids[-1])))

    await app.ctx.settings.set("daily_file_limit", 2)
    for cid in ids:
        await app.feed(callback_update(OTHER, CtbCB(a="get", id=cid)))
    assert len(_docs_to(app, OTHER)) == 2
    # الثالث مرفوض: المساهمات تُحسب بالحد
    await app.feed(callback_update(OTHER, CtbCB(a="get", id=ids[0])))
    assert len(_docs_to(app, OTHER)) == 2 and "للحد اليومي" in app.session.texts_to(OTHER)[-1]
    # وملفات المحاضرات أيضاً تتوقف لأن الحد مشترك
    async with app.sm() as s:
        t2 = await s.scalar(select(File).where(File.drive_id == "t2"))
    from bot.callbacks import FileCB

    await app.feed(callback_update(OTHER, FileCB(a="g", id=t2.id)))
    assert "للحد اليومي" in app.session.texts_to(OTHER)[-1]

    # العدادات بعد الكتابة الجماعية
    await app.ctx.activity.flush()
    async with app.sm() as s:
        assert [c.downloads for c in await _contributions(app)] == [1, 1]
        logged = (await s.scalars(select(DownloadLog.file_id).where(DownloadLog.user_id == OTHER))).all()
    assert sorted(logged) == sorted(-cid for cid in ids)

    # الأدمن بلا حد
    await app.feed(callback_update(ADMIN, CtbCB(a="get", id=ids[0])))
    assert _docs_to(app, ADMIN)[-1].document == "D0"


async def test_admin_toggle_button(app):
    db2 = await _subject(app)
    await app.feed(callback_update(ADMIN, AdmCB(a="home")))
    assert "📤 رفع المساهمات: 🟢 مفتوح" in app.session.last_markup_labels()
    await app.feed(callback_update(ADMIN, AdmCB(a="ctbtoggle")))
    assert not app.ctx.settings.get_bool("contributions_open")
    assert "📤 رفع المساهمات: 🔴 موقوف" in app.session.last_markup_labels()
    await app.feed(callback_update(OTHER, SubjCB(id=db2.id)))
    assert "📤 ساهم بملف" not in app.session.last_markup_labels()
    # طالب لا يستطيع الضغط عليه
    await app.feed(callback_update(OTHER, AdmCB(a="ctbtoggle")))
    assert not app.ctx.settings.get_bool("contributions_open")
    await app.feed(callback_update(ADMIN, AdmCB(a="ctbtoggle")))
    assert app.ctx.settings.get_bool("contributions_open")


async def test_limits_and_permissions(app):
    db2 = await _subject(app)
    # حد المساهمات المعلقة
    for i in range(3):
        await _upload(app, db2.id, file_id=f"P{i}", title=f"ملف {i}")
    await app.feed(callback_update(STUDENT, CtbCB(a="new", sid=db2.id)))
    assert "قيد المراجعة" in app.session.alerts()[-1]

    # إغلاق المساهمات من الإعدادات يخفي الزر ويمنع الرفع
    await app.ctx.settings.set("contributions_open", False)
    await app.feed(callback_update(OTHER, SubjCB(id=db2.id)))
    assert "📤 ساهم بملف" not in app.session.last_markup_labels()
    await app.feed(callback_update(OTHER, CtbCB(a="new", sid=db2.id)))
    assert "متوقف" in app.session.alerts()[-1]

    # غير المسجل لا يستطيع
    await app.ctx.settings.set("contributions_open", True)
    await _upload(app, db2.id, file_id="X", title="x", uid=STRANGER)
    async with app.sm() as s:
        assert await s.scalar(select(func.count()).where(Contribution.user_id == STRANGER)) == 0

    # لوحة الأدمن تعرض المعلقة
    app.session.calls.clear()
    await app.feed(callback_update(ADMIN, AdmCB(a="contribs")))
    assert len(_docs_to(app, ADMIN)) == 3


def test_sync_report_escapes_html():
    from bot.drive.sync import SyncReport

    report = SyncReport(errors=["<b>ملف</b> & <script>"])
    assert "<script>" not in report.summary() and "&lt;script&gt;" in report.summary()
    report.fatal = True
    assert "&lt;b&gt;" in report.summary()


async def test_inline_flood_is_muted(tmp_path):
    from aiogram.types import InlineQuery, Update

    from tests.fakes import tg_user

    a = await build_app(str(tmp_path / "f.db"), ADMIN, throttle_rate=0.4, burst=5)
    try:
        async with a.sm() as s:
            s.add(User(tg_id=STUDENT, full_name="س م ع", university_id="1", year=4, status=APPROVED))
            await s.commit()
        for i in range(8):
            await a.feed(Update(update_id=90_000 + i, inline_query=InlineQuery(
                id=str(i), from_user=tg_user(STUDENT), query="sql", offset="")))
        assert a.ctx.stats["muted"] == 1
    finally:
        await a.close()
