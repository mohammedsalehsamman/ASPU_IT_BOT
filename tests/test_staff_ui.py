"""واجهة الكادر بالأزرار الثابتة، الأدوار (عميد، نائب، رئيس دائرة، دكتور، معيد)، والرفع المباشر."""

from __future__ import annotations

import pytest
from aiogram.methods import SendMessage
from aiogram.types import ReplyKeyboardMarkup
from sqlalchemy import select

from bot import texts
from bot.callbacks import StaffCB, TchCB
from bot.db.models import (
    APPROVED,
    DEAN_ROLES,
    ROLE_ASSISTANT,
    ROLE_DEAN,
    ROLE_DOCTOR,
    ROLE_HEAD,
    ROLE_VICE_DEAN,
    STAFF_ROLES,
    CourseMaterial,
    StaffInvite,
    Subject,
    User,
)
from bot.keyboards import main_menu
from bot.services import roles
from tests.fakes import build_app, callback_update, document_update, message_update

ADMIN = 1000
STUDENT = 2000
DOCTOR, ASSISTANT = 4000, 4100
DEAN, VICE, HEAD = 5000, 5100, 5200


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _student(app, uid=STUDENT):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name="سارة محمد علي", university_id=str(uid), year=4, status=APPROVED))
        await s.commit()


async def _staff(app, uid, role, name="د. أحمد الخطيب", subjects=()):
    async with app.sm() as s:
        inv = await roles.create_invite(s, role, name, ADMIN)
        await roles.redeem_invite(s, inv.token, uid, f"u{uid}", name)
        for subj in subjects:
            await roles.toggle_subject(s, uid, subj.id)


def _labels(kb: ReplyKeyboardMarkup) -> list[str]:
    return [b.text for row in kb.keyboard for b in row]


def _last_keyboard(app, uid) -> list[str]:
    for m in reversed(app.session.calls):
        if isinstance(m, SendMessage) and m.chat_id == uid and isinstance(m.reply_markup, ReplyKeyboardMarkup):
            return _labels(m.reply_markup)
    return []


def _texts(app, uid) -> list[str]:
    return app.session.texts_to(uid)


# ---------- لوحات المفاتيح ----------


def test_keyboard_per_role():
    student = _labels(main_menu())
    assert texts.BTN_MY in student and texts.BTN_COMPLAINT in student
    assert not set(student) & set(texts.TEACHER_BUTTONS) and not set(student) & set(texts.DEAN_BUTTONS)
    for role in (ROLE_DOCTOR, ROLE_ASSISTANT):
        kb = _labels(main_menu(role=role))
        assert set(texts.TEACHER_BUTTONS) <= set(kb) and texts.BTN_TIMETABLE in kb
        assert not set(kb) & set(texts.DEAN_BUTTONS) and texts.BTN_MY not in kb
    for role in DEAN_ROLES:
        kb = _labels(main_menu(role=role))
        assert set(texts.DEAN_BUTTONS) <= set(kb) and not set(kb) & set(texts.TEACHER_BUTTONS)
    assert texts.BTN_ADMIN in _labels(main_menu(True, ROLE_DEAN))
    assert len(set(texts.TEACHER_BUTTONS) | set(texts.DEAN_BUTTONS)) == 13  # لا تكرار بين النصوص


