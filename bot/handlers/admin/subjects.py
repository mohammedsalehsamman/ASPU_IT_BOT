"""إدارة المواد: السنة والفصل، الإظهار، الاسم المعروض، أقسام المجلدات، الملفات المخفية."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, AFdCB, ASjCB
from bot.db.models import SECTIONS, File, Folder, Subject
from bot.drive.classify import natural_key
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, short
from bot.utils.arabic import normalize

router = Router(name="admin_subjects")


@router.callback_query(AdmCB.filter(F.a == "subjects"))
async def subjects_years(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    buttons = [btn(name, ASjCB(a="year", v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = chunk(buttons, 2)
    rows.append([btn("❔ غير مصنفة", ASjCB(a="year", v=0))])
    rows.append([btn("🔙 لوحة الإدارة", AdmCB(a="home"))])
    await show(
        call,
        "📚 <b>إدارة المواد</b>\nاختر السنة لعرض موادها (تظهر المواد المخفية أيضاً):",
        markup(rows),
    )


@router.callback_query(ASjCB.filter(F.a == "year"))
async def subjects_list(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    q = select(Subject).where(Subject.removed.is_(False))
    if callback_data.v == 0:
        q = q.where(or_(Subject.year.is_(None), Subject.year.notin_(list(texts.YEAR_NAMES))))
    else:
        q = q.where(Subject.year == callback_data.v)
    subjects = sorted((await session.scalars(q)).all(), key=lambda x: (x.semester or 99, natural_key(x.title)))
    rows = [
        [
            btn(
                f"{'🙈 ' if not s.is_visible else ''}ف{s.semester or '-'} • {short(s.title, 34)}",
                ASjCB(a="card", id=s.id),
            )
        ]
        for s in subjects
    ]
    rows.append([btn("🔙 رجوع", AdmCB(a="subjects"))])
    title = "غير مصنفة" if callback_data.v == 0 else texts.year_label(callback_data.v)
    await show(call, f"📚 <b>{title}</b> — {len(subjects)} مادة", markup(rows))


async def _subject_card(session: AsyncSession, subj: Subject):
    from bot.views import section_counts

    counts = await section_counts(session, subj.id)
    counts_text = " • ".join(f"{texts.SECTION_LABELS[k]} {v}" for k, v in counts.items()) or "لا ملفات"
    text = (
        f"📚 <b>{html.escape(subj.title)}</b>\n"
        f"📁 اسم المجلد: {html.escape(subj.name)}\n"
        f"🔖 الرمز: <code>{subj.code or '-'}</code>\n"
        f"🎓 {texts.year_label(subj.year)} • {texts.semester_label(subj.semester)}\n"
        f"👁 {'ظاهرة' if subj.is_visible else 'مخفية'}"
        + (" • ✋ معدلة يدوياً" if subj.manual else "")
        + f"\n\n{counts_text}"
    )
    sid = subj.id
    rows = [
        [btn("🎓 السنة والفصل", ASjCB(a="edity", id=sid)), btn("✏️ الاسم المعروض", ASjCB(a="name", id=sid))],
        [btn("🙈 إخفاء المادة" if subj.is_visible else "👁 إظهار المادة", ASjCB(a="vis", id=sid))],
        [btn("🗂 أقسام المجلدات", ASjCB(a="folders", id=sid)), btn("🙈 الملفات المخفية", ASjCB(a="hidden", id=sid))],
    ]
    if subj.manual:
        rows.append([btn("♻️ إلغاء التعديل اليدوي (تلقائي)", ASjCB(a="auto", id=sid))])
    rows.append([btn("🔙 رجوع", ASjCB(a="year", v=subj.year if subj.year in texts.YEAR_NAMES else 0))])
    return text, markup(rows)


async def _get(session: AsyncSession, call: CallbackQuery, sid: int) -> Subject | None:
    subj = await session.get(Subject, sid)
    if subj is None:
        await call.answer("⚠️ المادة غير موجودة.", show_alert=True)
    return subj


@router.callback_query(ASjCB.filter(F.a == "card"))
async def subject_card(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    if subj := await _get(session, call, callback_data.id):
        await show(call, *await _subject_card(session, subj))


@router.callback_query(ASjCB.filter(F.a == "vis"))
async def subject_visibility(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    if subj := await _get(session, call, callback_data.id):
        subj.is_visible = not subj.is_visible
        await session.commit()
        await show(call, *await _subject_card(session, subj))


@router.callback_query(ASjCB.filter(F.a == "auto"))
async def subject_auto(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    if subj := await _get(session, call, callback_data.id):
        subj.manual = False
        await session.commit()
        await call.answer("♻️ ستُطبق الخريطة/الاستنتاج التلقائي في المزامنة القادمة.", show_alert=True)
        await show(call, *await _subject_card(session, subj))


@router.callback_query(ASjCB.filter(F.a == "edity"))
async def subject_year_menu(call: CallbackQuery, callback_data: ASjCB) -> None:
    sid = callback_data.id
    buttons = [btn(name, ASjCB(a="sety", id=sid, v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = chunk(buttons, 2) + [
        [btn("❔ غير مصنفة", ASjCB(a="sets", id=sid, v=0))],
        [btn("🔙 رجوع", ASjCB(a="card", id=sid))],
    ]
    await show(call, "🎓 اختر السنة:", markup(rows))


@router.callback_query(ASjCB.filter(F.a == "sety"))
async def subject_semester_menu(call: CallbackQuery, callback_data: ASjCB) -> None:
    sid, y = callback_data.id, callback_data.v
    first, second = 2 * y - 1, 2 * y
    rows = [
        [
            btn(texts.semester_label(first), ASjCB(a="sets", id=sid, v=y * 100 + first)),
            btn(texts.semester_label(second), ASjCB(a="sets", id=sid, v=y * 100 + second)),
        ],
        [btn("بدون فصل (اختيارية/سنوية)", ASjCB(a="sets", id=sid, v=y * 100))],
        [btn("🔙 رجوع", ASjCB(a="edity", id=sid))],
    ]
    await show(call, f"📅 {texts.year_label(y)} — اختر الفصل:", markup(rows))


@router.callback_query(ASjCB.filter(F.a == "sets"))
async def subject_set_semester(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    if subj := await _get(session, call, callback_data.id):
        year, sem = divmod(callback_data.v, 100)
        subj.year = year or None
        subj.semester = sem or None
        subj.manual = True
        await session.commit()
        await call.answer("✅ تم الحفظ")
        await show(call, *await _subject_card(session, subj))


@router.callback_query(ASjCB.filter(F.a == "name"))
async def subject_name_prompt(call: CallbackQuery, callback_data: ASjCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.subject_name)
    await state.update_data(sid=callback_data.id)
    await call.message.answer("✏️ أرسل الاسم الجديد للمادة كما سيظهر للطلاب.\nأرسل - للعودة لاسم مجلد Drive. /cancel للإلغاء")
    await call.answer()


@router.message(AdminStates.subject_name, F.text)
async def subject_name_set(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    await state.clear()
    subj = await session.get(Subject, data["sid"])
    if subj is None:
        return
    name = message.text.strip()[:200]
    subj.display_name = None if name == "-" else name
    subj.manual = True
    subj.search_name = normalize(f"{subj.title} {subj.code}")
    await session.commit()
    text, kb = await _subject_card(session, subj)
    await message.answer(text, reply_markup=kb)


# ---------- أقسام المجلدات ----------


async def _folders_view(session: AsyncSession, sid: int):
    folders = sorted(
        (
            await session.scalars(
                select(Folder).where(Folder.subject_id == sid, Folder.parent_id.is_(None), Folder.removed.is_(False))
            )
        ).all(),
        key=lambda f: natural_key(f.name),
    )
    rows = [
        [btn(f"{texts.SECTION_LABELS[f.section]}{' ✋' if f.section_locked else ''} ← {short(f.name, 30)}", AFdCB(a="pick", id=f.id))]
        for f in folders
    ]
    rows.append([btn("🔙 رجوع", ASjCB(a="card", id=sid))])
    text = (
        "🗂 <b>أقسام المجلدات الرئيسية</b>\n"
        "اضغط على مجلد لتغيير القسم الذي يظهر فيه (نظري/عملي/دورات…).\n"
        "✋ = تم تحديده يدوياً"
    )
    return text, markup(rows)


@router.callback_query(ASjCB.filter(F.a == "folders"))
async def subject_folders(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    await show(call, *await _folders_view(session, callback_data.id))


@router.callback_query(AFdCB.filter(F.a == "pick"))
async def folder_pick(call: CallbackQuery, callback_data: AFdCB, session: AsyncSession) -> None:
    folder = await session.get(Folder, callback_data.id)
    if folder is None:
        await call.answer()
        return
    buttons = [
        btn(("✅ " if folder.section == sec else "") + texts.SECTION_LABELS[sec], AFdCB(a="set", id=folder.id, v=i))
        for i, sec in enumerate(SECTIONS)
    ]
    rows = chunk(buttons, 2) + [[btn("🔙 رجوع", ASjCB(a="folders", id=folder.subject_id))]]
    await show(call, f"📁 {html.escape(folder.name)}\nاختر القسم:", markup(rows))


async def _descendant_ids(session: AsyncSession, folder: Folder) -> list[int]:
    all_folders = (await session.execute(select(Folder.id, Folder.parent_id).where(Folder.subject_id == folder.subject_id))).all()
    children: dict[int, list[int]] = {}
    for fid, pid in all_folders:
        if pid is not None:
            children.setdefault(pid, []).append(fid)
    result, stack = [], [folder.id]
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(children.get(current, []))
    return result


@router.callback_query(AFdCB.filter(F.a == "set"))
async def folder_set_section(call: CallbackQuery, callback_data: AFdCB, session: AsyncSession) -> None:
    folder = await session.get(Folder, callback_data.id)
    if folder is None or not 0 <= callback_data.v < len(SECTIONS):
        await call.answer()
        return
    section = SECTIONS[callback_data.v]
    ids = await _descendant_ids(session, folder)
    await session.execute(update(Folder).where(Folder.id.in_(ids)).values(section=section))
    await session.execute(update(File).where(File.folder_id.in_(ids)).values(section=section))
    folder.section_locked = True
    await session.commit()
    await call.answer(f"✅ نُقل إلى {texts.SECTION_LABELS[section]}")
    await show(call, *await _folders_view(session, folder.subject_id))


# ---------- الملفات المخفية ----------


async def _hidden_view(session: AsyncSession, sid: int):
    files = (
        await session.scalars(select(File).where(File.subject_id == sid, File.is_hidden.is_(True), File.removed.is_(False)))
    ).all()
    rows = [[btn(f"👁 إظهار: {short(f.name, 36)}", ASjCB(a="unhide", id=f.id, v=sid))] for f in files]
    rows.append([btn("🔙 رجوع", ASjCB(a="card", id=sid))])
    text = (
        f"🙈 <b>الملفات المخفية</b> ({len(files)})\n"
        "لإخفاء ملف: افتحه من البوت واضغط «🙈 إخفاء عن الطلاب» أسفله."
    )
    return text, markup(rows)


@router.callback_query(ASjCB.filter(F.a == "hidden"))
async def hidden_files(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    await show(call, *await _hidden_view(session, callback_data.id))


@router.callback_query(ASjCB.filter(F.a == "unhide"))
async def unhide_file(call: CallbackQuery, callback_data: ASjCB, session: AsyncSession) -> None:
    f = await session.get(File, callback_data.id)
    if f:
        f.is_hidden = False
        await session.commit()
    await call.answer("👁 أصبح ظاهراً")
    await show(call, *await _hidden_view(session, callback_data.v))
