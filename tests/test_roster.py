"""قائمة الطلاب (CSV) والقبول التلقائي، والمواعيد القابلة للتعديل من الإعدادات."""

from __future__ import annotations

import pytest
from aiogram.methods import SendMessage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.callbacks import RegCB, SetCB
from bot.db.models import APPROVED, PENDING, User
from bot.services import roster
from bot.services.schedule import add_jobs
from tests.fakes import build_app, callback_update, message_update

ADMIN = 1000
STUDENT = 2000


# ---------- قراءة الملف ----------


def test_parse_utf8_bom_with_header():
    data = "university_id,full_name\n2024123,محمد أحمد الخطيب\n2024124, سارة  علي حسن \n".encode("utf-8-sig")
    p = roster.parse_roster(data)
    assert p.rows == {"2024123": "محمد أحمد الخطيب", "2024124": "سارة علي حسن"}
    assert p.errors == []


def test_parse_cp1256_semicolon_name_first():
    data = "الاسم;الرقم\nمحمد أحمد الخطيب;2024123\nعلي حسن يوسف;2024999\n".encode("cp1256")
    p = roster.parse_roster(data)
    assert p.rows == {"2024123": "محمد أحمد الخطيب", "2024999": "علي حسن يوسف"}


def test_parse_arabic_digits_tab_separated():
    data = "محمد أحمد الخطيب\t٢٠٢٤١٢٣\nعلي حسن يوسف\t2024999\n".encode()
    p = roster.parse_roster(data)
    assert p.rows == {"2024123": "محمد أحمد الخطيب", "2024999": "علي حسن يوسف"}


def test_parse_bad_rows_and_duplicates():
    data = "111,أ ب ج\nabc,اسم\n222,\n111,د ه و\n\n333,ز ح ط\n".encode()
    p = roster.parse_roster(data)
    assert p.rows == {"111": "د ه و", "333": "ز ح ط"}
    assert p.duplicates == 1
    assert len(p.errors) == 2 and "سطر 2" in p.errors[0] and "سطر 3" in p.errors[1]


def test_parse_empty_and_no_id_column():
    assert roster.parse_roster(b"").errors == ["الملف فارغ."]
    assert not roster.parse_roster("اسم,لقب\nمحمد,علي\n".encode()).rows


@pytest.mark.parametrize(
    ("listed", "entered", "ok"),
    [
        ("أحمد محمد الخطيب", "احمد محمد الخطيب", True),
        ("فاطمة علي حمزة", "فاطمه علي حمزه", True),
        ("محمد أحمد الخطيب", "محمد سامي الخطيب", True),  # الاسم الأوسط مختلف
        ("محمد أحمد الخطيب", "محمد أحمد العلي", False),
        ("محمد أحمد الخطيب", "علي أحمد الخطيب", False),
        ("محمد", "محمد", False),
    ],
)
def test_names_match(listed, entered, ok):
    assert roster.names_match(listed, entered) is ok


# ---------- التدفق داخل البوت ----------


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _register(app, uid, name, uni_id):
    await app.feed(message_update(uid, "/start"))
    await app.feed(callback_update(uid, RegCB(a="begin")))
    await app.feed(message_update(uid, name))
    await app.feed(message_update(uid, uni_id))
    await app.feed(callback_update(uid, RegCB(a="year", v=2)))
    await app.feed(callback_update(uid, RegCB(a="confirm")))


async def _status(app, uid):
    async with app.sm() as s:
        return (await s.get(User, uid)).status


def _requests_to_admin(app):
    return [m for m in app.session.calls if isinstance(m, SendMessage) and m.chat_id == ADMIN and "طلب انتساب" in m.text]


async def _load_roster(app, rows):
    async with app.sm() as s:
        await roster.replace_roster(s, rows)


async def test_roster_auto_approves_matching_student(app):
    await _load_roster(app, {"2024123": "محمد أحمد الخطيب"})
    await app.ctx.settings.set("roster_mode", True)
    await _register(app, STUDENT, "محمد احمد الخطيب", "2024123")
    assert await _status(app, STUDENT) == APPROVED
    assert not _requests_to_admin(app)
    assert any("تم قبول طلبك" in t for t in app.session.texts_to(STUDENT))
    assert any("قبول تلقائي" in t for t in app.session.texts_to(ADMIN))
    async with app.sm() as s:
        assert (await s.get(User, STUDENT)).approved_by is None


async def test_roster_mismatch_falls_back_to_manual(app):
    await _load_roster(app, {"2024123": "محمد أحمد الخطيب"})
    await app.ctx.settings.set("roster_mode", True)
    await _register(app, STUDENT, "محمد أحمد العلي", "2024123")  # اسم عائلة مختلف
    assert await _status(app, STUDENT) == PENDING
    await _register(app, STUDENT + 1, "علي حسن يوسف", "5555555")  # رقم غير موجود
    assert await _status(app, STUDENT + 1) == PENDING
    assert len(_requests_to_admin(app)) == 2


