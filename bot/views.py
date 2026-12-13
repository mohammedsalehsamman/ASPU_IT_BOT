"""بناء شاشات التصفح: كل دالة تعيد (النص، الأزرار)."""

from __future__ import annotations

import html
import math
from dataclasses import dataclass

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import (
    AllCB,
    AsgCB,
    CtbCB,
    FileCB,
    FoldCB,
    MyCB,
    NavCB,
    PageCB,
    SecCB,
    SubjCB,
    TchCB,
    YearCB,
)
from bot.db.models import (
    APPROVED,
    VISIBLE_FILE,
    VISIBLE_FOLDER,
    VISIBLE_SUBJECT,
    Assignment,
    Contribution,
    CourseGroup,
    CourseMaterial,
    Favorite,
    File,
    Folder,
    Subject,
    UserSubject,
)
from bot.drive.classify import natural_key
from bot.keyboards import (
    btn,
    chunk,
    file_icon,
    markup,
    noop,
    pagination_row,
    short,
    url_btn,
)
from bot.services import teaching
from bot.utils.arabic import normalize

PAGE_SIZE = 12
SEND_ALL_LIMIT = 60

View = tuple[str, InlineKeyboardMarkup]


def _years_button() -> list:
    return [btn(texts.BTN_YEARS, NavCB(to="years"))]


# ---------- السنوات والمواد ----------


async def years_view(s: AsyncSession) -> View:
    years = set((await s.scalars(select(Subject.year).where(VISIBLE_SUBJECT).distinct())).all())
    buttons = [btn(f"🎓 {texts.YEAR_NAMES[y]}", YearCB(year=y)) for y in sorted(texts.YEAR_NAMES) if y in years]
    rows = chunk(buttons, 2)
    if None in years or any(y not in texts.YEAR_NAMES for y in years if y is not None):
        rows.append([btn(texts.OTHER_YEAR, YearCB(year=0))])
    text = "🗂 <b>اختر السنة الدراسية</b>"
    if not buttons and not rows:
        text = "⏳ لم تتم مزامنة المواد بعد. حاول بعد دقائق."
    return text, markup(rows)


async def year_view(s: AsyncSession, year: int) -> View:
    q = select(Subject).where(VISIBLE_SUBJECT)
    if year == 0:
        q = q.where(or_(Subject.year.is_(None), Subject.year.notin_(list(texts.YEAR_NAMES))))
    else:
        q = q.where(Subject.year == year)
    subjects = list((await s.scalars(q)).all())
    subjects.sort(key=lambda x: (x.semester or 99, natural_key(x.title)))

    rows: list[list] = []
    groups: dict[int | None, list[Subject]] = {}
    for subj in subjects:
        groups.setdefault(subj.semester, []).append(subj)
    for sem, items in groups.items():
        if len(groups) > 1 or sem:
            rows.append([noop(f"— {texts.semester_label(sem)} —")])
        rows.extend(chunk([btn(short(x.title, 30), SubjCB(id=x.id)) for x in items], 2))
    rows.append(_years_button())

    title = texts.OTHER_YEAR if year == 0 else f"🎓 {texts.year_label(year)}"
    text = f"<b>{title}</b>\n\nاختر المادة 👇" if subjects else f"<b>{title}</b>\n\nلا توجد مواد."
    return text, markup(rows)


async def section_counts(s: AsyncSession, subject_id: int) -> dict[str, int]:
    rows = await s.execute(
        select(File.section, func.count())
        .where(File.subject_id == subject_id, VISIBLE_FILE)
        .group_by(File.section)
    )
    return {sec: n for sec, n in rows.all()}


async def subject_accessible(s: AsyncSession, subject_id: int, is_admin: bool = False) -> Subject | None:
    """فحص الصلاحية الموحّد: يمنع فتح مادة مخفية عبر أزرار مزوّرة."""
    subj = await s.get(Subject, subject_id)
    if subj is None or subj.removed:
        return None
    if not subj.is_visible and not is_admin:
        return None
    return subj


async def folder_accessible(s: AsyncSession, folder_id: int, is_admin: bool = False) -> Folder | None:
    folder = await s.get(Folder, folder_id)
    if folder is None or folder.removed or (folder.is_hidden and not is_admin):
        return None
    if await subject_accessible(s, folder.subject_id, is_admin) is None:
        return None
    return folder


def _unavailable() -> View:
    return texts.SUBJECT_UNAVAILABLE, markup([_years_button()])


async def is_my_subject(s: AsyncSession, user_id: int, subject_id: int) -> bool:
    return await s.get(UserSubject, (user_id, subject_id)) is not None


