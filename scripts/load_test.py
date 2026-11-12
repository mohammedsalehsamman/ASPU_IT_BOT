"""قياس تحمّل البوت: N طالب يتصفحون في نفس اللحظة عبر الـ Dispatcher الحقيقي وقاعدة SQLite حقيقية.

لا يحتاج إنترنت ولا توكن: تيليغرام وDrive وهميان، لكن كل الكود الآخر (المعالجات، الفلاتر،
قاعدة البيانات، البحث) هو نفسه الذي يعمل على السيرفر.

التشغيل:
    .venv\\Scripts\\python scripts/load_test.py --users 500
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, update  # noqa: E402

from bot import texts  # noqa: E402
from bot.callbacks import FileCB, SecCB, SubjCB, YearCB  # noqa: E402
from bot.db.models import APPROVED, File, Subject, User  # noqa: E402
from tests.fakes import FakeDrive, build_app, callback_update, folder, message_update, pdf  # noqa: E402

ADMIN = 1


def synthetic_tree(subjects: int = 58) -> dict:
    """شجرة تشبه المجلد الحقيقي: ~50 ملف لكل مادة."""
    tree: dict[str, list] = {"root": []}
    for i in range(subjects):
        semester = i % 10
        sid = f"s{i}"
        tree["root"].append(folder(sid, f"RQITC{semester}{i:02d}-مادة رقم {i}"))
        tree[sid] = [
            folder(f"{sid}t", "المحتوى العلمي للقسم النظري"),
            folder(f"{sid}p", "المحتوى العلمي للعملي"),
            folder(f"{sid}e1", "سلم تصحيح دورة الفصل الأول"),
            folder(f"{sid}e2", "سلم تصحيح دورة الفصل الثاني"),
            folder(f"{sid}d", "توصيف المادة"),
        ]
        tree[f"{sid}t"] = [pdf(f"{sid}t{j}", f"{j}_محاضرة {j} lecture.pdf") for j in range(25)]
        tree[f"{sid}t"].append(folder(f"{sid}tr", "المراجع"))
        tree[f"{sid}tr"] = [pdf(f"{sid}r{j}", f"reference {j}.pdf") for j in range(5)]
        tree[f"{sid}p"] = [pdf(f"{sid}p{j}", f"lab {j}.pdf") for j in range(10)]
        tree[f"{sid}e1"] = [pdf(f"{sid}e1{j}", f"سلم {j}.pdf") for j in range(3)]
        tree[f"{sid}e2"] = [pdf(f"{sid}e2{j}", f"سلم {j}.pdf") for j in range(3)]
        tree[f"{sid}d"] = [pdf(f"{sid}d0", "توصيف.pdf")]
    return tree


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=500, help="عدد الطلاب المتزامنين")
    parser.add_argument("--actions", type=int, default=8, help="عدد الضغطات لكل طالب")
    parser.add_argument(
        "--tg-latency", type=float, default=0.1,
        help="زمن رد خوادم تيليغرام بالثواني لكل طلب (واقعياً 0.05–0.2)",
    )
    parser.add_argument(
        "--think", type=float, default=0.0,
        help="متوسط الثواني بين ضغطات الطالب (0 = أسوأ حالة: الكل يضغط بلا توقف)",
    )
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    tmp = tempfile.mkdtemp()
    app = await build_app(
        os.path.join(tmp, "load.db"),
        ADMIN,
        drive=FakeDrive(synthetic_tree()),
        tg_latency=args.tg_latency,
        record_calls=False,
    )
    app.ctx.activity.flush_interval = 3.0
    app.ctx.activity.start()
    async with app.sm() as s:
        # كاش جاهز (كما بعد تسخين الكاش) + طلاب مقبولون
        await s.execute(update(File).values(tg_file_id="cached-file-id"))
        for uid in range(1000, 1000 + args.users):
            s.add(User(tg_id=uid, full_name="طالب تجريبي رقم", university_id=str(uid), year=random.randint(1, 5), status=APPROVED))
        await s.commit()
        subjects = (await s.execute(select(Subject.id, Subject.year))).all()
        files = (await s.execute(select(File.id, File.subject_id, File.section))).all()
        n_files = len(files)
    files_by_subject: dict[int, list[tuple[int, str]]] = {}
    for fid, sid, sec in files:
        files_by_subject.setdefault(sid, []).append((fid, sec))

    latencies: list[float] = []
    by_kind: dict[str, list[float]] = {}
    errors = 0
    kinds = ["القائمة", "السنة", "المادة", "القسم", "تحميل ملف", "بحث"]

    async def feed(update, kind: str) -> None:
        nonlocal errors
        t0 = time.perf_counter()
        try:
            await app.dp.feed_update(app.bot, update)
        except Exception:  # noqa: BLE001
            errors += 1
        dt = time.perf_counter() - t0
        latencies.append(dt)
        by_kind.setdefault(kind, []).append(dt)

    async def student(uid: int) -> None:
        # الطلاب لا يبدؤون كلهم في نفس الجزء من الثانية
        await asyncio.sleep(random.random() * max(0.5, args.think))
        for i in range(args.actions):
            sid, year = random.choice(subjects)
            fid, sec = random.choice(files_by_subject[sid])
            step = i % 6
            kind = kinds[step]
            if step == 0:
                await feed(message_update(uid, texts.BTN_SUBJECTS), kind)
            elif step == 1:
                await feed(callback_update(uid, YearCB(year=year or 0)), kind)
            elif step == 2:
                await feed(callback_update(uid, SubjCB(id=sid)), kind)
            elif step == 3:
                await feed(callback_update(uid, SecCB(sid=sid, sec=sec)), kind)
            elif step == 4:
                await feed(callback_update(uid, FileCB(a="g", id=fid)), kind)
            else:
                await feed(message_update(uid, random.choice(["محاضرة", "lab", "سلم", "مادة رقم 1"])), kind)
            if args.think:
                await asyncio.sleep(random.uniform(0.5, 1.5) * args.think)

    print(
        f"⏳ {args.users} طالب × {args.actions} ضغطة على {len(subjects)} مادة و {n_files} ملف "
        f"(زمن تيليغرام {args.tg_latency * 1000:.0f}ms، توقف بين الضغطات {args.think}s)…"
    )
    t0 = time.perf_counter()
    await asyncio.gather(*(student(1000 + i) for i in range(args.users)))
    elapsed = time.perf_counter() - t0
    await app.ctx.activity.stop()
    await app.close()

    total = len(latencies)
    latencies.sort()
    p = lambda q: latencies[min(total - 1, int(total * q))] * 1000  # noqa: E731
    throughput = total / elapsed
    print("\n📊 النتائج")
    print(f"• الأحداث: {total} خلال {elapsed:.1f} ثانية ← {throughput:.0f} حدث/ثانية")
    print(f"• زمن المعالجة: متوسط {statistics.mean(latencies) * 1000:.0f}ms • p50 {p(0.5):.0f}ms • p95 {p(0.95):.0f}ms • p99 {p(0.99):.0f}ms")
    print(f"• أخطاء: {errors}")
    print("• حسب نوع الضغطة (متوسط / p95):")
    for kind in kinds:
        vals = sorted(by_kind.get(kind, []))
        if vals:
            print(f"   - {kind}: {statistics.mean(vals) * 1000:.0f}ms / {vals[int(len(vals) * 0.95) - 1] * 1000:.0f}ms")
    print("\nℹ️ حد تيليغرام ~30 رسالة/ثانية لكل بوت هو السقف الفعلي للإرسال.")
    print(f"   المعالجة ({throughput:.0f}/ث) أسرع من هذا السقف بـ {throughput / 30:.0f}×،")
    print("   أي أن البوت يخدم ~150 طالب يضغطون كل 5 ثوانٍ في نفس اللحظة، وآلاف المسجلين.")


if __name__ == "__main__":
    asyncio.run(main())
