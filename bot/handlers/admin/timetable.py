"""🗓 البرنامج الأسبوعي (للأدمن): رفع ملف CSV للمحاضرات والقاعات، أو مسح البرنامج كله."""

from __future__ import annotations

import html
import io
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, TtCB
from bot.db.models import LectureSlot
from bot.handlers.common import show
from bot.keyboards import btn, markup
from bot.services import timetable

audit = logging.getLogger("audit")
router = Router(name="admin_timetable")

MAX_CSV_BYTES = 1024 * 1024


class TtStates(StatesGroup):
    upload = State()


async def _home_view(session: AsyncSession):
    slots = await session.scalar(select(func.count()).select_from(LectureSlot)) or 0
    subjects = await session.scalar(select(func.count(func.distinct(LectureSlot.subject_id)))) or 0
    text = (
        "🗓 <b>البرنامج الأسبوعي</b>\n\n"
        f"📚 مواد لها برنامج: {subjects}\n"
        f"🕘 محاضرات أسبوعية: {slots}\n\n"
        "يظهر للطالب من زر «🗓 برنامجي»، ويستطيع الدكتور إلغاء أو نقل موعد محدد من /staff."
    )
    rows = [[btn("📤 رفع البرنامج (CSV)", TtCB(a="up"))]]
    if slots:
        rows.append([btn("🗑 مسح البرنامج كله", TtCB(a="clr"))])
    rows.append([btn("🔙 لوحة الإدارة", AdmCB(a="home"))])
    return text, markup(rows)


@router.callback_query(TtCB.filter(F.a == "home"))
async def timetable_home(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await show(call, *await _home_view(session))


@router.callback_query(TtCB.filter(F.a == "up"))
async def upload_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(TtStates.upload)
    await call.message.answer(
        "📤 أرسل البرنامج كملف <b>CSV</b> بالأعمدة:\n"
        "<b>رمز المادة، اليوم، من، إلى، القاعة، النوع، الفئة، المحاضر</b>\n\n"
        "<code>code,day,start,end,room,kind,section,lecturer\n"
        "RQITC732,الأحد,10:00,11:30,قاعة 3,نظري,,د. أحمد\n"
        "RQITC732,الثلاثاء,12:00,14:00,مخبر 2,عملي,فئة 1,م. سارة</code>\n\n"
        "• يمكن كتابة اسم المادة بدل رمزها، واليوم بالعربي أو بالإنكليزي.\n"
        "• المواد الموجودة في الملف يُستبدل برنامجها بالكامل، وباقي المواد لا تتغير.\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(TtStates.upload, F.document)
async def upload_csv(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".csv", ".txt")):
        await message.answer("⚠️ أرسل ملفاً بصيغة <b>.csv</b>. /cancel للإلغاء")
        return
    if doc.file_size and doc.file_size > MAX_CSV_BYTES:
        await message.answer("⚠️ الملف كبير جداً (الحد 1MB).")
        return
    buf = await bot.download(doc, destination=io.BytesIO())
    parsed = await timetable.parse_timetable_csv(session, buf.getvalue())
    errors = "\n".join(f"• {html.escape(e)}" for e in parsed.errors[:10])
    if len(parsed.errors) > 10:
        errors += "\n…"
    if not parsed.rows:
        await message.answer(f"❌ لم أستورد أي محاضرة.\n{errors}\n\nأرسل ملفاً آخر أو /cancel")
        return
    await state.clear()
    subjects, slots = await timetable.replace_slots(session, parsed.rows)
    audit.info("admin %s uploaded timetable: %s subjects, %s slots", message.from_user.id, subjects, slots)
    lines = [f"✅ تم: {slots} محاضرة أسبوعية لـ {subjects} مادة."]
    if parsed.errors:
        lines.append(f"⚠️ أسطر مرفوضة: {len(parsed.errors)}\n{errors}")
    await message.answer("\n".join(lines))
    text, kb = await _home_view(session)
    await message.answer(text, reply_markup=kb)


@router.message(TtStates.upload)
async def upload_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("📎 أرسل ملف CSV كمستند (Document)، أو /cancel للإلغاء.")


@router.callback_query(TtCB.filter(F.a == "clr"))
async def clear_confirm(call: CallbackQuery) -> None:
    await show(call, "⚠️ مسح البرنامج الأسبوعي لكل المواد (مع تغييرات الدكاترة)؟", markup([
        [btn("🗑 نعم، امسح", TtCB(a="clryes")), btn("❌ لا", TtCB(a="home"))],
    ]))


@router.callback_query(TtCB.filter(F.a == "clryes"))
async def clear_all(call: CallbackQuery, session: AsyncSession) -> None:
    await timetable.clear_all(session)
    audit.info("admin %s cleared the timetable", call.from_user.id)
    await call.answer("🗑 مُسح البرنامج")
    await show(call, *await _home_view(session))