async def approved_contributions_count(s: AsyncSession, subject_id: int) -> int:
    return await s.scalar(
        select(func.count()).where(Contribution.subject_id == subject_id, Contribution.status == APPROVED)
    ) or 0


def _contact_rows(staff_rows, user_id: int, subject_id: int) -> list:
    """أزرار مراسلة الدكاترة حسب اختيار كل منهم: عبر البوت، مباشرة، أو الاثنان."""
    rows = []
    for st, prefs, username in staff_rows:
        if st.role not in teaching.TEACHING_ROLES or st.tg_id == user_id:
            continue
        if prefs is not None and not prefs.accepting:
            continue
        mode = prefs.contact_mode if prefs is not None else "relay"
        direct = mode in ("direct", "both") and username
        relay = mode in ("relay", "both") or not direct
        row = []
        if relay:
            row.append(btn(f"✉️ راسل {short(st.official_name, 22)}", TchCB(a="msg", id=st.tg_id, sid=subject_id)))
        if direct:
            row.append(url_btn(f"💬 {short(st.official_name, 22)}", f"https://t.me/{username}"))
        rows.append(row)
        if len(rows) >= 3:
            break
    return rows


async def subject_view(
    s: AsyncSession,
    subject_id: int,
    user_id: int | None = None,
    is_admin: bool = False,
    can_contribute: bool = False,
) -> View:
    subj = await subject_accessible(s, subject_id, is_admin)
    if subj is None:
        return _unavailable()
    counts = await section_counts(s, subject_id)
    buttons = [
        btn(f"{texts.SECTION_LABELS[sec]} ({counts[sec]})", SecCB(sid=subject_id, sec=sec))
        for sec in texts.SECTION_ORDER
        if counts.get(sec)
    ]
    rows = chunk(buttons[:3], 3) + chunk(buttons[3:], 2)
    contributions = await approved_contributions_count(s, subject_id)
    contrib_row = []
    if contributions:
        contrib_row.append(btn(f"👥 مساهمات الطلاب ({contributions})", CtbCB(a="list", sid=subject_id)))
    if can_contribute and user_id:
        contrib_row.append(btn("📤 ساهم بملف", CtbCB(a="new", sid=subject_id)))
    rows.append(contrib_row)
    staff_rows = await teaching.staff_for_subject(s, subject_id)
    materials = await s.scalar(
        select(func.count()).select_from(CourseMaterial).where(CourseMaterial.subject_id == subject_id)
    )
    if materials:
        rows.append([btn(f"📢 من الدكتور ({materials})", TchCB(a="list", sid=subject_id))])
    assignments = await s.scalar(
        select(func.count()).select_from(Assignment).where(Assignment.subject_id == subject_id)
    )
    if assignments:
        rows.append([btn(f"📝 الوظائف ({assignments})", AsgCB(a="list", sid=subject_id))])
    if user_id:
        rows.extend(_contact_rows(staff_rows, user_id, subject_id))
        mine = await is_my_subject(s, user_id, subject_id)
        rows.append([btn("📌 إزالة من موادي" if mine else "📌 أضف لموادي", MyCB(a="ts", id=subject_id))])
        if mine:
            group = await s.get(CourseGroup, subject_id)
            if group and group.invite_link and group.status == "active":
                rows.append([url_btn("👥 انضم لمجموعة المادة", group.invite_link)])
    rows.append([btn(texts.BTN_BACK, YearCB(year=subj.year if subj.year in texts.YEAR_NAMES else 0)), *_years_button()])
    lines = [f"📚 <b>{html.escape(subj.title)}</b>"]
    if subj.code:
        lines.append(f"🔖 الرمز: <code>{subj.code}</code>")
    lines.append(f"🎓 {texts.year_label(subj.year)} • {texts.semester_label(subj.semester)}")
    if subj.is_elective:
        lines.append("✳️ مادة اختيارية")
    if staff_rows:
        lines.append("👨‍🏫 " + "، ".join(f"{html.escape(st.official_name)} ✅" for st, _, _ in staff_rows))
    lines.append("")
    lines.append("اختر القسم 👇" if buttons or contributions or materials or assignments else "📭 لا يوجد محتوى في هذه المادة بعد.")
    return "\n".join(lines), markup(rows)


# ---------- الأقسام والمجلدات ----------


@dataclass
class Listing:
    folders: list[Folder]
    files: list[File]


