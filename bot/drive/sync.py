"""مزامنة محتوى مجلد Drive مع قاعدة البيانات.

التشغيل من سطر الأوامر:
    python -m bot.drive.sync --dry-run   # يطبع الشجرة فقط
    python -m bot.drive.sync             # يكتب في قاعدة البيانات
"""

from __future__ import annotations

import argparse
import asyncio
import html
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.db.base import utcnow
from bot.db.models import GENERAL, File, Folder, Subject
from bot.drive.classify import (
    classify_section,
    classify_subject,
    load_subject_map,
    split_subject_name,
)
from bot.drive.client import DriveClient, DriveError, DriveItem
from bot.utils.arabic import normalize

log = logging.getLogger(__name__)

MAX_DEPTH = 12


@dataclass
class RawFolder:
    item: DriveItem
    folders: list["RawFolder"] = field(default_factory=list)
    files: list[DriveItem] = field(default_factory=list)

    def count_files(self) -> int:
        return len(self.files) + sum(f.count_files() for f in self.folders)


@dataclass
class RawSubject:
    item: DriveItem
    tree: RawFolder | None = None
    error: str | None = None


@dataclass
class SyncReport:
    started: datetime = field(default_factory=utcnow)
    finished: datetime | None = None
    subjects: int = 0
    folders: int = 0
    files: int = 0
    updated: int = 0
    removed: int = 0
    new_file_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    initial: bool = False
    fatal: bool = False

    @property
    def has_changes(self) -> bool:
        return bool(self.new_file_ids or self.updated or self.removed)

    def summary(self) -> str:
        # الأخطاء فيها أسماء ملفات Drive ونصوص استثناءات: قد تحوي < أو & فتكسر تنسيق HTML
        if self.fatal:
            return "❌ فشلت المزامنة:\n" + "\n".join(html.escape(e) for e in self.errors[:5])
        took = (self.finished - self.started).total_seconds() if self.finished else 0
        lines = [
            "🔄 <b>تقرير المزامنة</b>",
            f"📚 المواد: {self.subjects}",
            f"📁 المجلدات: {self.folders}",
            f"📄 الملفات: {self.files}",
            f"🆕 جديد: {len(self.new_file_ids)}",
            f"✏️ معدّل: {self.updated}",
            f"🗑 محذوف: {self.removed}",
            f"⏱ المدة: {took:.0f} ثانية",
        ]
        if self.initial:
            lines.append("ℹ️ أول مزامنة: لم تُرسل إشعارات للطلاب.")
        if self.errors:
            lines.append(f"⚠️ أخطاء ({len(self.errors)}):")
            lines.extend(f"• {html.escape(e)}" for e in self.errors[:5])
        return "\n".join(lines)


