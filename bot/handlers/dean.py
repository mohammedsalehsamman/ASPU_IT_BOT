"""🏛 لوحة العمادة (/dean): إعلانات، شكاوى، استبيانات، تقارير، الكادر، والتقويم الأكاديمي.

للعميد ونائبه ورئيس الدائرة، وللأدمن أيضاً. كل زر يعيد استخدام المسارات الموجودة (announce، survey، StaffCB)
حتى تبقى قواعد الصلاحيات في مكان واحد.
"""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import CalCB, DeanCB, StaffCB
from bot.context import AppContext
from bot.db.models import (
    ANN_PENDING,
    Announcement,
    CalendarEvent,
    Complaint,
    Staff,
    User,
)
from bot.filters import CanManage
from bot.handlers.common import show
from bot.handlers.coursework import survey_menu_view
from bot.handlers.official import announce_start_view
from bot.keyboards import btn, chunk, markup, short
from bot.services import academic, official
from bot.services.exams import now_local
from bot.services.reports import build_dean_report

audit = logging.getLogger("audit")

router = Router(name="dean")
router.message.filter(
    F.chat.type == ChatType.PRIVATE, CanManage(commands=("dean",), texts=texts.DEAN_BUTTONS)
)
router.callback_query.filter(CanManage(DeanCB.__prefix__, CalCB.__prefix__))

MAX_LISTED = 20


class DeanStates(StatesGroup):
    complaint_reply = State()
    event_text = State()


def _home_btn() -> list:
    return [btn("🔙 لوحة العمادة", DeanCB(a="home"))]


# ---------- الرئيسية ----------


async def _home_view(session: AsyncSession, ctx: AppContext):
    open_complaints = await session.scalar(
        select(func.count()).select_from(Complaint).where(Complaint.status == "open")
    ) or 0
    pending = await session.scalar(
        select(func.count()).select_from(Announcement).where(Announcement.status == ANN_PENDING)
    ) or 0
    staff = await session.scalar(select(func.count()).select_from(Staff)) or 0
    events = len(await academic.upcoming(session, now_local(ctx).date(), all_years=True))
    text = (
        f"🏛 <b>لوحة العمادة</b> — {html.escape(ctx.faculty_name)}\n\n"
        f"📮 شكاوى مفتوحة: {open_complaints}\n"
        f"📌 إعلانات تنتظر الاعتماد: {pending}\n"
        f"👨‍🏫 الكادر المعتمد: {staff}\n"
        f"📆 مواعيد قادمة في التقويم: {events}"
    )
    rows = [
        [btn("📌 إعلان رسمي", DeanCB(a="ann")), btn(f"📮 الشكاوى ({open_complaints})", DeanCB(a="cmp"))],
        [btn("📊 الاستبيانات", DeanCB(a="sv")), btn("📈 تقرير الآن", DeanCB(a="rep"))],
        [btn("👨‍🏫 الكادر", StaffCB(a="menu")), btn("📆 التقويم الأكاديمي", CalCB(a="home"))],
    ]
    return text, markup(rows)


