"""الإعلانات الرسمية بموافقة العمادة، وصندوق الشكاوى، وتقرير العمادة."""

from __future__ import annotations

import itertools
from datetime import datetime

import pytest
from aiogram.types import Chat, Message, Update
from sqlalchemy import select

from bot import texts
from bot.callbacks import OffCB
from bot.db.models import (
    ANN_PENDING,
    ANN_PUBLISHED,
    ANN_REJECTED,
    APPROVED,
    Announcement,
    Complaint,
    CourseMaterial,
    Subject,
    User,
    UserSubject,
)
from bot.services import reports, roles
from tests.fakes import build_app, callback_update, message_update, tg_user

ADMIN = 1000
S1 = 2001  # سنة 4
S2 = 2002  # سنة 1
S3 = 2003  # سنة 4 ومشترك بمادة
DEAN = 5000
HEAD = 5001
DOCTOR = 4000
DEAN_GROUP = -100777
_ids = itertools.count(90_000)


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _student(app, uid, year, name="طالب اختبار ثالث", subject: Subject | None = None):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=year, status=APPROVED))
        if subject:
            s.add(UserSubject(user_id=uid, subject_id=subject.id))
        await s.commit()


async def _staff(app, uid, role, name):
    async with app.sm() as s:
        inv = await roles.create_invite(s, role, name, ADMIN)
        await roles.redeem_invite(s, inv.token, uid, f"u{uid}", name)


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


def texts_to(app, chat_id):
    return app.session.texts_to(chat_id)


def official_to(app, chat_id):
    return [t for t in texts_to(app, chat_id) if "إعلان رسمي" in t]


async def _write(app, uid, scope_cb, *more_cbs, text="غداً لا دوام بسبب الطقس"):
    await app.feed(message_update(uid, "/announce"))
    await app.feed(callback_update(uid, scope_cb))
    for cb in more_cbs:
        await app.feed(callback_update(uid, cb))
    await app.feed(message_update(uid, text))


async def _only_ann(app) -> Announcement:
    async with app.sm() as s:
        return (await s.scalars(select(Announcement).order_by(Announcement.id.desc()))).first()


# ---------- كتابة واعتماد ----------


async def test_student_cannot_write_announcement(app):
    await _student(app, S1, 4)
    await app.feed(message_update(S1, "/announce"))
    assert any("للعمادة" in t for t in texts_to(app, S1))
    await app.feed(callback_update(S1, OffCB(a="sc", v=0)))  # زر مزوّر
    await app.feed(message_update(S1, "نص"))
    assert await _only_ann(app) is None


async def test_admin_announcement_needs_approval_then_reaches_all_students(app):
    await _student(app, S1, 4)
    await _student(app, S2, 1)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    ann = await _only_ann(app)
    assert ann.status == ANN_PENDING
    assert not official_to(app, S1)  # لا شيء قبل الاعتماد
    # وصل طلب الاعتماد لمجموعة/خاص الأدمن (لا مجموعة عمادة)
    assert any("بانتظار الاعتماد" in t for t in texts_to(app, ADMIN))
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    for uid in (S1, S2):
        got = official_to(app, uid)
        assert len(got) == 1 and "كلية الهندسة المعلوماتية" in got[0] and "غداً لا دوام" in got[0]
    ann = await _only_ann(app)
    assert ann.status == ANN_PUBLISHED and ann.approved_by == ADMIN and ann.sent_count >= 2
    assert any("نُشر إعلانك" in t for t in texts_to(app, ADMIN))


async def test_double_approval_sends_once(app):
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    ann = await _only_ann(app)
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    assert len(official_to(app, S1)) == 1
    assert any("معالجة" in a for a in app.session.alerts())


