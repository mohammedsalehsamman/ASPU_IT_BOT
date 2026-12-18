"""لوحة العمادة: الصلاحيات، إدارة الكادر بحدود العمادة، الشكاوى، والتقويم الأكاديمي."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from aiogram.methods import EditMessageText, SendMessage
from sqlalchemy import select

from bot import texts
from bot.callbacks import CalCB, DeanCB, StaffCB
from bot.db.models import (
    APPROVED,
    ROLE_DEAN,
    ROLE_DOCTOR,
    ROLE_HEAD,
    CalendarEvent,
    Complaint,
    Staff,
    StaffInvite,
    Subject,
    SubjectStaff,
    User,
)
from bot.services import academic, roles
from bot.services.exams import now_local
from tests.fakes import build_app, callback_update, message_update

ADMIN = 1000
STUDENT = 2000
STUDENT_Y3 = 2001
DEAN = 5000
HEAD = 5001
DOCTOR = 4000
DEAN_GROUP = -100777


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    async with a.sm() as s:
        s.add(User(tg_id=STUDENT, full_name="سارة محمد علي", university_id="2000", year=4, status=APPROVED))
        s.add(User(tg_id=STUDENT_Y3, full_name="علي حسن", university_id="2001", year=3, status=APPROVED))
        people = ((DEAN, ROLE_DEAN, "أ.د. العميد"), (HEAD, ROLE_HEAD, "د. رئيس القسم"), (DOCTOR, ROLE_DOCTOR, "د. أحمد"))
        for uid, _, name in people:
            s.add(User(tg_id=uid, full_name=name, university_id="staff", status=APPROVED))
        await s.flush()  # لا علاقة ORM بين الجدولين: المستخدم أولاً ثم الكادر
        for uid, role, name in people:
            s.add(Staff(tg_id=uid, role=role, official_name=name))
        await s.commit()
    yield a
    await a.close()


def texts_to(app, uid):
    return app.session.texts_to(uid)


def last_screen(app) -> str:
    for m in reversed(app.session.calls):
        if isinstance(m, (EditMessageText, SendMessage)):
            return m.text
    return ""


# ---------- الدخول ----------


async def test_dean_and_admin_open_panel_student_and_doctor_cannot(app):
    await app.feed(message_update(DEAN, "/dean"))
    assert "لوحة العمادة" in texts_to(app, DEAN)[-1]
    await app.feed(message_update(ADMIN, "/dean"))
    assert "لوحة العمادة" in texts_to(app, ADMIN)[-1]
    for uid in (STUDENT, DOCTOR):
        await app.feed(message_update(uid, "/dean"))
        assert not any("لوحة العمادة" in t for t in texts_to(app, uid))


async def test_doctor_cannot_use_staff_management_callbacks(app):
    await app.feed(callback_update(DOCTOR, StaffCB(a="menu")))
    await app.feed(callback_update(DOCTOR, StaffCB(a="delyes", id=HEAD)))
    async with app.sm() as s:
        assert await s.get(Staff, HEAD) is not None
    assert not any("الكادر" in (t or "") for t in texts_to(app, DOCTOR))


# ---------- الكادر بحدود العمادة ----------


async def test_dean_sees_only_manageable_roles_when_inviting(app):
    await app.feed(callback_update(DEAN, StaffCB(a="new")))
    labels = app.session.last_markup_labels()
    assert roles.ROLE_LABELS[ROLE_DOCTOR] in labels
    assert roles.ROLE_LABELS[ROLE_DEAN] not in labels and roles.ROLE_LABELS[ROLE_HEAD] not in labels


async def test_dean_cannot_forge_dean_invite(app):
    dean_index = list(roles.ROLE_LABELS).index(ROLE_DEAN)
    await app.feed(callback_update(DEAN, StaffCB(a="role", v=dean_index)))
    await app.feed(message_update(DEAN, "د. منتحل صفة"))
    async with app.sm() as s:
        assert not (await s.scalars(select(StaffInvite))).all()
    assert any("صلاحية إدارة البوت" in a for a in app.session.alerts())


async def test_dean_invites_doctor(app):
    doctor_index = list(roles.ROLE_LABELS).index(ROLE_DOCTOR)
    await app.feed(callback_update(DEAN, StaffCB(a="role", v=doctor_index)))
    await app.feed(message_update(DEAN, "د. خالد الأحمد"))
    async with app.sm() as s:
        inv = (await s.scalars(select(StaffInvite))).one()
    assert inv.role == ROLE_DOCTOR and inv.created_by == DEAN
    assert "start=staff_" in texts_to(app, DEAN)[-1]


async def test_admin_can_still_invite_a_dean(app):
    dean_index = list(roles.ROLE_LABELS).index(ROLE_DEAN)
    await app.feed(callback_update(ADMIN, StaffCB(a="role", v=dean_index)))
    await app.feed(message_update(ADMIN, "أ.د. عميد جديد"))
    async with app.sm() as s:
        assert (await s.scalars(select(StaffInvite))).one().role == ROLE_DEAN


async def test_dean_cannot_remove_head_but_can_remove_doctor(app):
    await app.feed(callback_update(DEAN, StaffCB(a="delyes", id=HEAD)))
    await app.feed(callback_update(DEAN, StaffCB(a="delyes", id=DOCTOR)))
    async with app.sm() as s:
        assert await s.get(Staff, HEAD) is not None
        assert await s.get(Staff, DOCTOR) is None


async def test_dean_assigns_subject_to_doctor_but_not_to_head(app):
    async with app.sm() as s:
        subject = await s.scalar(select(Subject).where(Subject.code == "RQITC732"))
    await app.feed(callback_update(DEAN, StaffCB(a="tg", id=DOCTOR, v=subject.id)))
    await app.feed(callback_update(DEAN, StaffCB(a="tg", id=HEAD, v=subject.id)))
    async with app.sm() as s:
        assert await s.get(SubjectStaff, (subject.id, DOCTOR)) is not None
        assert await s.get(SubjectStaff, (subject.id, HEAD)) is None


async def test_head_card_has_no_actions_for_dean(app):
    await app.feed(callback_update(DEAN, StaffCB(a="card", id=HEAD)))
    labels = app.session.last_markup_labels()
    assert "🗑 إزالة من الكادر" not in labels
    await app.feed(callback_update(DEAN, StaffCB(a="card", id=DOCTOR)))
    assert "🗑 إزالة من الكادر" in app.session.last_markup_labels()


async def test_staff_menu_back_button_matches_viewer(app):
    await app.feed(callback_update(DEAN, StaffCB(a="menu")))
    assert "🔙 لوحة العمادة" in app.session.last_markup_labels()
    await app.feed(callback_update(ADMIN, StaffCB(a="menu")))
    assert "🔙 لوحة الإدارة" in app.session.last_markup_labels()


# ---------- الشكاوى ----------


async def _complaint(app, anonymous=False) -> int:
    async with app.sm() as s:
        c = Complaint(user_id=STUDENT, anonymous=anonymous, text="القاعة 3 بلا تكييف")
        s.add(c)
        await s.commit()
        return c.id


async def test_dean_answers_complaint_from_panel(app):
    cid = await _complaint(app)
    await app.feed(callback_update(DEAN, DeanCB(a="cmp")))
    assert any(f"#{cid}" in label for label in app.session.last_markup_labels())
    await app.feed(callback_update(DEAN, DeanCB(a="c", id=cid)))
    assert "سارة" in last_screen(app)
    await app.feed(callback_update(DEAN, DeanCB(a="cr", id=cid)))
    await app.feed(message_update(DEAN, "سيتم إصلاحه هذا الأسبوع"))
    async with app.sm() as s:
        c = await s.get(Complaint, cid)
        assert c.status == "answered" and c.reply == "سيتم إصلاحه هذا الأسبوع"
    assert any("سيتم إصلاحه" in t for t in texts_to(app, STUDENT))


async def test_legacy_anonymous_complaint_still_hides_name(app):
    """شكاوى أُرسلت «مجهولة» قبل إلغاء الخيار تبقى كما وُعد أصحابها."""
    cid = await _complaint(app, anonymous=True)
    await app.feed(callback_update(DEAN, DeanCB(a="c", id=cid)))
    screen = last_screen(app)
    assert "مجهول" in screen and "سارة" not in screen


async def test_admin_cannot_answer_when_dean_group_is_set(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    cid = await _complaint(app)
    await app.feed(callback_update(ADMIN, DeanCB(a="cr", id=cid)))
    await app.feed(message_update(ADMIN, "رد من الأدمن"))
    async with app.sm() as s:
        assert (await s.get(Complaint, cid)).status == "open"


async def test_report_button_sends_report(app):
    await app.feed(callback_update(HEAD, DeanCB(a="rep")))
    assert any("تقرير" in t for t in texts_to(app, HEAD))


# ---------- التقويم ----------


def test_parse_event_formats():
    assert academic.parse_event("20/12/2026 بدء التسجيل") == (date(2026, 12, 20), None, "بدء التسجيل")
    assert academic.parse_event("20/12/2026-25/12/2026 عطلة") == (date(2026, 12, 20), date(2026, 12, 25), "عطلة")
    assert academic.parse_event("٢٠/١٢/٢٠٢٦ ٢٥/١٢/٢٠٢٦ عطلة") == (date(2026, 12, 20), date(2026, 12, 25), "عطلة")
    assert academic.parse_event("25/12/2026-20/12/2026 مقلوب")[0] == date(2026, 12, 20)
    assert academic.parse_event("20/12/2026") is None  # بلا عنوان
    assert academic.parse_event("غداً اجتماع") is None
    assert academic.parse_event("31/02/2026 تاريخ مستحيل") is None


async def test_dean_adds_event_for_one_year(app):
    day = now_local(app.ctx).date() + timedelta(days=20)
    await app.feed(callback_update(DEAN, CalCB(a="sc", v=4)))
    await app.feed(message_update(DEAN, f"{day:%d/%m/%Y} مناقشة مشاريع التخرج"))
    async with app.sm() as s:
        e = (await s.scalars(select(CalendarEvent))).one()
    assert e.year == 4 and e.starts_on == day and e.title == "مناقشة مشاريع التخرج"


async def test_past_event_is_refused(app):
    day = now_local(app.ctx).date() - timedelta(days=3)
    await app.feed(callback_update(DEAN, CalCB(a="sc", v=0)))
    await app.feed(message_update(DEAN, f"{day:%d/%m/%Y} قديم"))
    async with app.sm() as s:
        assert not (await s.scalars(select(CalendarEvent))).all()


async def test_student_cannot_add_events(app):
    day = now_local(app.ctx).date() + timedelta(days=5)
    await app.feed(callback_update(STUDENT, CalCB(a="sc", v=0)))
    await app.feed(message_update(STUDENT, f"{day:%d/%m/%Y} حدث مزيف"))
    async with app.sm() as s:
        assert not (await s.scalars(select(CalendarEvent))).all()


async def _event(app, days: int, year=None, title="بدء التسجيل") -> int:
    async with app.sm() as s:
        e = CalendarEvent(title=title, starts_on=now_local(app.ctx).date() + timedelta(days=days),
                          year=year, created_by=DEAN)
        s.add(e)
        await s.commit()
        return e.id


async def test_week_reminder_once_then_day_reminder(app):
    eid = await _event(app, 5)
    assert await academic.send_calendar_reminders(app.bot, app.ctx) == 2  # الطالبان
    assert await academic.send_calendar_reminders(app.bot, app.ctx) == 0  # لا تكرار
    async with app.sm() as s:
        e = await s.get(CalendarEvent, eid)
        e.starts_on = now_local(app.ctx).date() + timedelta(days=1)
        await s.commit()
    assert await academic.send_calendar_reminders(app.bot, app.ctx) == 2
    assert await academic.send_calendar_reminders(app.bot, app.ctx) == 0
    assert any("غداً" in t for t in texts_to(app, STUDENT))


async def test_year_event_reaches_only_that_year_and_not_staff(app):
    await _event(app, 3, year=4)
    await academic.send_calendar_reminders(app.bot, app.ctx)
    assert any("بدء التسجيل" in t for t in texts_to(app, STUDENT))
    assert not texts_to(app, STUDENT_Y3)
    assert not texts_to(app, DOCTOR)


async def test_far_event_not_reminded_yet(app):
    await _event(app, 30)
    assert await academic.send_calendar_reminders(app.bot, app.ctx) == 0


async def test_calendar_text_for_student_hides_other_years(app):
    await _event(app, 10, year=3, title="خاص بالثالثة")
    await _event(app, 12, year=None, title="عطلة عامة")
    async with app.sm() as s:
        text = await academic.calendar_text(s, now_local(app.ctx).date(), 4)
    assert "عطلة عامة" in text and "خاص بالثالثة" not in text


async def test_announce_calendar_from_panel(app):
    await _event(app, 10, title="عطلة عامة")
    await app.feed(callback_update(DEAN, CalCB(a="annyes")))
    assert any("عطلة عامة" in t for t in texts_to(app, STUDENT))
    assert any("وصل التقويم إلى 2" in t for t in texts_to(app, DEAN))


async def test_delete_event(app):
    eid = await _event(app, 10)
    await app.feed(callback_update(HEAD, CalCB(a="delyes", id=eid)))
    async with app.sm() as s:
        assert await s.get(CalendarEvent, eid) is None


def test_cancel_text_constant_exists():
    assert texts.CANCELLED


async def test_can_manage_skips_unrelated_events_without_db():
    """الراوتر يسبق راوترات الطلاب: ضغطات الطلاب ورسائلهم لا تكلّف استعلاماً."""
    from types import SimpleNamespace

    from aiogram.types import CallbackQuery, Message

    from bot.filters import CanManage

    class NoDB:
        async def get(self, *a, **k):
            raise AssertionError("لا يجب الاستعلام لحدث لا يخص الراوتر")

    f = CanManage("dn", "ca", commands=("dean",))
    user = SimpleNamespace(id=STUDENT)
    cb = CallbackQuery.model_construct(id="1", from_user=user, chat_instance="c", data="sj:5")
    assert await f(cb, session=NoDB()) is False
    for text in ("رياضيات", "/start", "/deanx"):
        msg = Message.model_construct(text=text, from_user=user)
        assert await f(msg, session=NoDB()) is False
    # ما يخص الراوتر يُفحص فعلاً حتى للأوامر وحالات FSM
    hits = []

    class DB:
        async def get(self, *a, **k):
            hits.append(a)

    for ev, state in (
        (CallbackQuery.model_construct(id="2", from_user=user, chat_instance="c", data="dn:home:0"), None),
        (Message.model_construct(text="/dean", from_user=user), None),
        (Message.model_construct(text="/dean@aspu_bot x", from_user=user), None),
        (Message.model_construct(text="أي نص", from_user=user), "DeanStates:event_text"),
    ):
        assert await f(ev, session=DB(), raw_state=state) is False
    assert len(hits) == 4
