"""مواعيد الامتحانات: القراءة، العرض للطالب، التذكير، إدارة الأدمن."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from bot import texts
from bot.callbacks import AdmCB, AExCB, ExamCB, SetCB
from bot.db.models import APPROVED, Exam, Subject, User, UserSubject
from bot.services import exams
from bot.services.schedule import add_jobs
from tests.fakes import build_app, callback_update, document_update, message_update

ADMIN = 1000
Y4 = 2000  # طالب سنة رابعة (قواعد معطيات 2)
Y1 = 3000  # طالب سنة أولى (رياضيات 1)


# ---------- قراءة التاريخ ----------


@pytest.mark.parametrize(
    ("d", "t", "expected"),
    [
        ("2026-12-20", "10:00", datetime(2026, 12, 20, 10, 0)),
        ("20/12/2026", "9", datetime(2026, 12, 20, 9, 0)),
        ("20-12-26", "9.30", datetime(2026, 12, 20, 9, 30)),
        ("٢٠/١٢/٢٠٢٦", "١٠:٣٠", datetime(2026, 12, 20, 10, 30)),
        ("31/02/2026", "10:00", None),
        ("20/12/2026", "25:00", None),
        ("غداً", "10:00", None),
    ],
)
def test_parse_when(d, t, expected):
    assert exams.parse_when(d, t) == expected


def test_parse_when_text():
    assert exams.parse_when_text("20/12/2026 10:00") == datetime(2026, 12, 20, 10, 0)
    assert exams.parse_when_text("20/12/2026") is None


# ---------- التدفق ----------


@pytest.fixture
async def app(tmp_path, monkeypatch):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    async with a.sm() as s:
        for uid, year in ((Y4, 4), (Y1, 1)):
            s.add(User(tg_id=uid, full_name="طالب تجربة اختبار", university_id=str(uid), year=year, status=APPROVED))
        await s.commit()

    a.csv = b""

    async def fake_download(self, file, destination=None, **kwargs):
        destination.write(a.csv)
        destination.seek(0)
        return destination

    monkeypatch.setattr(type(a.bot), "download", fake_download)
    yield a
    await a.close()


def _day(app, days: int) -> datetime:
    now = exams.now_local(app.ctx)
    return datetime(now.year, now.month, now.day) + timedelta(days=days)


async def _upload(app, rows: list[str]):
    app.csv = ("code,date,time,place\n" + "\n".join(rows) + "\n").encode("utf-8-sig")
    await app.feed(callback_update(ADMIN, AExCB(a="up")))
    await app.feed(document_update(ADMIN, "exams.csv"))


async def _exams(app) -> list[Exam]:
    async with app.sm() as s:
        return list((await s.scalars(select(Exam).order_by(Exam.starts_at))).all())


async def test_csv_upload_view_and_reminders(app):
    tomorrow, later = _day(app, 1), _day(app, 5)
    await _upload(
        app,
        [
            f"RQITC732,{tomorrow:%d/%m/%Y},10:00,قاعة 3",
            f"رياضيات 1,{later:%Y-%m-%d},09:30,",
            f"XYZ999,{tomorrow:%d/%m/%Y},10:00,",
            "RQF104,امس,10:00,",
        ],
    )
    report = app.session.texts_to(ADMIN)[-2]
    assert "2 امتحان جديد" in report and "XYZ999" in report and "سطر 5" in report
    assert len(await _exams(app)) == 2

    # إعادة الرفع تعدّل ولا تكرر
    await _upload(app, [f"RQITC732,{tomorrow:%d/%m/%Y},11:00,قاعة 4"])
    items = await _exams(app)
    assert len(items) == 2 and items[0].starts_at.hour == 11 and items[0].place == "قاعة 4"

    # كل طالب يرى امتحانات سنته
    await app.feed(message_update(Y4, texts.BTN_EXAMS))
    y4_text = app.session.texts_to(Y4)[-1]
    assert "قواعد معطيات 2" in y4_text and "قاعة 4" in y4_text and "غداً" in y4_text
    assert "رياضيات 1" not in y4_text
    await app.feed(message_update(Y1, texts.BTN_EXAMS))
    assert "رياضيات 1" in app.session.texts_to(Y1)[-1] and "بعد 5 يوم" in app.session.texts_to(Y1)[-1]

    # «موادي» تغيّر ما يراه الطالب، وزر «كل امتحانات سنتي» يعرض السنة كاملة
    math1 = await _subject(app, "RQF104")
    async with app.sm() as s:
        s.add(UserSubject(user_id=Y4, subject_id=math1.id))
        await s.commit()
    await app.feed(message_update(Y4, texts.BTN_EXAMS))
    mine = app.session.texts_to(Y4)[-1]
    assert "رياضيات 1" in mine and "قواعد معطيات 2" not in mine
    await app.feed(callback_update(Y4, ExamCB(a="year")))
    assert "قواعد معطيات 2" in app.session.texts_to(Y4)[-1]

    # التذكير: امتحان الغد فقط، ولمن يخصه فقط، ومرة واحدة
    async with app.sm() as s:
        await s.delete(await s.get(UserSubject, (Y4, math1.id)))
        await s.commit()
    app.session.calls.clear()
    assert await exams.send_exam_reminders(app.bot, app.ctx) == 1
    assert any("امتحان غداً" in t and "قواعد معطيات 2" in t for t in app.session.texts_to(Y4))
    assert not app.session.texts_to(Y1)
    assert await exams.send_exam_reminders(app.bot, app.ctx) == 0

    # إعلان الجدول يصل للطالبين
    app.session.calls.clear()
    assert await exams.announce_schedule(app.bot, app.ctx) == 2


async def _subject(app, code) -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def test_admin_manual_add_edit_delete(app):
    db2 = await _subject(app, "RQITC732")
    await app.feed(callback_update(ADMIN, AdmCB(a="exams")))
    await app.feed(callback_update(ADMIN, AExCB(a="add")))
    await app.feed(callback_update(ADMIN, AExCB(a="year", v=4)))
    assert any("قواعد معطيات 2" in x for x in app.session.last_markup_labels())
    await app.feed(callback_update(ADMIN, AExCB(a="subj", id=db2.id)))

    await app.feed(message_update(ADMIN, "بكرا"))
    assert "لم أفهم" in app.session.texts_to(ADMIN)[-1]
    await app.feed(message_update(ADMIN, "01/01/2020 10:00"))
    assert "مضى" in app.session.texts_to(ADMIN)[-1]
    when = _day(app, 3).replace(hour=10)
    await app.feed(message_update(ADMIN, f"{when:%d/%m/%Y} 10:00"))
    await app.feed(message_update(ADMIN, "المدرج الكبير"))
    [exam] = await _exams(app)
    assert (exam.subject_id, exam.starts_at, exam.place) == (db2.id, when, "المدرج الكبير")

    # تعديل الموعد يعيد ضبط التذكير
    async with app.sm() as s:
        (await s.get(Exam, exam.id)).reminded = True
        await s.commit()
    await app.feed(callback_update(ADMIN, AExCB(a="card", id=exam.id)))
    await app.feed(callback_update(ADMIN, AExCB(a="ewhen", id=exam.id)))
    await app.feed(message_update(ADMIN, f"{when:%d/%m/%Y} 12:00"))
    [exam] = await _exams(app)
    assert exam.starts_at.hour == 12 and not exam.reminded

    await app.feed(callback_update(ADMIN, AExCB(a="eplace", id=exam.id)))
    await app.feed(message_update(ADMIN, "-"))
    assert (await _exams(app))[0].place == ""

    # الطالب لا يملك صلاحية الإدارة، والأدمن يحذف
    await app.feed(callback_update(Y4, AExCB(a="clryes")))
    await app.feed(callback_update(Y4, AExCB(a="del", id=exam.id)))
    assert len(await _exams(app)) == 1
    await app.feed(callback_update(ADMIN, AExCB(a="del", id=exam.id)))
    assert not await _exams(app)


async def test_reminder_hour_setting_reschedules(app):
    scheduler = AsyncIOScheduler(timezone=app.ctx.config.timezone)
    add_jobs(scheduler, app.bot, app.ctx)
    scheduler.start(paused=True)
    try:
        assert "hour='20'" in str(scheduler.get_job("exam_reminder").trigger)
        await app.feed(callback_update(ADMIN, SetCB(a="num", v=4)))
        await app.feed(message_update(ADMIN, "19"))
        assert app.ctx.exam_reminder_hour == 19
        assert "hour='19'" in str(scheduler.get_job("exam_reminder").trigger)
    finally:
        scheduler.shutdown(wait=False)