async def test_with_dean_group_admin_cannot_approve_but_dean_can(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _staff(app, DEAN, "dean", "أ.د. عميد الكلية")
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    ann = await _only_ann(app)
    assert any("بانتظار الاعتماد" in t for t in texts_to(app, DEAN_GROUP))
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    assert not official_to(app, S1)
    assert any("للعميد" in a for a in app.session.alerts())
    await app.feed(callback_update(DEAN, OffCB(a="ok", id=ann.id)))
    assert len(official_to(app, S1)) == 1
    assert (await _only_ann(app)).approved_by == DEAN


async def test_doctor_and_student_cannot_approve(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _staff(app, DOCTOR, "doctor", "د. أحمد")
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    ann = await _only_ann(app)
    for uid in (DOCTOR, S1):
        await app.feed(callback_update(uid, OffCB(a="ok", id=ann.id)))
    assert (await _only_ann(app)).status == ANN_PENDING
    assert not official_to(app, S1)


async def test_dean_authored_announcement_publishes_immediately(app):
    await _staff(app, DEAN, "dean", "أ.د. عميد الكلية")
    await _student(app, S1, 4)
    await _write(app, DEAN, OffCB(a="sc", v=0), text="اجتماع مع الطلاب الخميس")
    assert len(official_to(app, S1)) == 1
    assert (await _only_ann(app)).approved_by == DEAN


async def test_reject_notifies_author_and_sends_nothing(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _staff(app, HEAD, "head", "د. رئيس القسم")
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    ann = await _only_ann(app)
    await app.feed(callback_update(HEAD, OffCB(a="no", id=ann.id)))
    assert (await _only_ann(app)).status == ANN_REJECTED
    assert not official_to(app, S1)
    assert any("لم تعتمد" in t for t in texts_to(app, ADMIN))


# ---------- النطاق ----------


async def test_year_scope_only_that_year(app):
    await _student(app, S1, 4)
    await _student(app, S2, 1)
    await _write(app, ADMIN, OffCB(a="sc", v=1), OffCB(a="yr", id=1, v=4))
    ann = await _only_ann(app)
    assert ann.scope == "year" and ann.target == 4
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    assert len(official_to(app, S1)) == 1 and not official_to(app, S2)


async def test_subject_scope_only_subscribers(app):
    subj = await _subject(app)
    await _student(app, S1, 4, subject=subj)
    await _student(app, S3, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=2), OffCB(a="yr", id=2, v=subj.year or 4), OffCB(a="sj", id=subj.id))
    ann = await _only_ann(app)
    assert ann.scope == "subject" and ann.target == subj.id
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    assert len(official_to(app, S1)) == 1 and not official_to(app, S3)


async def test_faculty_name_stamp_and_html_escape_and_staff_excluded(app):
    await app.ctx.settings.set("faculty_name", "كلية الاختبار <b>")
    await _staff(app, DOCTOR, "doctor", "د. أحمد")
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0), text="<i>x</i> & y")
    ann = await _only_ann(app)
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=ann.id)))
    got = official_to(app, S1)[0]
    assert "كلية الاختبار &lt;b&gt;" in got and "&lt;i&gt;x&lt;/i&gt; &amp; y" in got
    assert not official_to(app, DOCTOR)  # الكادر ليس جمهور الإعلان


async def test_announcement_posts_to_channel_when_configured(app):
    await app.ctx.settings.set("announce_channel_id", -100999)
    await _student(app, S1, 4)
    await _write(app, ADMIN, OffCB(a="sc", v=0))
    await app.feed(callback_update(ADMIN, OffCB(a="ok", id=(await _only_ann(app)).id)))
    assert len(official_to(app, -100999)) == 1


async def test_announcement_length_limit(app):
    await _write(app, ADMIN, OffCB(a="sc", v=0), text="ا" * 3000)
    assert await _only_ann(app) is None


# ---------- الشكاوى ----------


def group_reply(chat_id: int, from_uid: int, reply_to_message_id: int, text: str) -> Update:
    n = next(_ids)
    chat = Chat(id=chat_id, type="supergroup")
    return Update(
        update_id=n,
        message=Message(
            message_id=n, date=datetime.now(), chat=chat, from_user=tg_user(from_uid), text=text,
            reply_to_message=Message(message_id=reply_to_message_id, date=datetime.now(), chat=chat),
        ),
    )


async def _complain(app, uid, text="المكيفات في القاعة 3 معطلة"):
    await app.feed(message_update(uid, texts.BTN_COMPLAINT))
    await app.feed(message_update(uid, text))


