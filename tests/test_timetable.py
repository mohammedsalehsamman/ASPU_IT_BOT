"""البرنامج الأسبوعي: رفع CSV، عرض اليوم والأسبوع، تغييرات الدكتور ليوم محدد، والتذكير الصباحي."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from bot import texts
from bot.callbacks import TchCB, TtCB
from bot.db.models import (
    APPROVED,
    ROLE_DOCTOR,
    SLOT_CANCELLED,
    SLOT_MOVED,
    LectureSlot,
    SlotChange,
    Staff,
    Subject,
    SubjectStaff,
    TimetableOptIn,
    User,
    UserSubject,
)
from bot.services import timetable
from bot.services.exams import now_local
from tests.fakes import build_app, callback_update, document_update, message_update

ADMIN = 1000
STUDENT = 2000
OTHER = 2001
DOCTOR = 4000
STRANGER_DOCTOR = 4001


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    async with a.sm() as s:
        s.add(User(tg_id=STUDENT, full_name="سارة محمد", university_id="2000", year=4, status=APPROVED))
        s.add(User(tg_id=OTHER, full_name="علي حسن", university_id="2001", year=1, status=APPROVED))
        for uid in (DOCTOR, STRANGER_DOCTOR):
            s.add(User(tg_id=uid, full_name=f"د. {uid}", university_id="staff", status=APPROVED))
        await s.flush()
        for uid in (DOCTOR, STRANGER_DOCTOR):
            s.add(Staff(tg_id=uid, role=ROLE_DOCTOR, official_name=f"د. {uid}"))
        db = await s.scalar(select(Subject).where(Subject.code == "RQITC732"))
        s.add(SubjectStaff(subject_id=db.id, staff_id=DOCTOR))
        s.add(UserSubject(user_id=STUDENT, subject_id=db.id))
        await s.commit()
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _slot(app, weekday=None, start="10:00", room="قاعة 3", code="RQITC732") -> LectureSlot:
    subj = await _subject(app, code)
    if weekday is None:
        weekday = now_local(app.ctx).weekday()
    async with app.sm() as s:
        slot = LectureSlot(subject_id=subj.id, weekday=weekday, start=start, end="11:30", room=room, kind="نظري")
        s.add(slot)
        await s.commit()
        return slot


def last_text(app, uid) -> str:
    return (app.session.texts_to(uid) or [""])[-1]


# ---------- القراءة ----------


def test_parse_day_variants():
    assert timetable.parse_day("الأحد") == 6 == timetable.parse_day("الاحد") == timetable.parse_day("Sunday")
    assert timetable.parse_day("الإثنين") == 0 == timetable.parse_day("mon")
    assert timetable.parse_day("السبت") == 5
    assert timetable.parse_day("يوم ما") is None


def test_parse_move():
    assert timetable.parse_move("12:00 قاعة 4") == ("12:00", "قاعة 4")
    assert timetable.parse_move("قاعة 4") == ("", "قاعة 4")
    assert timetable.parse_move("١٢:٣٠") == ("12:30", "")
    assert timetable.parse_move("   ") is None


def test_next_occurrences_skip_started_lectures():
    now = datetime(2026, 12, 20, 11, 0)  # الأحد 11:00
    morning = LectureSlot(id=1, subject_id=1, weekday=6, start="10:00")  # بدأت اليوم
    evening = LectureSlot(id=2, subject_id=1, weekday=6, start="13:00")
    tuesday = LectureSlot(id=3, subject_id=1, weekday=1, start="09:00")
    occ = timetable.next_occurrences([morning, evening, tuesday], now, count=4)
    assert [(s.id, d) for s, d in occ] == [
        (2, date(2026, 12, 20)), (3, date(2026, 12, 22)), (1, date(2026, 12, 27)), (2, date(2026, 12, 27)),
    ]


# ---------- رفع CSV ----------


CSV = (
    "code,day,start,end,room,kind,section,lecturer\n"
    "RQITC732,الأحد,10:00,11:30,قاعة 3,نظري,,د. أحمد\n"
    "RQITC732,الثلاثاء,12,14:00,مخبر 2,عملي,فئة 1,م. سارة\n"
    "UNKNOWN,الأحد,10:00,,,,,\n"
    "RQF104,يوم غريب,10:00,,,,,\n"
).encode()


async def test_admin_uploads_timetable_csv(app):
    app.session.file_contents["tt"] = CSV
    await app.feed(callback_update(ADMIN, TtCB(a="up")))
    await app.feed(document_update(ADMIN, "timetable.csv", file_id="tt"))
    async with app.sm() as s:
        slots = (await s.scalars(select(LectureSlot).order_by(LectureSlot.weekday))).all()
    assert [(sl.weekday, sl.start, sl.room) for sl in slots] == [(1, "12:00", "مخبر 2"), (6, "10:00", "قاعة 3")]
    report = "\n".join(app.session.texts_to(ADMIN))
    assert "2 محاضرة" in report and "أسطر مرفوضة: 2" in report


async def test_upload_replaces_only_subjects_in_file(app):
    await _slot(app, code="RQF104")
    await _slot(app, weekday=2)
    async with app.sm() as s:
        parsed = await timetable.parse_timetable_csv(s, CSV)
        await timetable.replace_slots(s, parsed.rows)
        rows = (await s.scalars(select(LectureSlot))).all()
    math = await _subject(app, "RQF104")
    assert sum(1 for r in rows if r.subject_id == math.id) == 1  # لم تُمس
    assert sum(1 for r in rows if r.subject_id != math.id) == 2  # استُبدلت


async def test_student_cannot_upload(app):
    await app.feed(callback_update(STUDENT, TtCB(a="up")))
    app.session.file_contents["tt"] = CSV
    await app.feed(document_update(STUDENT, "timetable.csv", file_id="tt"))
    async with app.sm() as s:
        assert not (await s.scalars(select(LectureSlot))).all()


# ---------- عرض الطالب ----------


async def test_today_view_shows_my_lecture_and_room(app):
    await _slot(app)
    await app.feed(message_update(STUDENT, texts.BTN_TIMETABLE))
    text = last_text(app, STUDENT)
    assert "قواعد معطيات" in text and "قاعة 3" in text and "10:00" in text


async def test_year_fallback_when_no_my_subjects(app):
    await _slot(app, code="RQF104")  # مادة سنة أولى
    await app.feed(message_update(OTHER, texts.BTN_TIMETABLE))
    assert "رياضيات" in last_text(app, OTHER)


async def test_cancellation_shows_only_on_its_day(app):
    slot = await _slot(app)
    today = now_local(app.ctx).date()
    async with app.sm() as s:
        await timetable.set_change(s, slot.id, today, SLOT_CANCELLED, DOCTOR, note="تعويض الخميس")
        ids = {slot.subject_id}
        today_text = await timetable.day_text(s, ids, today, "اليوم")
        next_week = await timetable.day_text(s, ids, today + timedelta(days=7), "بعد أسبوع")
    assert "ملغاة اليوم" in today_text and "تعويض الخميس" in today_text
    assert "ملغاة" not in next_week


async def test_week_view_and_calendar_tab(app):
    await _slot(app)
    screens = lambda: [getattr(c, "text", None) or "" for c in app.session.calls]
    await app.feed(callback_update(STUDENT, TtCB(a="week")))
    assert any("برنامج الأسبوع" in t and "قاعة 3" in t for t in screens())
    await app.feed(callback_update(STUDENT, TtCB(a="cal")))
    assert any("التقويم الأكاديمي" in t for t in screens())


async def test_no_timetable_message(app):
    await app.feed(message_update(STUDENT, texts.BTN_TIMETABLE))
    assert "لم يُرفع برنامج" in last_text(app, STUDENT)


# ---------- التذكير الصباحي ----------


async def test_morning_reminder_only_for_optin(app, monkeypatch):
    slot = await _slot(app, weekday=6)  # الأحد
    monkeypatch.setattr(timetable, "now_local", lambda ctx: datetime(2026, 12, 20, 7, 30))
    assert await timetable.send_morning(app.bot, app.ctx) == 0
    await app.feed(callback_update(STUDENT, TtCB(a="rem")))
    async with app.sm() as s:
        assert await s.get(TimetableOptIn, STUDENT) is not None
    assert await timetable.send_morning(app.bot, app.ctx) == 1
    assert "محاضراتك اليوم" in last_text(app, STUDENT)
    assert slot.room in last_text(app, STUDENT)


async def test_morning_reminder_skips_friday_and_empty_days(app, monkeypatch):
    await _slot(app, weekday=6)
    async with app.sm() as s:
        s.add(TimetableOptIn(user_id=STUDENT))
        await s.commit()
    monkeypatch.setattr(timetable, "now_local", lambda ctx: datetime(2026, 12, 25, 7, 30))  # الجمعة
    assert await timetable.send_morning(app.bot, app.ctx) == 0
    monkeypatch.setattr(timetable, "now_local", lambda ctx: datetime(2026, 12, 21, 7, 30))  # الاثنين بلا محاضرات
    assert await timetable.send_morning(app.bot, app.ctx) == 0


async def test_toggle_reminder_off(app):
    await app.feed(callback_update(STUDENT, TtCB(a="rem")))
    await app.feed(callback_update(STUDENT, TtCB(a="rem")))
    async with app.sm() as s:
        assert await s.get(TimetableOptIn, STUDENT) is None


# ---------- الدكتور ----------


async def _next(app, slot) -> date:
    occ = timetable.next_occurrences([slot], now_local(app.ctx), count=1)
    return occ[0][1]


async def test_doctor_cancel_button_shows_upcoming_dates(app):
    slot = await _slot(app, weekday=(now_local(app.ctx).weekday() + 2) % 7)
    subj = await _subject(app)
    await app.feed(callback_update(DOCTOR, TchCB(a="cx", sid=subj.id)))
    labels = app.session.last_markup_labels()
    assert any(slot.start in label for label in labels)
    assert "✍️ إعلان نصي بدلاً من ذلك" in labels


async def test_doctor_cancels_one_date_and_students_are_told(app):
    slot = await _slot(app, weekday=(now_local(app.ctx).weekday() + 2) % 7)
    day = await _next(app, slot)
    await app.feed(callback_update(DOCTOR, TtCB(a="cxc", id=slot.id, v=day.toordinal(), sid=slot.subject_id)))
    await app.feed(message_update(DOCTOR, "التعويض يوم الخميس"))
    async with app.sm() as s:
        change = await s.get(SlotChange, (slot.id, day))
    assert change.status == SLOT_CANCELLED and change.note == "التعويض يوم الخميس"
    assert any("أُلغيت محاضرة" in t for t in app.session.texts_to(STUDENT))
    assert not app.session.texts_to(OTHER)  # ليس مشتركاً


async def test_doctor_moves_lecture(app):
    slot = await _slot(app, weekday=(now_local(app.ctx).weekday() + 3) % 7)
    day = await _next(app, slot)
    await app.feed(callback_update(DOCTOR, TtCB(a="cxm", id=slot.id, v=day.toordinal())))
    await app.feed(message_update(DOCTOR, "13:00 قاعة 7"))
    async with app.sm() as s:
        change = await s.get(SlotChange, (slot.id, day))
    assert change.status == SLOT_MOVED and change.new_start == "13:00" and change.new_room == "قاعة 7"


async def test_unassigned_doctor_cannot_change_slot(app):
    slot = await _slot(app, weekday=(now_local(app.ctx).weekday() + 2) % 7)
    day = await _next(app, slot)
    await app.feed(callback_update(STRANGER_DOCTOR, TtCB(a="cxc", id=slot.id, v=day.toordinal())))
    await app.feed(message_update(STRANGER_DOCTOR, "-"))
    async with app.sm() as s:
        assert await s.get(SlotChange, (slot.id, day)) is None


async def test_wrong_weekday_or_past_date_is_refused(app):
    slot = await _slot(app, weekday=(now_local(app.ctx).weekday() + 2) % 7)
    day = await _next(app, slot)
    for bad in (day + timedelta(days=1), day - timedelta(days=7 * 3)):
        await app.feed(callback_update(DOCTOR, TtCB(a="cxc", id=slot.id, v=bad.toordinal())))
        await app.feed(message_update(DOCTOR, "-"))
        async with app.sm() as s:
            assert await s.get(SlotChange, (slot.id, bad)) is None


async def test_subject_without_timetable_keeps_text_announcement(app):
    subj = await _subject(app)
    await app.feed(callback_update(DOCTOR, TchCB(a="cx", sid=subj.id)))
    assert "اكتب تفاصيل الإلغاء" in last_text(app, DOCTOR)
