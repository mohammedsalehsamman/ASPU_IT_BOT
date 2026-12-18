"""أدوات الدكتور: رفع المحتوى، الإعلانات، وتواصل الطلاب معه (عبر البوت أو مباشرة)."""

from __future__ import annotations

import itertools
from datetime import datetime

import pytest
from aiogram.methods import CopyMessage, SendDocument
from aiogram.types import Chat, Message, Update
from sqlalchemy import select

from bot.callbacks import MyCB, SubjCB, TchCB
from bot.db.models import (
    APPROVED,
    ROLE_DOCTOR,
    CourseGroup,
    CourseMaterial,
    RelayLink,
    StaffPrefs,
    Subject,
    User,
    UserSubject,
)
from bot.services import roles, teaching
from tests.fakes import (
    build_app,
    callback_update,
    document_update,
    message_update,
    tg_user,
)

ADMIN = 1000
STUDENT = 2000
OTHER = 3000
DOCTOR = 4000
GROUP = -1001234567890
_ids = itertools.count(70_000)


@pytest.fixture
async def app(tmp_path):
    teaching._last_relay.clear()
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _student(app, uid=STUDENT, name="سارة محمد علي", subscribe: Subject | None = None):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=4, status=APPROVED, username=f"u{uid}"))
        if subscribe:
            s.add(UserSubject(user_id=uid, subject_id=subscribe.id))
        await s.commit()


async def _teacher(app, subject: Subject, uid=DOCTOR, role=ROLE_DOCTOR, name="د. أحمد الخطيب", username="doc"):
    async with app.sm() as s:
        inv = await roles.create_invite(s, role, name, ADMIN)
        await roles.redeem_invite(s, inv.token, uid, username, "Doc")
        await roles.toggle_subject(s, uid, subject.id)


def reply_update(uid: int, reply_to_message_id: int, text: str) -> Update:
    n = next(_ids)
    chat = Chat(id=uid, type="private")
    return Update(
        update_id=n,
        message=Message(
            message_id=n, date=datetime.now(), chat=chat, from_user=tg_user(uid), text=text,
            reply_to_message=Message(message_id=reply_to_message_id, date=datetime.now(), chat=chat),
        ),
    )


def calls(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


def texts_to(app, chat_id):
    return app.session.texts_to(chat_id)


async def _relay_message_id(app, chat_id: int) -> int:
    async with app.sm() as s:
        row = (await s.scalars(select(RelayLink).where(RelayLink.chat_id == chat_id).order_by(RelayLink.message_id.desc()))).first()
        return row.message_id


# ---------- لوحة الكادر ----------


async def test_staff_panel_lists_only_assigned_subjects(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _teacher(app, subj)
    await app.feed(message_update(DOCTOR, "/staff"))
    labels = app.session.last_markup_labels()
    assert any("قواعد معطيات" in b for b in labels)
    assert not any("رياضيات" in b for b in labels)
    assert other.id != subj.id


async def test_student_cannot_open_staff_panel(app):
    subj = await _subject(app)
    await _student(app)
    await app.feed(message_update(STUDENT, "/staff"))
    assert not any("لوحة الكادر" in t for t in texts_to(app, STUDENT))
    # ولا يمكنه تزوير زر الرفع
    await app.feed(callback_update(STUDENT, TchCB(a="up", sid=subj.id)))
    assert not any("أرسل الملف" in t for t in texts_to(app, STUDENT))


async def test_dean_role_has_no_teaching_tools(app):
    subj = await _subject(app)
    await _teacher(app, subj, uid=DOCTOR, role="dean", name="أ.د. عميد")
    await app.feed(message_update(DOCTOR, "/staff"))
    assert not any("لوحة الكادر" in t for t in texts_to(app, DOCTOR))


# ---------- رفع المحتوى ----------


async def test_upload_publishes_notifies_subscribers_and_posts_to_group(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await _student(app, OTHER, "نور حسن علي")  # غير مشترك
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=subj.id, chat_id=GROUP, invite_link="https://t.me/+x"))
        await s.commit()
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=subj.id)))
    await app.feed(document_update(DOCTOR, "lecture1.pdf", file_id="FILE1"))
    await app.feed(message_update(DOCTOR, "المحاضرة الأولى"))
    async with app.sm() as s:
        m = await s.scalar(select(CourseMaterial))
        assert m.title == "المحاضرة الأولى" and m.tg_file_id == "FILE1" and m.uploader_id == DOCTOR
    assert any("معتمد من عمادة الكلية" in t for t in texts_to(app, STUDENT))
    assert not texts_to(app, OTHER)
    sent_docs = calls(app, SendDocument)
    assert [d.chat_id for d in sent_docs] == [GROUP] and sent_docs[0].document == "FILE1"