@router.message(Command("dean"))
async def cmd_dean(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    text, kb = await _home_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.callback_query(DeanCB.filter(F.a == "home"))
async def dean_home(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *await _home_view(session, ctx))


@router.callback_query(DeanCB.filter(F.a == "ann"))
async def dean_announce(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    if not await official.can_write(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    await show(call, *announce_start_view())


@router.callback_query(DeanCB.filter(F.a == "sv"))
async def dean_surveys(call: CallbackQuery) -> None:
    text, kb = survey_menu_view()
    kb.inline_keyboard.append(_home_btn())
    await show(call, text, kb)


@router.callback_query(DeanCB.filter(F.a == "rep"))
async def dean_report(call: CallbackQuery, ctx: AppContext) -> None:
    await call.answer("⏳ يجري إعداد التقرير…")
    await call.message.answer(await build_dean_report(ctx))


# ---------- الشكاوى ----------


async def _may_answer(call_or_msg, session: AsyncSession, ctx: AppContext) -> bool:
    """نفس قاعدة الرد في مجموعة العمادة: العميد ونائبه ورئيس الدائرة، والأدمن فقط بلا مجموعة عمادة."""
    return await official.can_review(ctx, session, call_or_msg.from_user.id, 0)


NO_REVIEW = "⛔ الرد على الشكاوى للعميد ونائبه ورئيس الدائرة."


async def _complaints_view(session: AsyncSession):
    items = (await session.scalars(
        select(Complaint).where(Complaint.status == "open").order_by(Complaint.created_at).limit(MAX_LISTED)
    )).all()
    if not items:
        return "📮 لا توجد شكاوى مفتوحة 👌", markup([_home_btn()])
    rows = [[btn(short(f"#{c.id} {' '.join(c.text.split())}", 45), DeanCB(a="c", id=c.id))] for c in items]
    rows.append(_home_btn())
    return "📮 <b>الشكاوى المفتوحة</b> (الأقدم أولاً):", markup(rows)


@router.callback_query(DeanCB.filter(F.a == "cmp"))
async def complaints_list(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    if not await _may_answer(call, session, ctx):
        await call.answer(NO_REVIEW, show_alert=True)
        return
    await show(call, *await _complaints_view(session))


@router.callback_query(DeanCB.filter(F.a == "c"))
async def complaint_view(call: CallbackQuery, callback_data: DeanCB, session: AsyncSession, ctx: AppContext) -> None:
    if not await _may_answer(call, session, ctx):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    c = await session.get(Complaint, callback_data.id)
    if c is None:
        await call.answer("⚠️ غير موجودة.", show_alert=True)
        return
    # شكاوى قديمة أُرسلت «مجهولة» قبل إلغاء الخيار تبقى كما وُعد أصحابها
    who = "🕶 مجهول" if c.anonymous else official.complainant_line(await session.get(User, c.user_id))
    status = "✅ تم الرد" if c.status == "answered" else "⏳ مفتوحة"
    text = f"📮 <b>شكوى / مقترح #{c.id}</b> • {status}\n{who}\n🕒 {c.created_at:%Y-%m-%d}\n\n{html.escape(c.text)}"
    if c.reply:
        text += f"\n\n↩️ <b>الرد:</b>\n{html.escape(c.reply)}"
    rows = []
    if c.status == "open":
        rows.append([btn("✍️ رد", DeanCB(a="cr", id=c.id))])
    rows.append([btn(texts.BTN_BACK, DeanCB(a="cmp"))])
    await show(call, text, markup(rows))


@router.callback_query(DeanCB.filter(F.a == "cr"))
async def complaint_reply_start(
    call: CallbackQuery, callback_data: DeanCB, state: FSMContext, session: AsyncSession, ctx: AppContext
) -> None:
    if not await _may_answer(call, session, ctx):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    await state.set_state(DeanStates.complaint_reply)
    await state.update_data(complaint_id=callback_data.id)
    await call.message.answer(f"✍️ اكتب الرد على الشكوى #{callback_data.id}. يصل للطالب باسم إدارة الكلية.\n/cancel للإلغاء")
    await call.answer()


@router.message(DeanStates.complaint_reply, F.text)
async def complaint_reply_send(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    await state.clear()
    if not await _may_answer(message, session, ctx):
        return
    c = await session.get(Complaint, data.get("complaint_id", 0))
    if c is None or c.status != "open":
        await message.answer("⚠️ الشكوى غير موجودة أو تم الرد عليها.")
        return
    ok = await official.answer_complaint(bot, session, c, message.text[:2000])
    audit.info("complaint %s answered by %s from dean panel", c.id, message.from_user.id)
    await message.answer(
        "✅ وصل الرد للطالب." if ok else "⚠️ تعذر إيصال الرد (ربما أوقف الطالب البوت).",
        reply_markup=markup([[btn("📮 الشكاوى", DeanCB(a="cmp"))], _home_btn()]),
    )


# ---------- التقويم الأكاديمي ----------


async def _calendar_view(session: AsyncSession, ctx: AppContext):
    today = now_local(ctx).date()
    events = await academic.upcoming(session, today, all_years=True)
    text = "📆 <b>التقويم الأكاديمي</b>\n\n"
    if events:
        text += "\n\n".join(academic.event_line(e, today, show_scope=True) for e in events[:MAX_LISTED])
    else:
        text += "📭 لا توجد مواعيد قادمة."
    text += "\n\n⏰ يصل الطلاب تذكير قبل أسبوع وقبل يوم من كل موعد."
    rows = [[btn("➕ إضافة موعد", CalCB(a="add"))]]
    rows += [[btn(f"🗑 {short(e.title, 40)}", CalCB(a="del", id=e.id))] for e in events[:MAX_LISTED]]
    if events:
        rows.append([btn("📣 إرسال التقويم للطلاب", CalCB(a="ann"))])
    rows.append(_home_btn())
    return text, markup(rows)


@router.callback_query(CalCB.filter(F.a == "home"))
async def calendar_home(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *await _calendar_view(session, ctx))


@router.callback_query(CalCB.filter(F.a == "add"))
async def calendar_scope(call: CallbackQuery) -> None:
    buttons = [btn(name, CalCB(a="sc", v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = [[btn("🏛 كل الكلية", CalCB(a="sc", v=0))], *chunk(buttons, 2), [btn(texts.BTN_BACK, CalCB(a="home"))]]
    await show(call, "🎯 لمن هذا الموعد؟", markup(rows))


@router.callback_query(CalCB.filter(F.a == "sc"))
async def calendar_ask_text(call: CallbackQuery, callback_data: CalCB, state: FSMContext) -> None:
    if callback_data.v and callback_data.v not in texts.YEAR_NAMES:
        await call.answer("⚠️ سنة غير صالحة", show_alert=True)
        return
    await state.set_state(DeanStates.event_text)
    await state.update_data(year=callback_data.v or None)
    await call.message.answer(
        "✍️ اكتب الموعد بهذا الشكل:\n"
        "<code>20/12/2026 بدء التسجيل للفصل الثاني</code>\n"
        "ولمدة عدة أيام:\n<code>20/12/2026-25/12/2026 عطلة رأس السنة</code>\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(DeanStates.event_text, F.text)
async def calendar_add(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    parsed = academic.parse_event(message.text)
    if parsed is None:
        await message.answer("⚠️ لم أفهم التاريخ أو العنوان. مثال:\n<code>20/12/2026 بدء التسجيل</code>")
        return
    start, end, title = parsed
    if (end or start) < now_local(ctx).date():
        await message.answer("⚠️ هذا الموعد في الماضي. اكتب تاريخاً قادماً.")
        return
    data = await state.get_data()
    await state.clear()
    event = CalendarEvent(title=title, starts_on=start, ends_on=end, year=data.get("year"), created_by=message.from_user.id)
    session.add(event)
    await session.commit()
    audit.info("%s added calendar event %s %r", message.from_user.id, start, title)
    text, kb = await _calendar_view(session, ctx)
    await message.answer(f"✅ أُضيف:\n{academic.event_line(event, show_scope=True)}\n\n{text}", reply_markup=kb)


@router.callback_query(CalCB.filter(F.a == "del"))
async def calendar_delete_confirm(call: CallbackQuery, callback_data: CalCB, session: AsyncSession) -> None:
    e = await session.get(CalendarEvent, callback_data.id)
    if e is None:
        await call.answer("⚠️ غير موجود.", show_alert=True)
        return
    await show(call, f"🗑 حذف هذا الموعد؟\n\n{academic.event_line(e, show_scope=True)}", markup([
        [btn("🗑 نعم", CalCB(a="delyes", id=e.id)), btn("❌ لا", CalCB(a="home"))],
    ]))


@router.callback_query(CalCB.filter(F.a == "delyes"))
async def calendar_delete(call: CallbackQuery, callback_data: CalCB, session: AsyncSession, ctx: AppContext) -> None:
    await session.execute(delete(CalendarEvent).where(CalendarEvent.id == callback_data.id))
    await session.commit()
    audit.info("%s deleted calendar event %s", call.from_user.id, callback_data.id)
    await call.answer("🗑 حُذف")
    await show(call, *await _calendar_view(session, ctx))


@router.callback_query(CalCB.filter(F.a == "ann"))
async def calendar_announce_confirm(call: CallbackQuery) -> None:
    await show(call, "📣 إرسال المواعيد القادمة لكل الطلاب (كل طالب يصله ما يخص سنته)؟", markup([
        [btn("📣 إرسال", CalCB(a="annyes")), btn("❌ إلغاء", CalCB(a="home"))],
    ]))


@router.callback_query(CalCB.filter(F.a == "annyes"))
async def calendar_announce(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    chat_id = call.message.chat.id
    await show(call, "⏳ يجري إرسال التقويم للطلاب…", markup([_home_btn()]))
    audit.info("%s announced the academic calendar", call.from_user.id)

    async def run() -> None:
        sent = await academic.announce_calendar(bot, ctx)
        await bot.send_message(chat_id, f"✅ وصل التقويم إلى {sent} طالب.")

    ctx.spawn(run())


@router.message(StateFilter(DeanStates.complaint_reply, DeanStates.event_text))
async def text_expected(message: Message) -> None:
    await message.answer("⚠️ أرسل نصاً. /cancel للإلغاء")


# ---------- أزرار لوحة المفاتيح الثابتة (العميد ونائبه ورئيس الدائرة) ----------
# نفس شاشات اللوحة، لكن كرسالة جديدة. فلتر الراوتر يسمح بنصوص هذه الأزرار فقط.


@router.message(F.text == texts.BTN_D_ANNOUNCE)
async def kb_announce(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    if not await official.can_write(ctx, session, message.from_user.id):
        await message.answer("⛔ غير مصرح.")
        return
    text, kb = announce_start_view()
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_D_COMPLAINTS)
async def kb_complaints(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    if not await _may_answer(message, session, ctx):
        await message.answer(NO_REVIEW)
        return
    text, kb = await _complaints_view(session)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_D_STAFF)
async def kb_staff(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, is_admin: bool
) -> None:
    from bot.handlers.admin.staff import _menu_view

    await state.clear()
    text, kb = await _menu_view(session, ctx, is_admin=is_admin)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_D_CALENDAR)
async def kb_calendar(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    text, kb = await _calendar_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_D_SURVEYS)
async def kb_surveys(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, kb = survey_menu_view()
    kb.inline_keyboard.append(_home_btn())
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_D_REPORT)
async def kb_report(message: Message, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await message.answer(await build_dean_report(ctx))