async def test_roster_mode_off_keeps_manual_flow(app):
    await _load_roster(app, {"2024123": "محمد أحمد الخطيب"})
    await _register(app, STUDENT, "محمد أحمد الخطيب", "2024123")
    assert await _status(app, STUDENT) == PENDING
    assert len(_requests_to_admin(app)) == 1


async def test_admin_roster_screens(app, monkeypatch):
    # لا يمكن التفعيل والقائمة فارغة
    await app.feed(callback_update(ADMIN, SetCB(a="roster")))
    await app.feed(callback_update(ADMIN, SetCB(a="rmode")))
    assert "ارفع ملف" in app.session.alerts()[-1]
    assert not app.ctx.settings.get_bool("roster_mode")

    # رفع الملف (تنزيل الملف من تيليغرام بديل وهمي)
    csv_bytes = "university_id,full_name\n2024123,محمد أحمد الخطيب\nxx,خطأ\n".encode("utf-8-sig")

    async def fake_download(self, file, destination=None, **kwargs):
        destination.write(csv_bytes)
        destination.seek(0)
        return destination

    monkeypatch.setattr(type(app.bot), "download", fake_download)
    await app.feed(callback_update(ADMIN, SetCB(a="rup")))
    await app.feed(_document_update(ADMIN, "students.xlsx"))
    assert "بصيغة" in app.session.texts_to(ADMIN)[-1]
    await app.feed(_document_update(ADMIN, "students.csv"))
    assert any("تم استيراد <b>1</b> طالب" in t for t in app.session.texts_to(ADMIN))
    async with app.sm() as s:
        assert await roster.roster_count(s) == 1

    await app.feed(callback_update(ADMIN, SetCB(a="rmode")))
    assert app.ctx.settings.get_bool("roster_mode")

    # الحذف يوقف الوضع
    await app.feed(callback_update(ADMIN, SetCB(a="rclr")))
    await app.feed(callback_update(ADMIN, SetCB(a="rclr_yes")))
    assert not app.ctx.settings.get_bool("roster_mode")
    async with app.sm() as s:
        assert await roster.roster_count(s) == 0


def _document_update(uid, file_name):
    from datetime import datetime

    from aiogram.types import Chat, Document, Message, Update

    from tests.fakes import tg_user

    n = int(datetime.now().timestamp() * 1000) % 10**9
    return Update(
        update_id=n,
        message=Message(
            message_id=n,
            date=datetime.now(),
            chat=Chat(id=uid, type="private"),
            from_user=tg_user(uid),
            document=Document(file_id="doc", file_unique_id="u", file_name=file_name, file_size=100),
        ),
    )


# ---------- المواعيد ----------


async def test_schedule_settings_apply_immediately(app):
    scheduler = AsyncIOScheduler(timezone=app.ctx.config.timezone)
    add_jobs(scheduler, app.bot, app.ctx)
    scheduler.start(paused=True)
    try:
        assert scheduler.get_job("sync").trigger.interval.total_seconds() == 6 * 3600

        await app.feed(callback_update(ADMIN, SetCB(a="sched")))
        await app.feed(callback_update(ADMIN, SetCB(a="num", v=0)))
        await app.feed(message_update(ADMIN, "200"))
        assert "من 1 إلى 168" in app.session.texts_to(ADMIN)[-1]
        await app.feed(message_update(ADMIN, "٢٢"))
        assert app.ctx.sync_interval_hours == 22
        assert scheduler.get_job("sync").trigger.interval.total_seconds() == 22 * 3600

        await app.feed(callback_update(ADMIN, SetCB(a="num", v=1)))
        await app.feed(message_update(ADMIN, "0"))
        assert app.ctx.backup_hour == 0
        assert "hour='0'" in str(scheduler.get_job("backup").trigger)

        await app.feed(callback_update(ADMIN, SetCB(a="wdays")))
        await app.feed(callback_update(ADMIN, SetCB(a="wday", v=6)))
        assert app.ctx.weekly_report_day == "fri"
        assert "day_of_week='fri'" in str(scheduler.get_job("weekly").trigger)

        await app.feed(callback_update(ADMIN, SetCB(a="num", v=3)))
        await app.feed(message_update(ADMIN, "0"))
        assert app.ctx.reapply_cooldown_minutes == 0

        # استرجاع قيم .env
        await app.feed(callback_update(ADMIN, SetCB(a="sreset")))
        assert (app.ctx.sync_interval_hours, app.ctx.backup_hour, app.ctx.weekly_report_day) == (6, 3, "sat")
        assert app.ctx.reapply_cooldown_minutes == 30
        assert scheduler.get_job("sync").trigger.interval.total_seconds() == 6 * 3600
    finally:
        scheduler.shutdown(wait=False)


async def test_reapply_cooldown_from_settings(app):
    from bot.db.base import utcnow
    from bot.db.models import REJECTED

    async with app.sm() as s:
        s.add(User(tg_id=STUDENT, full_name="x y z", university_id="1", year=1, status=REJECTED, requested_at=utcnow()))
        await s.commit()
    await app.ctx.settings.set("reapply_cooldown_min", 0)
    await app.feed(callback_update(STUDENT, RegCB(a="begin")))
    assert "اسمك الثلاثي" in app.session.texts_to(STUDENT)[-1]