class SyncService:
    def __init__(
        self,
        drive: DriveClient,
        session_maker: async_sessionmaker | None,
        root_folder_id: str,
        subjects_map_path: str,
        concurrency: int = 8,
    ) -> None:
        self.drive = drive
        self.session_maker = session_maker
        self.root_folder_id = root_folder_id
        self.subjects_map_path = subjects_map_path
        self.concurrency = concurrency
        self.lock = asyncio.Lock()
        self._sem: asyncio.Semaphore | None = None

    # ---------- الزحف على Drive ----------

    async def _list(self, folder_id: str) -> list[DriveItem]:
        assert self._sem is not None
        async with self._sem:
            return await self.drive.list_children(folder_id)

    async def _crawl(self, item: DriveItem, depth: int = 0) -> RawFolder:
        node = RawFolder(item=item)
        children = await self._list(item.id)
        sub_folders = [c for c in children if c.is_folder]
        node.files = [c for c in children if not c.is_folder]
        if depth < MAX_DEPTH and sub_folders:
            node.folders = list(
                await asyncio.gather(*(self._crawl(f, depth + 1) for f in sub_folders))
            )
        return node

    async def _crawl_subject(self, item: DriveItem) -> RawSubject:
        try:
            return RawSubject(item=item, tree=await self._crawl(item))
        except DriveError as e:
            log.warning("crawl failed for %s: %s", item.name, e)
            return RawSubject(item=item, error=str(e))

    async def crawl(self) -> list[RawSubject]:
        self._sem = asyncio.Semaphore(self.concurrency)
        root_items = await self.drive.list_children(self.root_folder_id)
        subject_items = [i for i in root_items if i.is_folder]
        return list(await asyncio.gather(*(self._crawl_subject(i) for i in subject_items)))

    # ---------- التطبيق على قاعدة البيانات ----------

    async def run(self) -> SyncReport:
        async with self.lock:
            report = SyncReport()
            try:
                raws = await self.crawl()
            except DriveError as e:
                report.fatal = True
                report.errors.append(str(e))
                report.finished = utcnow()
                return report
            await self.apply(raws, report)
            report.finished = utcnow()
            return report

    async def apply(self, raws: list[RawSubject], report: SyncReport) -> None:
        assert self.session_maker is not None
        subject_map = load_subject_map(self.subjects_map_path)
        async with self.session_maker() as s:
            ctx = _ApplyContext(
                session=s,
                report=report,
                subjects={x.drive_id: x for x in (await s.scalars(select(Subject))).all()},
                folders={x.drive_id: x for x in (await s.scalars(select(Folder))).all()},
                files={x.drive_id: x for x in (await s.scalars(select(File))).all()},
            )
            report.initial = not ctx.files
            failed_subjects: set[int] = set()
            seen_subjects: set[str] = set()

            for raw in raws:
                code, name = split_subject_name(raw.item.name)
                subj = ctx.subjects.get(raw.item.id)
                if subj is None:
                    subj = Subject(drive_id=raw.item.id, code=code, name=name)
                    s.add(subj)
                    ctx.subjects[raw.item.id] = subj
                subj.code = code
                subj.name = name
                subj.removed = False
                if not subj.manual:
                    info = classify_subject(code, name, subject_map)
                    subj.year = info["year"]
                    subj.semester = info["semester"]
                    subj.is_elective = info["is_elective"]
                    subj.display_name = info["display_name"]
                subj.search_name = normalize(f"{subj.title} {code}")
                await s.flush()
                seen_subjects.add(raw.item.id)

                if raw.error or raw.tree is None:
                    failed_subjects.add(subj.id)
                    report.errors.append(f"{raw.item.name}: {raw.error}")
                    continue

                report.subjects += 1
                for item in raw.tree.files:
                    ctx.upsert_file(item, subj.id, None, GENERAL)
                for top in raw.tree.folders:
                    existing = ctx.folders.get(top.item.id)
                    if existing is not None and existing.section_locked:
                        section = existing.section
                    else:
                        section = classify_section(top.item.name)
                    await ctx.apply_tree(top, subj.id, None, section)

            await s.flush()

            # ما لم يعد موجوداً في Drive يُعلَّم كمحذوف
            for f in ctx.files.values():
                if (
                    f.drive_id not in ctx.seen_files
                    and not f.removed
                    and f.subject_id not in failed_subjects
                ):
                    f.removed = True
                    report.removed += 1
            for fo in ctx.folders.values():
                if fo.drive_id not in ctx.seen_folders and fo.subject_id not in failed_subjects:
                    fo.removed = True
            for sj in ctx.subjects.values():
                if sj.drive_id not in seen_subjects:
                    sj.removed = True

            await s.flush()
            report.new_file_ids = [f.id for f in ctx.new_files]
            report.files = len(ctx.seen_files)
            report.folders = len(ctx.seen_folders)
            await s.commit()