async def test_upload_title_dash_uses_file_name(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=subj.id)))
    await app.feed(document_update(DOCTOR, "week2.pdf"))
    await app.feed(message_update(DOCTOR, "-"))
    async with app.sm() as s:
        assert (await s.scalar(select(CourseMaterial))).title == "week2"


async def test_upload_blocks_executables(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=subj.id)))
    await app.feed(document_update(DOCTOR, "setup.EXE"))
    await app.feed(message_update(DOCTOR, "عنوان"))  # ما زال ينتظر الملف
    async with app.sm() as s:
        assert await s.scalar(select(CourseMaterial)) is None
    assert any("غير مسموح" in t for t in texts_to(app, DOCTOR))


async def test_cannot_upload_to_unassigned_subject_even_with_forged_button(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _teacher(app, subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=other.id)))
    assert not any("أرسل الملف" in t for t in texts_to(app, DOCTOR))
    await app.feed(document_update(DOCTOR, "x.pdf"))
    await app.feed(message_update(DOCTOR, "عنوان"))
    async with app.sm() as s:
        # الملف التالي يذهب لمادته الوحيدة عبر الرفع المباشر، ولا شيء يصل للمادة المزوّرة
        materials = (await s.scalars(select(CourseMaterial))).all()
        assert all(m.subject_id == subj.id for m in materials)


async def test_assignment_removed_mid_upload_blocks_publish(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=subj.id)))
    await app.feed(document_update(DOCTOR, "x.pdf"))
    async with app.sm() as s:
        await roles.toggle_subject(s, DOCTOR, subj.id)  # أُلغي التعيين
    await app.feed(message_update(DOCTOR, "عنوان"))
    async with app.sm() as s:
        assert await s.scalar(select(CourseMaterial)) is None


async def test_slash_command_cancels_upload(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="up", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "/cancel"))
    await app.feed(document_update(DOCTOR, "x.pdf"))
    async with app.sm() as s:
        assert await s.scalar(select(CourseMaterial)) is None


