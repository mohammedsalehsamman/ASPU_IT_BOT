"""تجميع الكتابات: يُكتب كل شيء لقاعدة البيانات، ويبقى الحد اليومي صحيحاً بعد إعادة التشغيل."""

from sqlalchemy import func, select

from bot.db.models import APPROVED, DownloadLog, File, User
from bot.services.activity import ActivityBuffer
from tests.fakes import build_app


async def test_buffer_flushes_and_survives_restart(tmp_path):
    app = await build_app(str(tmp_path / "a.db"), 1)
    try:
        async with app.sm() as s:
            s.add(User(tg_id=5, full_name="x", status=APPROVED))
            await s.commit()
            fid = await s.scalar(select(File.id).limit(1))
        buf = app.ctx.activity
        for _ in range(3):
            buf.record_download(5, fid)
        buf.touch(5)
        assert buf.downloads_last_24h(5) == 3
        await buf.flush()

        async with app.sm() as s:
            assert await s.scalar(select(func.count()).select_from(DownloadLog)) == 3
            assert (await s.get(File, fid)).downloads == 3
            assert (await s.get(User, 5)).last_active is not None

        # «إعادة تشغيل»: ذاكرة جديدة تُحمَّل من قاعدة البيانات
        fresh = ActivityBuffer(app.sm)
        await fresh.load()
        assert fresh.downloads_last_24h(5) == 3
    finally:
        await app.close()
