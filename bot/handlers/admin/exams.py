"""إدارة مواعيد الامتحانات: رفع جدول CSV، إضافة وتعديل وحذف، إعلان الجدول للطلاب."""

from __future__ import annotations

import html
import io
import logging
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, AExCB
from bot.context import AppContext
from bot.db.models import Exam, Subject
from bot.drive.classify import natural_key
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, short
from bot.services import exams

audit = logging.getLogger("audit")
router = Router(name="admin_exams")

MAX_CSV_BYTES = 1024 * 1024
WHEN_HINT = "اكتب التاريخ والساعة بهذا الشكل:\n<code>20/12/2026 10:00</code>"


async def _home_view(session: AsyncSession, ctx: AppContext):
    upcoming = await exams.upcoming_exams(session, exams.now_local(ctx))
    text = (
        "📅 <b>الامتحانات</b>\n\n"
        f"📋 الامتحانات القادمة: {len(upcoming)}\n"
        f"⏰ التذكير: مساء اليوم السابق الساعة {ctx.exam_reminder_hour:02d}:00 "
        "(من ⚙️ الإعدادات ← ⏱ المواعيد)"
    )
    rows = [
        [btn("📤 رفع جدول CSV", AExCB(a="up")), btn("➕ إضافة امتحان", AExCB(a="add"))],
        [btn(f"📋 الامتحانات القادمة ({len(upcoming)})", AExCB(a="list"))],
    ]
    if upcoming:
        rows.append([btn("📣 إعلان الجدول للطلاب", AExCB(a="ann"))])
        rows.append([btn("🗑 حذف كل الامتحانات القادمة", AExCB(a="clr"))])
    rows.append([btn("🔙 لوحة الإدارة", AdmCB(a="home"))])
    return text, markup(rows)


@router.callback_query(AdmCB.filter(F.a == "exams"))
@router.callback_query(AExCB.filter(F.a == "home"))
async def exams_home(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *await _home_view(session, ctx))


# ---------- رفع الجدول ----------


@router.callback_query(AExCB.filter(F.a == "up"))
async def upload_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.exam_upload)
    await call.message.answer(
        "📤 أرسل جدول الامتحانات كملف <b>CSV</b> بالأعمدة:\n"
        "<b>رمز المادة، التاريخ، الساعة، القاعة، ملاحظة</b> (القاعة والملاحظة اختياريتان)\n\n"
        "<code>code,date,time,place,note\nRQITC732,20/12/2026,10:00,قاعة 3,</code>\n\n"
        "• يمكن كتابة اسم المادة بدل رمزها.\n"
        "• مادة لها امتحان قادم مسبقاً يُعدَّل موعدها بدل تكراره.\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.exam_upload, F.document)
async def upload_csv(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, bot: Bot) -> None:
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".csv", ".txt")):
        await message.answer("⚠️ أرسل ملفاً بصيغة <b>.csv</b>. /cancel للإلغاء")
        return
    if doc.file_size and doc.file_size > MAX_CSV_BYTES:
        await message.answer("⚠️ الملف كبير جداً (الحد 1MB).")
        return
    buf = await bot.download(doc, destination=io.BytesIO())
    parsed = await exams.parse_exam_csv(session, buf.getvalue())
    errors = "\n".join(f"• {html.escape(e)}" for e in parsed.errors[:10])
    if len(parsed.errors) > 10:
        errors += "\n…"
    if not parsed.rows:
        await message.answer(f"❌ لم أستورد أي امتحان.\n{errors}\n\nأرسل ملفاً آخر أو /cancel")
        return
    await state.clear()
    added, updated = await exams.upsert_exams(session, parsed.rows, exams.now_local(ctx))
    audit.info("admin %s uploaded exams: %s new, %s updated", message.from_user.id, added, updated)
    lines = [f"✅ تم: {added} امتحان جديد، {updated} معدّل."]
    if parsed.errors:
        lines.append(f"⚠️ أسطر مرفوضة: {len(parsed.errors)}\n{errors}")
    await message.answer("\n".join(lines))
    text, kb = await _home_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.message(AdminStates.exam_upload)
async def upload_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("📎 أرسل ملف CSV كمستند (Document)، أو /cancel للإلغاء.")


# ---------- إضافة امتحان يدوياً ----------