@dataclass
class _ApplyContext:
    session: AsyncSession
    report: SyncReport
    subjects: dict[str, Subject]
    folders: dict[str, Folder]
    files: dict[str, File]
    seen_folders: set[str] = field(default_factory=set)
    seen_files: set[str] = field(default_factory=set)
    new_files: list[File] = field(default_factory=list)

    async def apply_tree(
        self, raw: RawFolder, subject_id: int, parent_id: int | None, section: str
    ) -> None:
        folder = self.folders.get(raw.item.id)
        if folder is None:
            folder = Folder(drive_id=raw.item.id, name=raw.item.name, subject_id=subject_id)
            self.session.add(folder)
            self.folders[raw.item.id] = folder
        folder.name = raw.item.name
        folder.subject_id = subject_id
        folder.parent_id = parent_id
        folder.section = section
        folder.removed = False
        self.seen_folders.add(raw.item.id)
        await self.session.flush()

        for item in raw.files:
            self.upsert_file(item, subject_id, folder.id, section)
        for child in raw.folders:
            await self.apply_tree(child, subject_id, folder.id, section)

    def upsert_file(
        self, item: DriveItem, subject_id: int, folder_id: int | None, section: str
    ) -> None:
        if item.id in self.seen_files:  # نفس الملف في مكانين (اختصار)
            return
        f = self.files.get(item.id)
        if f is None:
            f = File(drive_id=item.id, name=item.name, subject_id=subject_id, added_at=utcnow())
            self.session.add(f)
            self.files[item.id] = f
            self.new_files.append(f)
        else:
            if f.drive_modified and item.modified and f.drive_modified != item.modified:
                f.tg_file_id = None  # تعدّل الملف: يُرفع من جديد عند الطلب
                self.report.updated += 1
            f.removed = False
        f.name = item.name
        f.search_name = normalize(PurePath(item.name).stem or item.name)
        f.subject_id = subject_id
        f.folder_id = folder_id
        f.section = section
        f.mime = item.mime
        f.size = item.size
        f.drive_modified = item.modified
        f.drive_created = item.created
        self.seen_files.add(item.id)


# ---------- سطر الأوامر ----------


def _print_tree(raws: list[RawSubject], subjects_map_path: str) -> None:
    from bot.drive.classify import natural_key
    from bot.texts import SECTION_LABELS

    smap = load_subject_map(subjects_map_path)
    total_files = 0
    rows = []
    for raw in raws:
        code, name = split_subject_name(raw.item.name)
        info = classify_subject(code, name, smap)
        rows.append((info["year"] or 99, info["semester"] or 99, natural_key(name), raw, code, name, info))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    for *_, raw, code, name, info in rows:
        print(f"\n📚 [{code or '-'}] {name}  → سنة {info['year']} / فصل {info['semester']}"
              f"{' (اختياري)' if info['is_elective'] else ''}")
        if raw.error or raw.tree is None:
            print(f"   ❌ خطأ: {raw.error}")
            continue
        if raw.tree.files:
            print(f"   {SECTION_LABELS[GENERAL]} (جذر المادة): {len(raw.tree.files)} ملف")
        for top in raw.tree.folders:
            sec = classify_section(top.item.name)
            n = top.count_files()
            total_files += n
            print(f"   {SECTION_LABELS[sec]} ← «{top.item.name}»: {n} ملف")
        total_files += len(raw.tree.files)
    print(f"\nالمجموع: {len(raws)} مادة، {total_files} ملف")


async def _main() -> None:
    import sys

    from bot.config import Config
    from bot.db.base import init_db, make_engine, make_session_maker

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="مزامنة مجلد Drive")
    parser.add_argument("--dry-run", action="store_true", help="اطبع الشجرة بدون كتابة")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    cfg = Config()
    if not cfg.drive_api_key:
        raise SystemExit("ضع DRIVE_API_KEY في ملف .env أولاً")
    drive = DriveClient(cfg.drive_api_key)
    try:
        if args.dry_run:
            svc = SyncService(drive, None, cfg.drive_root_folder_id, cfg.subjects_map_path)
            raws = await svc.crawl()
            _print_tree(raws, cfg.subjects_map_path)
            return
        engine = make_engine(cfg.database_path)
        await init_db(engine)
        svc = SyncService(
            drive, make_session_maker(engine), cfg.drive_root_folder_id, cfg.subjects_map_path
        )
        report = await svc.run()
        print(report.summary().replace("<b>", "").replace("</b>", ""))
        await engine.dispose()
    finally:
        await drive.close()


if __name__ == "__main__":
    asyncio.run(_main())