async def _children(s: AsyncSession, folder_id: int) -> Listing:
    folders = list(
        (await s.scalars(select(Folder).where(Folder.parent_id == folder_id, VISIBLE_FOLDER))).all()
    )
    files = list((await s.scalars(select(File).where(File.folder_id == folder_id, VISIBLE_FILE))).all())
    return Listing(folders, files)


async def _top_folders(s: AsyncSession, subject_id: int, section: str) -> list[Folder]:
    return list(
        (
            await s.scalars(
                select(Folder).where(
                    Folder.subject_id == subject_id,
                    Folder.parent_id.is_(None),
                    Folder.section == section,
                    VISIBLE_FOLDER,
                )
            )
        ).all()
    )


async def section_listing(s: AsyncSession, subject_id: int, section: str) -> Listing:
    """إذا كان للقسم مجلد واحد (الحالة المعتادة) نعرض محتواه مباشرة."""
    tops = await _top_folders(s, subject_id, section)
    root_files = list(
        (
            await s.scalars(
                select(File).where(
                    File.subject_id == subject_id,
                    File.folder_id.is_(None),
                    File.section == section,
                    VISIBLE_FILE,
                )
            )
        ).all()
    )
    if len(tops) == 1 and not root_files:
        return await _children(s, tops[0].id)
    return Listing(tops, root_files)


def _sorted(listing: Listing) -> Listing:
    listing.folders.sort(key=lambda f: natural_key(f.name))
    listing.files.sort(key=lambda f: natural_key(f.name))
    return listing


def _listing_rows(listing: Listing, page: int, make_page_cb, all_cb: AllCB | None) -> list[list]:
    items = [("d", f) for f in listing.folders] + [("f", f) for f in listing.files]
    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    rows: list[list] = []
    for kind, obj in items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]:
        if kind == "d":
            rows.append([btn(f"📁 {short(obj.name)}", FoldCB(id=obj.id))])
        else:
            rows.append([btn(f"{file_icon(obj.name, obj.mime)} {short(obj.name)}", FileCB(a="g", id=obj.id))])
    rows.append(pagination_row(page, pages, make_page_cb))
    if all_cb and listing.files:
        rows.append([btn(f"📥 إرسال كل الملفات ({len(listing.files)})", all_cb)])
    return rows


def _summary(listing: Listing) -> str:
    parts = []
    if listing.folders:
        parts.append(f"📁 {len(listing.folders)} مجلد")
    if listing.files:
        parts.append(f"📄 {len(listing.files)} ملف")
    return " • ".join(parts) if parts else "📭 فارغ"


async def section_view(
    s: AsyncSession, subject_id: int, section: str, page: int = 0, is_admin: bool = False
) -> View:
    subj = await subject_accessible(s, subject_id, is_admin)
    if subj is None:
        return _unavailable()
    listing = _sorted(await section_listing(s, subject_id, section))
    rows = _listing_rows(
        listing,
        page,
        lambda p: SecCB(sid=subject_id, sec=section, p=p),
        AllCB(kind="s", id=subject_id, sec=section),
    )
    rows.append([btn(texts.BTN_BACK, SubjCB(id=subject_id)), *_years_button()])
    text = (
        f"📚 <b>{html.escape(subj.title)}</b> › {texts.SECTION_LABELS.get(section, section)}\n\n"
        f"{_summary(listing)}"
    )
    return text, markup(rows)


async def _folder_back(s: AsyncSession, folder: Folder):
    if folder.parent_id is None:
        return SecCB(sid=folder.subject_id, sec=folder.section)
    parent = await s.get(Folder, folder.parent_id)
    if parent is None:
        return SecCB(sid=folder.subject_id, sec=folder.section)
    if parent.parent_id is None:
        tops = await _top_folders(s, folder.subject_id, folder.section)
        root_files = await s.scalar(
            select(func.count()).where(
                File.subject_id == folder.subject_id,
                File.folder_id.is_(None),
                File.section == folder.section,
                VISIBLE_FILE,
            )
        )
        if len(tops) == 1 and not root_files:
            return SecCB(sid=folder.subject_id, sec=folder.section)
    return FoldCB(id=parent.id)


