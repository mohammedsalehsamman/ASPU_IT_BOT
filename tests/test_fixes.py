"""إصلاحات ما بعد النشر: الملفات الفارغة، فحص النسخ الاحتياطية، قناة النسخ، تنبيه الانقطاع، ترتيب التجربة."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime

import pytest
from aiogram.methods import SendDocument, SendMessage
from sqlalchemy import select, update

from bot.db.models import File, Subject
from bot.services import groups, jobs, uptime
from tests.fakes import build_app, message_update

ADMIN = 1000
CHANNEL = -1009999


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _make_empty(app, name="محاضرة 1.pdf") -> int:
    async with app.sm() as s:
        f = await s.scalar(select(File).where(File.name == name))
        f.size = 0
        await s.commit()
        return f.id


def _sent(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


# ---------- الملفات الفارغة ----------


async def test_empty_file_is_not_downloaded_and_student_is_told(app):
    fid = await _make_empty(app)
    before = app.drive.downloads
    ok = await app.ctx.delivery.send(app.bot, ADMIN, fid, user_id=ADMIN, is_admin=True)
    assert ok is False
    assert app.drive.downloads == before
    assert not _sent(app, SendDocument)
    assert "فارغ" in _sent(app, SendMessage)[-1].text


async def test_warm_cache_skips_empty_files(app, monkeypatch):
    await _make_empty(app)
    async with app.sm() as s:
        pending = len((await s.scalars(select(File.id).where(File.removed.is_(False), File.size > 0))).all())

    async def progress(_):
        pass

    real_sleep = asyncio.sleep

    async def no_sleep(_):  # الفاصل بين الملفات 1.5 ثانية: لا داعي لانتظاره هنا
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    await app.ctx.delivery.warm_cache(app.bot, CHANNEL, progress)
    monkeypatch.undo()
    uploads = [c for c in _sent(app, SendDocument) if c.chat_id == CHANNEL]
    assert len(uploads) == pending
    assert all("محاضرة 1" not in (c.caption or "") for c in uploads)


async def test_sync_report_lists_empty_files(app):
    await _make_empty(app)
    note = await jobs.empty_files_note(app.ctx)
    assert "1" in note and "محاضرة 1.pdf" in note
    # المزامنة تقرأ الحجم من Drive من جديد: الملف فارغ هناك أيضاً
    app.drive.tree["s2t"] = [replace(item, size=0) for item in app.drive.tree["s2t"]]
    report = await jobs.run_sync(app.bot, app.ctx, report_chat_id=ADMIN)
    assert report is not None
    assert "ملفات فارغة" in _sent(app, SendMessage)[-1].text


async def test_no_empty_note_when_all_files_have_content(app):
    assert await jobs.empty_files_note(app.ctx) == ""


# ---------- النسخ الاحتياطي ----------


async def test_backup_goes_to_admin_and_backup_channel(app):
    await app.ctx.settings.set("backup_channel_id", CHANNEL)
    await jobs.send_backup(app.bot, app.ctx)
    targets = {c.chat_id for c in _sent(app, SendDocument)}
    assert targets == {ADMIN, CHANNEL}


async def test_manual_backup_does_not_go_to_channel(app):
    await app.ctx.settings.set("backup_channel_id", CHANNEL)
    await jobs.send_backup(app.bot, app.ctx, [ADMIN])
    assert {c.chat_id for c in _sent(app, SendDocument)} == {ADMIN}


async def test_corrupt_backup_is_not_sent(app, tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200 + b"garbage" * 500)
    with pytest.raises(Exception):  # noqa: B017  (تالف: إما خطأ قراءة أو فشل الفحص)
        jobs.check_backup(bad)

    def broken(_):
        raise jobs.BackupCorrupt("page 3 is never used")

    original = jobs.make_backup
    jobs.make_backup = broken
    try:
        await jobs.send_backup(app.bot, app.ctx)
    finally:
        jobs.make_backup = original
    assert not _sent(app, SendDocument)
    assert "فحص سلامة" in _sent(app, SendMessage)[-1].text


async def test_real_backup_passes_integrity_check(app):
    path = jobs.make_backup(app.ctx.config.database_path)
    jobs.check_backup(path)  # لا استثناء


async def test_set_backup_channel_command(app):
    await app.feed(message_update(ADMIN, f"/set_backup_channel {CHANNEL}"))
    assert app.ctx.backup_channel_id == CHANNEL
    await app.feed(message_update(ADMIN, "/set_backup_channel -"))
    assert app.ctx.backup_channel_id is None


async def test_student_cannot_set_backup_channel(app):
    from bot.db.models import APPROVED, User

    async with app.sm() as s:
        s.add(User(tg_id=2000, full_name="طالب", university_id="2000", year=4, status=APPROVED))
        await s.commit()
    await app.feed(message_update(2000, f"/set_backup_channel {CHANNEL}"))
    assert app.ctx.backup_channel_id is None


# ---------- تنبيه الانقطاع ----------


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _record(msg: str) -> logging.LogRecord:
    return logging.LogRecord("aiogram.dispatcher", logging.ERROR, __file__, 1, msg, (), None)


async def _run_outage(seconds: float, failures: int = 3) -> list:
    calls = []

    async def notify(started, ended, duration):
        calls.append(duration)

    clock = Clock()
    watcher = uptime.OutageWatcher(notify, clock=clock, now=lambda: datetime(2026, 12, 18, 10, 0))
    for i in range(failures):
        clock.t = seconds * i / max(failures, 1)
        watcher.emit(_record("Failed to fetch updates - %s: %s"))
    clock.t = seconds
    watcher.emit(_record("Connection established (tryings = %d, bot id = %d)"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return calls


async def test_long_outage_alerts_once_with_duration_from_first_failure():
    calls = await _run_outage(11 * 60)
    assert calls == [11 * 60]


async def test_short_outage_is_silent():
    assert await _run_outage(5 * 60) == []


async def test_restored_without_failure_is_ignored():
    calls = []

    async def notify(*a):
        calls.append(a)

    watcher = uptime.OutageWatcher(notify, clock=Clock())
    watcher.emit(_record("Connection established (tryings = %d, bot id = %d)"))
    await asyncio.sleep(0)
    assert calls == []


def test_outage_text_mentions_duration():
    text = uptime.outage_text(datetime(2026, 12, 18, 9, 0), datetime(2026, 12, 18, 10, 30), 90 * 60)
    assert "ساعة" in text and "09:00" in text and "10:30" in text


# ---------- ترتيب التجربة ----------


async def test_subjects_without_year_come_last(app):
    async with app.sm() as s:
        s.add(Subject(drive_id="noyear", name="مادة اختيارية", year=None, code="ELEC1"))
        await s.commit()
        ids = await groups.missing_subject_ids(s)
        last = await s.get(Subject, ids[-1])
        assert last.year is None
        years = [(await s.get(Subject, i)).year for i in ids]
    known = [y for y in years if y is not None]
    assert known == sorted(known)
    assert years.index(None) == len(known)


async def test_warm_query_keeps_unknown_sizes(app):
    async with app.sm() as s:
        await s.execute(update(File).values(size=None))
        await s.commit()
    note = await jobs.empty_files_note(app.ctx)
    assert note == ""  # الحجم المجهول ليس فارغاً