async def test_student_sees_and_downloads_material(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    async with app.sm() as s:
        s.add(CourseMaterial(subject_id=subj.id, uploader_id=DOCTOR, title="مراجعة", tg_file_id="FILE9", file_name="r.pdf"))
        await s.commit()
        mid = (await s.scalar(select(CourseMaterial))).id
    await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
    assert any("من الدكتور (1)" in b for b in app.session.last_markup_labels())
    await app.feed(callback_update(STUDENT, TchCB(a="list", sid=subj.id)))
    assert any("مراجعة" in b for b in app.session.last_markup_labels())
    await app.feed(callback_update(STUDENT, TchCB(a="get", id=mid)))
    doc = calls(app, SendDocument)[-1]
    assert doc.chat_id == STUDENT and doc.document == "FILE9"
    async with app.sm() as s:
        assert (await s.get(CourseMaterial, mid)).downloads == 1


async def test_unapproved_user_cannot_download_material(app):
    subj = await _subject(app)
    async with app.sm() as s:
        s.add(CourseMaterial(subject_id=subj.id, uploader_id=DOCTOR, title="t", tg_file_id="F"))
        s.add(User(tg_id=OTHER, full_name="x", university_id="1", status="pending"))
        await s.commit()
        mid = (await s.scalar(select(CourseMaterial))).id
    await app.feed(callback_update(OTHER, TchCB(a="get", id=mid)))
    assert not calls(app, SendDocument)


async def test_teacher_can_delete_own_subject_material_only(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _teacher(app, subj)
    async with app.sm() as s:
        s.add(CourseMaterial(subject_id=subj.id, uploader_id=DOCTOR, title="mine", tg_file_id="A"))
        s.add(CourseMaterial(subject_id=other.id, uploader_id=ADMIN, title="foreign", tg_file_id="B"))
        await s.commit()
        mine, foreign = [m.id for m in (await s.scalars(select(CourseMaterial).order_by(CourseMaterial.id))).all()]
    await app.feed(callback_update(DOCTOR, TchCB(a="del", id=foreign, sid=other.id)))
    await app.feed(callback_update(DOCTOR, TchCB(a="del", id=mine, sid=subj.id)))
    async with app.sm() as s:
        assert await s.get(CourseMaterial, foreign) is not None
        assert await s.get(CourseMaterial, mine) is None


# ---------- الإعلانات ----------


async def test_announcement_goes_to_subscribers_even_with_notifications_off(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    async with app.sm() as s:
        (await s.get(User, STUDENT)).notify_new_files = False
        await s.commit()
    await _student(app, OTHER, "نور حسن علي")  # غير مشترك
    await app.feed(callback_update(DOCTOR, TchCB(a="cx", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "محاضرة الأحد ملغاة وتُعوَّض الثلاثاء"))
    assert not texts_to(app, STUDENT)  # لا يُرسل قبل التأكيد
    await app.feed(callback_update(DOCTOR, TchCB(a="annok")))
    got = texts_to(app, STUDENT)
    assert len(got) == 1 and "إلغاء / تأجيل محاضرة" in got[0] and "تُعوَّض الثلاثاء" in got[0]
    assert "د. أحمد الخطيب ✅" in got[0]
    assert not texts_to(app, OTHER)


async def test_announcement_cancel_sends_nothing(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="ann", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "نص"))
    await app.feed(callback_update(DOCTOR, TchCB(a="cancel")))
    await app.feed(callback_update(DOCTOR, TchCB(a="annok")))  # زر قديم بعد الإلغاء
    assert not texts_to(app, STUDENT)


async def test_announcement_html_is_escaped_and_posted_in_group(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=subj.id, chat_id=GROUP, invite_link="x"))
        await s.commit()
    await app.feed(callback_update(DOCTOR, TchCB(a="ann", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "<b>x</b> & y"))
    await app.feed(callback_update(DOCTOR, TchCB(a="annok")))
    got = texts_to(app, GROUP)
    assert len(got) == 1 and "&lt;b&gt;x&lt;/b&gt; &amp; y" in got[0]


async def test_forged_announce_for_other_subject_is_denied(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=other)
    await app.feed(callback_update(DOCTOR, TchCB(a="ann", sid=other.id)))
    await app.feed(message_update(DOCTOR, "نص"))
    await app.feed(callback_update(DOCTOR, TchCB(a="annok")))
    assert not texts_to(app, STUDENT)


# ---------- التواصل ----------


async def test_student_messages_doctor_and_conversation_flows_both_ways(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    await app.feed(message_update(STUDENT, "دكتور هل الواجب فردي؟"))
    got = texts_to(app, DOCTOR)
    assert any("رسالة من طالب" in t and "سارة محمد علي" in t for t in got)
    assert calls(app, CopyMessage)[-1].chat_id == DOCTOR
    assert any("وصلت رسالتك" in t for t in texts_to(app, STUDENT))

    # الدكتور يرد بـ Reply فيصل الطالب باسم الدكتور الرسمي
    await app.feed(reply_update(DOCTOR, await _relay_message_id(app, DOCTOR), "نعم فردي"))
    assert any("رد من د. أحمد الخطيب" in t for t in texts_to(app, STUDENT))
    assert calls(app, CopyMessage)[-1].chat_id == STUDENT

    # والطالب يرد على الرد فيصل الدكتور
    await app.feed(reply_update(STUDENT, await _relay_message_id(app, STUDENT), "شكراً"))
    assert calls(app, CopyMessage)[-1].chat_id == DOCTOR
    assert len([t for t in texts_to(app, DOCTOR) if "رسالة من طالب" in t]) == 2


async def test_doctor_username_is_never_shown_in_relay_mode(app):
    subj = await _subject(app)
    await _teacher(app, subj, username="secretdoc")
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
    buttons = [b for m in app.session.calls for kb in [getattr(m, "reply_markup", None)] if kb
               for row in kb.inline_keyboard for b in row]
    assert any("راسل" in b.text for b in buttons)
    assert not any(b.url and "secretdoc" in b.url for b in buttons)


async def test_direct_and_both_modes_show_url_button(app):
    subj = await _subject(app)
    await _teacher(app, subj, username="drahmad")
    await _student(app, STUDENT, subscribe=subj)

    async def buttons():
        await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
        kb = [m.reply_markup for m in app.session.calls if getattr(m, "reply_markup", None)][-1]
        return [b for row in kb.inline_keyboard for b in row]

    async with app.sm() as s:
        prefs = await teaching.get_prefs(s, DOCTOR)
        prefs.contact_mode = "direct"
        await s.commit()
    bs = await buttons()
    assert any(b.url == "https://t.me/drahmad" for b in bs) and not any("راسل" in b.text for b in bs)

    async with app.sm() as s:
        (await s.get(StaffPrefs, DOCTOR)).contact_mode = "both"
        await s.commit()
    bs = await buttons()
    assert any(b.url == "https://t.me/drahmad" for b in bs) and any("راسل" in b.text for b in bs)


async def test_direct_mode_without_username_falls_back_to_relay(app):
    subj = await _subject(app)
    await _teacher(app, subj, username=None)
    await _student(app, STUDENT, subscribe=subj)
    async with app.sm() as s:
        (await teaching.get_prefs(s, DOCTOR)).contact_mode = "direct"
        await s.commit()
    await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
    kb = [m.reply_markup for m in app.session.calls if getattr(m, "reply_markup", None)][-1]
    assert any("راسل" in b.text for row in kb.inline_keyboard for b in row)


async def test_doctor_can_stop_receiving_messages(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(DOCTOR, TchCB(a="acc")))  # إيقاف الاستقبال
    await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
    kb = [m.reply_markup for m in app.session.calls if getattr(m, "reply_markup", None)][-1]
    assert not any("راسل" in b.text for row in kb.inline_keyboard for b in row)
    # ولو زُوّر الزر لا تصل رسالته
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    await app.feed(message_update(STUDENT, "مرحبا"))
    assert not any("رسالة من طالب" in t for t in texts_to(app, DOCTOR))
    assert any("أوقف استقبال" in a for a in app.session.alerts())


async def test_relay_cooldown_between_new_messages(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    await app.feed(message_update(STUDENT, "الأولى"))
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    assert any("انتظر" in a for a in app.session.alerts())
    await app.feed(message_update(STUDENT, "الثانية"))  # بلا حالة: بحث عادي لا مراسلة
    assert len([t for t in texts_to(app, DOCTOR) if "رسالة من طالب" in t]) == 1


async def test_student_cannot_message_unassigned_staff(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=other)
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=other.id)))
    await app.feed(message_update(STUDENT, "مرحبا"))
    assert not any("رسالة من طالب" in t for t in texts_to(app, DOCTOR))


async def test_dean_cannot_be_messaged_as_a_teacher(app):
    subj = await _subject(app)
    await _teacher(app, subj, uid=DOCTOR, role="dean", name="أ.د. عميد")
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    await app.feed(message_update(STUDENT, "مرحبا"))
    assert not any("رسالة من طالب" in t for t in texts_to(app, DOCTOR))


async def test_doctor_reply_to_banned_student_is_not_delivered(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(callback_update(STUDENT, TchCB(a="msg", id=DOCTOR, sid=subj.id)))
    await app.feed(message_update(STUDENT, "سؤال"))
    async with app.sm() as s:
        (await s.get(User, STUDENT)).status = "banned"
        await s.commit()
    before = len(calls(app, CopyMessage))
    await app.feed(reply_update(DOCTOR, await _relay_message_id(app, DOCTOR), "جواب"))
    assert len(calls(app, CopyMessage)) == before


async def test_reply_to_unrelated_message_is_ignored_by_relay(app):
    subj = await _subject(app)
    await _student(app, STUDENT, subscribe=subj)
    await app.feed(reply_update(STUDENT, 999_999, "مرحبا"))
    assert not calls(app, CopyMessage)


async def test_toggle_contact_mode_cycles(app):
    subj = await _subject(app)
    await _teacher(app, subj)
    for expected in ("direct", "both", "relay"):
        await app.feed(callback_update(DOCTOR, TchCB(a="mode")))
        async with app.sm() as s:
            assert (await s.get(StaffPrefs, DOCTOR)).contact_mode == expected


async def test_my_subjects_toggle_unaffected_by_teaching_buttons(app):
    subj = await _subject(app)
    await _student(app)
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))
    async with app.sm() as s:
        assert await s.get(UserSubject, (STUDENT, subj.id)) is not None