async def test_named_complaint_shows_name_to_deanery(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _student(app, S1, 4, name="سارة محمد علي")
    await _complain(app, S1)
    got = [t for t in texts_to(app, DEAN_GROUP) if "شكوى / مقترح" in t]
    assert len(got) == 1 and "سارة محمد علي" in got[0] and "المكيفات" in got[0]
    assert any("وصلت شكواك" in t for t in texts_to(app, S1))


async def test_complaint_has_no_anonymous_option_and_carries_name_and_id(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _staff(app, DEAN, "dean", "أ.د. عميد")
    await _student(app, S1, 4, name="سارة محمد علي")
    await app.feed(message_update(S1, texts.BTN_COMPLAINT))
    prompt = texts_to(app, S1)[-1]
    assert "باسمك ورقمك الجامعي" in prompt and "مجهول" not in " ".join(app.session.last_markup_labels() or [])
    await app.feed(message_update(S1, "المكيفات في القاعة 3 معطلة"))
    got = next(t for t in texts_to(app, DEAN_GROUP) if "شكوى / مقترح" in t)
    assert "سارة محمد علي" in got and str(S1) in got and "مجهول" not in got  # الرقم الجامعي = S1 في _student
    async with app.sm() as s:
        c = await s.scalar(select(Complaint))
        assert c.anonymous is False
    await app.feed(group_reply(DEAN_GROUP, DEAN, c.review_message_id, "سنصلح المكيفات هذا الأسبوع"))
    assert any("سنصلح المكيفات" in t for t in texts_to(app, S1))
    async with app.sm() as s:
        c = await s.scalar(select(Complaint))
        assert c.status == "answered" and c.reply


async def test_old_anonymous_button_now_files_complaint_with_name(app):
    """زر «🕶 مجهولة» في رسائل قديمة لا يجعل الشكوى مجهولة بعد الآن."""
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _student(app, S1, 4, name="سارة محمد علي")
    await app.feed(callback_update(S1, OffCB(a="cp", v=1)))
    await app.feed(message_update(S1, "المكيفات في القاعة 3 معطلة"))
    got = next(t for t in texts_to(app, DEAN_GROUP) if "شكوى / مقترح" in t)
    assert "سارة محمد علي" in got and "مجهول" not in got
    async with app.sm() as s:
        assert (await s.scalar(select(Complaint))).anonymous is False


async def test_unauthorized_reply_to_complaint_is_ignored(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    await _student(app, S1, 4)
    await _student(app, S2, 1)
    await _complain(app, S1)
    async with app.sm() as s:
        c = await s.scalar(select(Complaint))
    await app.feed(group_reply(DEAN_GROUP, S2, c.review_message_id, "رد من طالب"))
    assert not any("رد من طالب" in t for t in texts_to(app, S1))
    async with app.sm() as s:
        assert (await s.scalar(select(Complaint))).status == "open"


async def test_admin_can_answer_complaints_only_without_dean_group(app):
    await _student(app, S1, 4)
    await _complain(app, S1)  # لا مجموعة عمادة: تصل للأدمن
    async with app.sm() as s:
        c = await s.scalar(select(Complaint))
    assert c.review_chat_id == ADMIN
    await app.feed(group_reply(ADMIN, ADMIN, c.review_message_id, "تم النظر"))
    assert any("تم النظر" in t for t in texts_to(app, S1))


async def test_complaint_daily_limit(app):
    await _student(app, S1, 4)
    for i in range(3):
        await _complain(app, S1, text=f"شكوى رقم {i} بتفاصيل")
    await app.feed(message_update(S1, texts.BTN_COMPLAINT))
    await app.feed(callback_update(S1, OffCB(a="cp", v=0)))
    assert any("الحد اليومي" in a for a in app.session.alerts())
    async with app.sm() as s:
        assert len((await s.scalars(select(Complaint))).all()) == 3


async def test_unapproved_cannot_file_complaint(app):
    async with app.sm() as s:
        s.add(User(tg_id=S1, full_name="x", university_id="1", status="pending"))
        await s.commit()
    await app.feed(message_update(S1, texts.BTN_COMPLAINT))
    await app.feed(callback_update(S1, OffCB(a="cp", v=0)))
    await app.feed(message_update(S1, "شكوى طويلة نوعاً ما"))
    async with app.sm() as s:
        assert await s.scalar(select(Complaint)) is None


async def test_complaint_html_is_escaped(app):
    await _student(app, S1, 4)
    await _complain(app, S1, text="<b>سيء</b> جداً")
    assert any("&lt;b&gt;سيء&lt;/b&gt;" in t for t in texts_to(app, ADMIN))


# ---------- التقرير والأوامر ----------


async def test_dean_report_content_and_delivery(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    subj = await _subject(app)
    await _staff(app, DOCTOR, "doctor", "د. أحمد الخطيب")
    await _staff(app, 4001, "doctor", "د. سامر العلي")
    async with app.sm() as s:
        await roles.toggle_subject(s, DOCTOR, subj.id)
        s.add(CourseMaterial(subject_id=subj.id, uploader_id=DOCTOR, title="t", tg_file_id="F"))
        await s.commit()
    await _student(app, S1, 4, subject=subj)
    await _complain(app, S1)
    report = await reports.build_dean_report(app.ctx)
    assert "د. أحمد الخطيب: رفع 1 ملف" in report
    assert "لم يرفعوا محتوى" in report and "د. سامر العلي" in report
    assert "شكاوى جديدة: 1" in report and "مفتوحة بلا رد: 1" in report
    assert "سارة" not in report and str(S1) not in report  # لا بيانات شخصية
    await reports.send_weekly_report(app.bot, app.ctx)
    assert any("تقرير العمادة" in t for t in texts_to(app, DEAN_GROUP))


async def test_set_faculty_name_command_admin_only(app):
    await _student(app, S1, 4)
    await app.feed(message_update(S1, "/set_faculty_name كلية مزورة"))
    assert app.ctx.faculty_name == "كلية الهندسة المعلوماتية"
    await app.feed(message_update(ADMIN, "/set_faculty_name كلية الهندسة المعلوماتية - جامعة الاختبار"))
    assert app.ctx.faculty_name == "كلية الهندسة المعلوماتية - جامعة الاختبار"