async def folder_view(s: AsyncSession, folder_id: int, page: int = 0, is_admin: bool = False) -> View:
    folder = await folder_accessible(s, folder_id, is_admin)
    if folder is None:
        return "⚠️ هذا المجلد غير متاح.", markup([_years_button()])
    subj = await s.get(Subject, folder.subject_id)
    listing = _sorted(await _children(s, folder_id))
    rows = _listing_rows(
        listing, page, lambda p: FoldCB(id=folder_id, p=p), AllCB(kind="f", id=folder_id)
    )
    rows.append([btn(texts.BTN_BACK, await _folder_back(s, folder)), *_years_button()])
    text = (
        f"📚 <b>{html.escape(subj.title if subj else '')}</b> › "
        f"{texts.SECTION_LABELS.get(folder.section, '')} › 📁 {html.escape(folder.name)}\n\n"
        f"{_summary(listing)}"
    )
    return text, markup(rows)


async def files_for_send_all(s: AsyncSession, cb: AllCB, user_id: int, is_admin: bool = False) -> list[int]:
    if cb.kind == "s":
        if await subject_accessible(s, cb.id, is_admin) is None:
            return []
        listing = await section_listing(s, cb.id, cb.sec)
    elif cb.kind == "f":
        if await folder_accessible(s, cb.id, is_admin) is None:
            return []
        listing = await _children(s, cb.id)
    else:
        listing = Listing([], await favorite_files(s, user_id))
    return [f.id for f in _sorted(listing).files][:SEND_ALL_LIMIT]


# ---------- المفضلة وآخر الإضافات والبحث ----------


async def favorite_files(s: AsyncSession, user_id: int) -> list[File]:
    return list(
        (
            await s.scalars(
                select(File)
                .join(Favorite, Favorite.file_id == File.id)
                .join(Subject, Subject.id == File.subject_id)
                .where(Favorite.user_id == user_id, VISIBLE_FILE, VISIBLE_SUBJECT)
                .order_by(Favorite.created_at.desc())
            )
        ).all()
    )