async def test_start_and_invite_show_the_role_keyboard(app):
    subj = await _subject(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
    await app.feed(message_update(DOCTOR, f"/start staff_{inv.token}"))
    assert texts.BTN_T_UPLOAD in _last_keyboard(app, DOCTOR)
    assert any("إرسال أي ملف هنا مباشرة" in t for t in _texts(app, DOCTOR))
    await _staff(app, DEAN, ROLE_DEAN, "أ.د. العميد")
    await app.feed(message_update(DEAN, "/start"))
    assert texts.BTN_D_COMPLAINTS in _last_keyboard(app, DEAN)
    await _student(app)
    await app.feed(message_update(STUDENT, "/start"))
    assert texts.BTN_MY in _last_keyboard(app, STUDENT) and texts.BTN_T_UPLOAD not in _last_keyboard(app, STUDENT)
    await app.feed(message_update(DOCTOR, "/cancel"))
    assert texts.BTN_T_UPLOAD in _last_keyboard(app, DOCTOR)
    assert subj is not None


# ---------- أزرار الدكتور ----------


async def test_single_subject_goes_straight_to_each_action(app):
    subj = await _subject(app)
    await _staff(app, DOCTOR, ROLE_DOCTOR, subjects=[subj])
    expected = {
        texts.BTN_T_ANNOUNCE: "اكتب نص الإعلان",
        texts.BTN_T_CANCEL: "اكتب تفاصيل الإلغاء",  # بلا برنامج أسبوعي: الإعلان النصي
        texts.BTN_T_HW: "وظيفة جديدة لمادة",
        texts.BTN_T_SUBMISSIONS: "لا توجد وظائف",
        texts.BTN_T_UPLOAD: "أرسل الملف الآن",
    }
    for button, text in expected.items():
        await app.feed(message_update(DOCTOR, button))
        assert text in _texts(app, DOCTOR)[-1], button
    # آخر زر (رفع) ترك الدكتور بانتظار الملف: يكمل الرفع
    await app.feed(document_update(DOCTOR, "lec1.pdf"))
    await app.feed(message_update(DOCTOR, "المحاضرة الأولى"))
    async with app.sm() as s:
        m = await s.scalar(select(CourseMaterial))
        assert m.subject_id == subj.id and m.title == "المحاضرة الأولى"


async def test_two_subjects_show_a_picker_with_the_real_actions(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    await _staff(app, ASSISTANT, ROLE_ASSISTANT, "م. سارة", subjects=[subj, other])
    await app.feed(message_update(ASSISTANT, texts.BTN_T_ANNOUNCE))
    assert "لأي مادة الإعلان" in _texts(app, ASSISTANT)[-1]
    labels = app.session.last_markup_labels()
    assert len(labels) == 2
    await app.feed(callback_update(ASSISTANT, TchCB(a="ann", sid=other.id)))
    assert "اكتب نص الإعلان" in _texts(app, ASSISTANT)[-1]


async def test_doctor_without_subjects_is_told_so(app):
    await _staff(app, DOCTOR, ROLE_DOCTOR)
    await app.feed(message_update(DOCTOR, texts.BTN_T_UPLOAD))
    assert "لم تُعيَّن لك مواد" in _texts(app, DOCTOR)[-1]


async def test_my_subjects_and_contact_settings_buttons(app):
    subj = await _subject(app)
    await _staff(app, DOCTOR, ROLE_DOCTOR, subjects=[subj])
    await app.feed(message_update(DOCTOR, texts.BTN_T_SUBJECTS))
    assert "لوحة الكادر" in _texts(app, DOCTOR)[-1]
    await app.feed(message_update(DOCTOR, texts.BTN_T_CONTACT))
    assert "إعدادات التواصل" in _texts(app, DOCTOR)[-1]
    await app.feed(callback_update(DOCTOR, TchCB(a="acc", p=1)))
    edited = [c for c in app.session.calls if type(c).__name__ == "EditMessageText"]
    assert "إعدادات التواصل" in edited[-1].text and any("متوقف" in b for b in app.session.last_markup_labels())


async def test_student_typing_a_staff_button_gets_nothing_from_staff(app):
    subj = await _subject(app)
    await _student(app)
    for button in (*texts.TEACHER_BUTTONS, *texts.DEAN_BUTTONS):
        await app.feed(message_update(STUDENT, button))
    joined = "\n".join(_texts(app, STUDENT))
    for leaked in ("أرسل الملف", "لوحة الكادر", "إعدادات التواصل", "الشكاوى المفتوحة", "لا توجد شكاوى",
                   "تقرير العمادة", "التقويم الأكاديمي", "الكادر</b>", "إعلان رسمي"):
        assert leaked not in joined, leaked
    assert subj is not None


# ---------- الرفع المباشر ----------


async def test_direct_upload_asks_subject_and_rejects_forged_one(app):
    subj, other = await _subject(app), await _subject(app, "RQF104")
    async with app.sm() as s:
        foreign = Subject(drive_id="foreign", code="RQITC999", name="مادة دكتور آخر", year=4)
        s.add(foreign)
        await s.commit()
    await _staff(app, DOCTOR, ROLE_DOCTOR, subjects=[subj, other])
    await app.feed(document_update(DOCTOR, "notes.pdf"))
    assert "لأي مادة هذا الملف" in _texts(app, DOCTOR)[-1]
    await app.feed(callback_update(DOCTOR, TchCB(a="upf", sid=foreign.id)))  # مادة غير معيّنة له
    assert any("غير معيّنة لك" in a for a in app.session.alerts())
    await app.feed(message_update(DOCTOR, "عنوان"))  # ما زال بانتظار اختيار المادة
    async with app.sm() as s:
        assert await s.scalar(select(CourseMaterial)) is None
    await app.feed(callback_update(DOCTOR, TchCB(a="upf", sid=other.id)))
    await app.feed(message_update(DOCTOR, "-"))
    async with app.sm() as s:
        m = await s.scalar(select(CourseMaterial))
        assert m.subject_id == other.id and m.title == "notes"


async def test_direct_upload_single_subject_and_blocked_files(app):
    subj = await _subject(app)
    await _staff(app, DOCTOR, ROLE_DOCTOR, subjects=[subj])
    await app.feed(document_update(DOCTOR, "virus.exe"))
    assert "غير مسموح" in _texts(app, DOCTOR)[-1]
    await app.feed(document_update(DOCTOR, "lab.pdf"))
    assert "أرسل <b>عنواناً</b>" in _texts(app, DOCTOR)[-1]
    await app.feed(message_update(DOCTOR, "العملي 1"))
    async with app.sm() as s:
        assert (await s.scalar(select(CourseMaterial))).subject_id == subj.id


async def test_student_document_is_not_published(app):
    await _student(app)
    await app.feed(document_update(STUDENT, "x.pdf"))
    async with app.sm() as s:
        assert await s.scalar(select(CourseMaterial)) is None


# ---------- أزرار العمادة ----------


@pytest.mark.parametrize("role", [ROLE_DEAN, ROLE_VICE_DEAN, ROLE_HEAD])
async def test_deanship_buttons_open_their_screens(app, role):
    await _staff(app, DEAN, role, "أ.د. العمادة")
    expected = {
        texts.BTN_D_ANNOUNCE: "لمن يُوجَّه",
        texts.BTN_D_COMPLAINTS: "لا توجد شكاوى مفتوحة",
        texts.BTN_D_STAFF: "الكادر",
        texts.BTN_D_CALENDAR: "التقويم الأكاديمي",
        texts.BTN_D_SURVEYS: "استبيانات تقييم المقررات",
        texts.BTN_D_REPORT: "تقرير العمادة",
    }
    for button, text in expected.items():
        await app.feed(message_update(DEAN, button))
        assert text in _texts(app, DEAN)[-1], button


async def test_doctor_cannot_use_deanship_buttons(app):
    await _staff(app, DOCTOR, ROLE_DOCTOR)
    for button in texts.DEAN_BUTTONS:
        await app.feed(message_update(DOCTOR, button))
    joined = "\n".join(_texts(app, DOCTOR))
    assert "لمن يُوجَّه" not in joined and "تقرير العمادة" not in joined and "الشكاوى المفتوحة" not in joined


# ---------- الأدوار ----------


def test_roles_are_dean_vice_head_doctor_assistant_only():
    assert set(STAFF_ROLES) == {ROLE_DEAN, ROLE_VICE_DEAN, ROLE_HEAD, ROLE_DOCTOR, ROLE_ASSISTANT}
    assert set(roles.ROLE_LABELS) == set(STAFF_ROLES)
    assert not any("مندوب" in label for label in roles.ROLE_LABELS.values())
    for role in DEAN_ROLES:
        assert roles.PERMS[role] == roles.PERMS[ROLE_DEAN]
    assert roles.role_label("rep") == "👤 كادر" and not roles.has_perm("rep", "material.upload")
    assert roles.GROUP_ADMIN_ROLES == {ROLE_DOCTOR, ROLE_ASSISTANT}


@pytest.mark.parametrize("role", [ROLE_DEAN, ROLE_VICE_DEAN, ROLE_HEAD])
async def test_deanship_invites_only_doctors_and_assistants(app, role):
    await _staff(app, DEAN, role, "أ.د. العمادة")
    await app.feed(callback_update(DEAN, StaffCB(a="new")))
    labels = app.session.last_markup_labels()
    assert roles.ROLE_LABELS[ROLE_DOCTOR] in labels and roles.ROLE_LABELS[ROLE_ASSISTANT] in labels
    for r in DEAN_ROLES:
        assert roles.ROLE_LABELS[r] not in labels
    # زر مزوّر لدعوة نائب عميد يُرفض في الخادم
    vice_index = list(roles.ROLE_LABELS).index(ROLE_VICE_DEAN)
    await app.feed(callback_update(DEAN, StaffCB(a="role", v=vice_index)))
    await app.feed(message_update(DEAN, "د. مزوّر"))
    async with app.sm() as s:
        forged = select(StaffInvite).where(StaffInvite.role == ROLE_VICE_DEAN, StaffInvite.created_by == DEAN)
        assert await s.scalar(forged) is None


async def test_admin_can_invite_vice_dean_and_head(app):
    for role in (ROLE_VICE_DEAN, ROLE_HEAD):
        await app.feed(callback_update(ADMIN, StaffCB(a="role", v=list(roles.ROLE_LABELS).index(role))))
        await app.feed(message_update(ADMIN, f"أ.د. {role}"))
    async with app.sm() as s:
        got = {i.role for i in (await s.scalars(select(StaffInvite))).all()}
    assert got == {ROLE_VICE_DEAN, ROLE_HEAD}
