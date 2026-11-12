"""اختبار المزامنة الكاملة على Drive وهمي بنفس بنية المجلد الحقيقي، ثم شاشات التصفح."""

import pytest
from sqlalchemy import select

from bot.callbacks import AllCB
from bot.db.base import init_db, make_engine, make_session_maker
from bot.db.models import File, Folder, Subject
from bot.drive.sync import SyncService
from bot import views
from tests.fakes import FakeDrive, folder, pdf


@pytest.fixture
async def env(tmp_path):
    engine = make_engine(str(tmp_path / "t.db"))
    await init_db(engine)
    sm = make_session_maker(engine)
    drive = FakeDrive()
    svc = SyncService(drive, sm, "root", str(tmp_path / "none.yaml"))
    yield drive, svc, sm
    await engine.dispose()


async def test_full_sync_and_browse(env):
    drive, svc, sm = env
    report = await svc.run()
    assert not report.fatal and not report.errors
    assert report.initial
    assert report.subjects == 2
    assert report.files == 9  # readme.pdf في الجذر يُتجاهل

    async with sm() as s:
        db2 = await s.scalar(select(Subject).where(Subject.code == "RQITC732"))
        assert (db2.year, db2.semester) == (4, 7)
        sections = {f.drive_id: f.section for f in (await s.scalars(select(File))).all()}
        assert sections["t2"] == "theory" and sections["ref"] == "theory"
        assert sections["p1"] == "practical"
        assert sections["e1"] == "exams" and sections["e2"] == "exams"
        assert sections["d1"] == "info"
        assert sections["s1g"] == "general"

        # شاشة السنة الرابعة فيها المادة
        text, kb = await views.year_view(s, 4)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert "قواعد معطيات 2" in labels

        # شاشة المادة: الأقسام مع الأعداد
        text, kb = await views.subject_view(s, db2.id)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert "📖 نظري (3)" in labels and "📝 دورات (2)" in labels

        # النظري: مجلد واحد → يُعرض محتواه مباشرة ومرتب طبيعياً
        text, kb = await views.section_view(s, db2.id, "theory")
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert labels.index("📁 المراجع") < labels.index("📕 2_SQL.pdf") < labels.index("📕 10_ Joins Algorithms.pdf")

        # الدورات: مجلدان → يُعرضان كمجلدات
        text, kb = await views.section_view(s, db2.id, "exams")
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert any("سلم تصحيح دورة الفصل الثاني" in x for x in labels)

        # زر الرجوع من مجلد المراجع يعود للقسم مباشرة
        refs = await s.scalar(select(Folder).where(Folder.drive_id == "s1tr"))
        text, kb = await views.folder_view(s, refs.id)
        back = kb.inline_keyboard[-1][0].callback_data
        assert back.startswith("sc:")

        ids = await views.files_for_send_all(s, AllCB(kind="s", id=db2.id, sec="theory"), 1)
        assert len(ids) == 2

        # البحث يتجاهل الهمزات والتشكيل
        subjects, files = await views.search(s, "معطيات")
        assert [x.code for x in subjects] == ["RQITC732"]
        subjects, files = await views.search(s, "joins")
        assert [f.drive_id for f in files] == ["t10"]

    # مزامنة ثانية: ملف جديد، ملف معدّل، ملف محذوف
    drive.tree["s1t"] = [pdf("t10", "10_ Joins Algorithms.pdf", "2025-05-05T00:00:00Z"), pdf("t3", "3_New.pdf"), folder("s1tr", "المراجع")]
    async with sm() as s:
        f = await s.scalar(select(File).where(File.drive_id == "t10"))
        f.tg_file_id = "cached"
        await s.commit()
    report = await svc.run()
    assert not report.initial
    assert len(report.new_file_ids) == 1
    assert report.updated == 1
    assert report.removed == 1
    async with sm() as s:
        f = await s.scalar(select(File).where(File.drive_id == "t10"))
        assert f.tg_file_id is None  # سيُرفع من جديد
        gone = await s.scalar(select(File).where(File.drive_id == "t2"))
        assert gone.removed


async def test_locked_section_survives_sync(env):
    drive, svc, sm = env
    await svc.run()
    async with sm() as s:
        fo = await s.scalar(select(Folder).where(Folder.drive_id == "s1d"))
        fo.section = "exams"
        fo.section_locked = True
        await s.commit()
    await svc.run()
    async with sm() as s:
        f = await s.scalar(select(File).where(File.drive_id == "d1"))
        assert f.section == "exams"


async def test_failed_subject_does_not_remove_files(env):
    drive, svc, sm = env
    await svc.run()

    original = drive.list_children

    async def broken(folder_id):
        from bot.drive.client import DriveError

        if folder_id == "s1":
            raise DriveError("boom")
        return await original(folder_id)

    drive.list_children = broken
    report = await svc.run()
    assert report.errors and report.removed == 0