async def _subject_titles(s: AsyncSession, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = (await s.scalars(select(Subject).where(Subject.id.in_(ids)))).all()
    return {x.id: x.title for x in rows}


def _file_rows(files: list[File], titles: dict[int, str]) -> list[list]:
    return [
        [
            btn(
                f"{file_icon(f.name, f.mime)} {short(f.name, 30)} • {short(titles.get(f.subject_id, ''), 18)}",
                FileCB(a="g", id=f.id),
            )
        ]
        for f in files
    ]


async def favorites_view(s: AsyncSession, user_id: int, page: int = 0) -> View:
    files = await favorite_files(s, user_id)
    if not files:
        return "⭐ <b>المفضلة</b>\n\nلا توجد ملفات بعد. أضف أي ملف بالضغط على ⭐ أسفله.", markup([])
    pages = max(1, math.ceil(len(files) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    part = files[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = _file_rows(part, await _subject_titles(s, {f.subject_id for f in part}))
    rows.append(pagination_row(page, pages, lambda p: PageCB(what="favs", p=p)))
    rows.append([btn(f"📥 إرسال الكل ({min(len(files), SEND_ALL_LIMIT)})", AllCB(kind="v", id=0))])
    return f"⭐ <b>المفضلة</b> ({len(files)})", markup(rows)


async def latest_view(s: AsyncSession, page: int = 0, limit: int = 60) -> View:
    files = list(
        (
            await s.scalars(
                select(File)
                .join(Subject, Subject.id == File.subject_id)
                .where(VISIBLE_FILE, VISIBLE_SUBJECT)
                .order_by(File.added_at.desc(), File.drive_created.desc())
                .limit(limit)
            )
        ).all()
    )
    if not files:
        return "🆕 لا توجد ملفات بعد.", markup([])
    pages = max(1, math.ceil(len(files) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    part = files[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    rows = _file_rows(part, await _subject_titles(s, {f.subject_id for f in part}))
    rows.append(pagination_row(page, pages, lambda p: PageCB(what="latest", p=p)))
    return "🆕 <b>آخر الإضافات</b>", markup(rows)


MAX_SEARCH_TERMS = 6


def _like_terms(column, query: str):
    # حد لعدد الكلمات: كل كلمة = شرط LIKE على كامل الجدول
    terms = [t for t in normalize(query[:100]).split() if t][:MAX_SEARCH_TERMS]
    escaped = [t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for t in terms]
    return [column.like(f"%{t}%", escape="\\") for t in escaped]


async def search(s: AsyncSession, query: str, file_limit: int = 20, subject_limit: int = 8):
    subj_conds = _like_terms(Subject.search_name, query)
    file_conds = _like_terms(File.search_name, query)
    if not subj_conds:
        return [], []
    subjects = list(
        (await s.scalars(select(Subject).where(VISIBLE_SUBJECT, *subj_conds).limit(subject_limit))).all()
    )
    files = list(
        (
            await s.scalars(
                select(File)
                .join(Subject, Subject.id == File.subject_id)
                .where(VISIBLE_FILE, VISIBLE_SUBJECT, *file_conds)
                .order_by(File.downloads.desc())
                .limit(file_limit)
            )
        ).all()
    )
    return subjects, files


async def search_view(s: AsyncSession, query: str) -> View:
    subjects, files = await search(s, query)
    if not subjects and not files:
        return texts.NO_RESULTS, markup([])
    rows = [[btn(f"📚 {short(x.title)}", SubjCB(id=x.id))] for x in subjects]
    rows += _file_rows(files, await _subject_titles(s, {f.subject_id for f in files}))
    text = f"🔍 نتائج البحث عن «{html.escape(query)}»:\n📚 {len(subjects)} مادة • 📄 {len(files)} ملف"
    return text, markup(rows)


# ---------- 📌 موادي ----------


async def my_subject_ids(s: AsyncSession, user_id: int) -> set[int]:
    return set((await s.scalars(select(UserSubject.subject_id).where(UserSubject.user_id == user_id))).all())


async def relevant_subject_ids(s: AsyncSession, user_id: int, year: int | None) -> set[int]:
    """مواد الطالب لأغراض الإشعارات: «موادي» إن اختارها، وإلا كل مواد سنته."""
    return await my_subject_ids(s, user_id) or await year_subject_ids(s, year)


async def year_subject_ids(s: AsyncSession, year: int | None) -> set[int]:
    if not year:
        return set()
    return set((await s.scalars(select(Subject.id).where(Subject.year == year, VISIBLE_SUBJECT))).all())


async def my_subjects_view(s: AsyncSession, user_id: int) -> View:
    subjects = list(
        (
            await s.scalars(
                select(Subject)
                .join(UserSubject, UserSubject.subject_id == Subject.id)
                .where(UserSubject.user_id == user_id, VISIBLE_SUBJECT)
            )
        ).all()
    )
    subjects.sort(key=lambda x: (x.year or 99, x.semester or 99, natural_key(x.title)))
    rows = chunk([btn(short(x.title, 30), SubjCB(id=x.id)) for x in subjects], 2)
    rows.append([btn("✏️ تعديل موادي", MyCB(a="edit"))])
    if subjects:
        text = (
            f"📌 <b>موادي</b> ({len(subjects)})\n\n"
            "تصلك إشعارات المحاضرات الجديدة لهذه المواد فقط."
        )
    else:
        text = (
            "📌 <b>موادي</b>\n\n"
            "لم تختر موادك بعد. اختر المواد المسجلة بها هذا الفصل (حتى لو من سنوات مختلفة)، "
            "لتظهر هنا مباشرة وتصلك إشعاراتها فقط.\n"
            "إذا لم تخترها تصلك إشعارات مواد سنتك كاملة."
        )
    return text, markup(rows)


async def my_edit_years_view(s: AsyncSession) -> View:
    years = set((await s.scalars(select(Subject.year).where(VISIBLE_SUBJECT).distinct())).all())
    buttons = [btn(f"🎓 {texts.YEAR_NAMES[y]}", MyCB(a="year", v=y)) for y in sorted(texts.YEAR_NAMES) if y in years]
    rows = chunk(buttons, 2)
    if None in years:
        rows.append([btn(texts.OTHER_YEAR, MyCB(a="year", v=0))])
    rows.append([btn("✅ تم", MyCB(a="list"))])
    return "✏️ <b>تعديل موادي</b>\nاختر السنة ثم اضغط على المواد لإضافتها أو إزالتها:", markup(rows)


async def my_edit_year_view(s: AsyncSession, user_id: int, year: int) -> View:
    q = select(Subject).where(VISIBLE_SUBJECT)
    q = q.where(Subject.year.is_(None)) if year == 0 else q.where(Subject.year == year)
    subjects = sorted((await s.scalars(q)).all(), key=lambda x: (x.semester or 99, natural_key(x.title)))
    mine = await my_subject_ids(s, user_id)
    rows = [
        [btn(f"{'✅' if x.id in mine else '⬜️'} {short(x.title, 34)}", MyCB(a="t", id=x.id, v=year))]
        for x in subjects
    ]
    rows.append([btn("🔙 السنوات", MyCB(a="edit")), btn("✅ تم", MyCB(a="list"))])
    title = texts.OTHER_YEAR if year == 0 else texts.year_label(year)
    return f"✏️ <b>{title}</b>\nاضغط على المادة للإضافة/الإزالة (المختار: {len(mine)})", markup(rows)