@router.callback_query(AExCB.filter(F.a == "add"))
async def add_pick_year(call: CallbackQuery) -> None:
    buttons = [btn(name, AExCB(a="year", v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = chunk(buttons, 2) + [[btn("❔ غير مصنفة", AExCB(a="year", v=0))], [btn("🔙 رجوع", AExCB(a="home"))]]
    await show(call, "➕ <b>إضافة امتحان</b>\nاختر السنة:", markup(rows))


@router.callback_query(AExCB.filter(F.a == "year"))
async def add_pick_subject(call: CallbackQuery, callback_data: AExCB, session: AsyncSession) -> None:
    q = select(Subject).where(Subject.removed.is_(False))
    if callback_data.v == 0:
        q = q.where(or_(Subject.year.is_(None), Subject.year.notin_(list(texts.YEAR_NAMES))))
    else:
        q = q.where(Subject.year == callback_data.v)
    subjects = sorted((await session.scalars(q)).all(), key=lambda x: (x.semester or 99, natural_key(x.title)))
    rows = [[btn(f"ف{x.semester or '-'} • {short(x.title, 36)}", AExCB(a="subj", id=x.id))] for x in subjects]
    rows.append([btn("🔙 رجوع", AExCB(a="add"))])
    await show(call, "➕ <b>إضافة امتحان</b>\nاختر المادة:", markup(rows))


@router.callback_query(AExCB.filter(F.a == "subj"))
async def add_when_prompt(call: CallbackQuery, callback_data: AExCB, state: FSMContext, session: AsyncSession) -> None:
    subject = await session.get(Subject, callback_data.id)
    if subject is None:
        await call.answer()
        return
    await state.set_state(AdminStates.exam_when)
    await state.update_data(subject_id=subject.id, exam_id=None)
    await call.message.answer(f"📚 {html.escape(subject.title)}\n\n{WHEN_HINT}\n\n/cancel للإلغاء")
    await call.answer()


@router.message(AdminStates.exam_when, F.text)
async def when_set(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    when = exams.parse_when_text(message.text)
    if when is None:
        await message.answer(f"⚠️ لم أفهم الموعد.\n{WHEN_HINT}")
        return
    if when < exams.now_local(ctx):
        await message.answer("⚠️ هذا الموعد مضى. اكتب موعداً قادماً.")
        return
    data = await state.get_data()
    if data.get("exam_id"):  # تعديل موعد امتحان موجود
        await state.clear()
        exam = await session.get(Exam, data["exam_id"])
        if exam is None:
            await message.answer("⚠️ الامتحان غير موجود.")
            return
        exam.starts_at, exam.reminded = when, False
        await session.commit()
        audit.info("admin %s moved exam %s to %s", message.from_user.id, exam.id, when)
        text, kb = await _card_view(session, ctx, exam.id)
        await message.answer(text, reply_markup=kb)
        return
    await state.update_data(when=when.isoformat())
    await state.set_state(AdminStates.exam_place)
    await message.answer("📍 اكتب القاعة (أو <code>-</code> بدون قاعة):")


@router.message(AdminStates.exam_place, F.text)
async def place_set(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    raw = " ".join(message.text.split())
    place = "" if raw == "-" else raw[:64]
    data = await state.get_data()
    await state.clear()
    if data.get("exam_id"):  # تعديل القاعة فقط
        exam = await session.get(Exam, data["exam_id"])
        if exam is None:
            await message.answer("⚠️ الامتحان غير موجود.")
            return
        exam.place = place
        await session.commit()
        text, kb = await _card_view(session, ctx, exam.id)
        await message.answer(text, reply_markup=kb)
        return
    row = exams.ExamRow(data["subject_id"], datetime.fromisoformat(data["when"]), place)
    added, _ = await exams.upsert_exams(session, [row], exams.now_local(ctx))
    audit.info("admin %s set exam for subject %s at %s", message.from_user.id, row.subject_id, row.starts_at)
    await message.answer("✅ أُضيف الامتحان." if added else "✅ عُدّل موعد امتحان المادة.")
    text, kb = await _home_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.message(AdminStates.exam_when)
@router.message(AdminStates.exam_place)
async def text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب نصاً، أو /cancel للإلغاء.")


# ---------- القائمة والبطاقة ----------


@router.callback_query(AExCB.filter(F.a == "list"))
async def exams_list(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    items = await exams.upcoming_exams(session, exams.now_local(ctx))
    rows = [
        [btn(f"{e.starts_at:%d/%m %H:%M} • {short(subj.title, 30)}", AExCB(a="card", id=e.id))]
        for e, subj in items[:60]
    ]
    rows.append([btn("🔙 رجوع", AExCB(a="home"))])
    text = f"📋 <b>الامتحانات القادمة</b> ({len(items)})" if items else "📭 لا توجد امتحانات قادمة."
    await show(call, text, markup(rows))


async def _card_view(session: AsyncSession, ctx: AppContext, exam_id: int):
    exam = await session.get(Exam, exam_id)
    subject = await session.get(Subject, exam.subject_id) if exam else None
    if exam is None or subject is None:
        return "⚠️ الامتحان غير موجود.", markup([[btn("🔙 رجوع", AExCB(a="list"))]])
    status = "✅ أُرسل التذكير" if exam.reminded else "⏰ التذكير لم يُرسل بعد"
    text = f"{exams.exam_line(exam, subject, exams.now_local(ctx))}\n{status}"
    rows = [
        [btn("🗓 تعديل الموعد", AExCB(a="ewhen", id=exam.id)), btn("📍 تعديل القاعة", AExCB(a="eplace", id=exam.id))],
        [btn("🗑 حذف", AExCB(a="del", id=exam.id))],
        [btn("🔙 رجوع", AExCB(a="list"))],
    ]
    return text, markup(rows)


@router.callback_query(AExCB.filter(F.a == "card"))
async def exam_card(call: CallbackQuery, callback_data: AExCB, session: AsyncSession, ctx: AppContext) -> None:
    await show(call, *await _card_view(session, ctx, callback_data.id))


@router.callback_query(AExCB.filter(F.a == "ewhen"))
async def edit_when_prompt(call: CallbackQuery, callback_data: AExCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.exam_when)
    await state.update_data(exam_id=callback_data.id)
    await call.message.answer(f"🗓 الموعد الجديد؟\n{WHEN_HINT}\n\n/cancel للإلغاء")
    await call.answer()


@router.callback_query(AExCB.filter(F.a == "eplace"))
async def edit_place_prompt(call: CallbackQuery, callback_data: AExCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.exam_place)
    await state.update_data(exam_id=callback_data.id)
    await call.message.answer("📍 اكتب القاعة الجديدة (أو <code>-</code> بدون قاعة). /cancel للإلغاء")
    await call.answer()


@router.callback_query(AExCB.filter(F.a == "del"))
async def exam_delete(call: CallbackQuery, callback_data: AExCB, session: AsyncSession, ctx: AppContext) -> None:
    exam = await session.get(Exam, callback_data.id)
    if exam is not None:
        await session.delete(exam)
        await session.commit()
        audit.info("admin %s deleted exam %s", call.from_user.id, callback_data.id)
    await call.answer("✅ حُذف")
    await exams_list(call, session, ctx)


# ---------- الإعلان والحذف الجماعي ----------


@router.callback_query(AExCB.filter(F.a == "ann"))
async def announce_confirm(call: CallbackQuery) -> None:
    await show(
        call,
        "📣 سيصل لكل طالب جدول امتحاناته القادمة (حسب «موادي» أو سنته) في رسالة واحدة. متابعة؟",
        markup([[btn("📣 نعم، أرسل", AExCB(a="annyes")), btn("❌ لا", AExCB(a="home"))]]),
    )


@router.callback_query(AExCB.filter(F.a == "annyes"))
async def announce(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    await call.answer("⏳ بدأ الإرسال…")
    chat_id = call.message.chat.id

    async def job() -> None:
        sent = await exams.announce_schedule(bot, ctx)
        audit.info("admin %s announced exam schedule to %s students", call.from_user.id, sent)
        await bot.send_message(chat_id, f"✅ وصل جدول الامتحانات لـ {sent} طالب.")

    ctx.spawn(job())


@router.callback_query(AExCB.filter(F.a == "clr"))
async def clear_confirm(call: CallbackQuery) -> None:
    await show(
        call,
        "⚠️ حذف <b>كل</b> الامتحانات القادمة؟",
        markup([[btn("🗑 نعم، احذف", AExCB(a="clryes")), btn("❌ لا", AExCB(a="home"))]]),
    )


@router.callback_query(AExCB.filter(F.a == "clryes"))
async def clear_upcoming(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await exams.delete_upcoming(session, exams.now_local(ctx))
    audit.info("admin %s cleared upcoming exams", call.from_user.id)
    await call.answer("✅ حُذفت")
    await exams_home(call, state, session, ctx)
