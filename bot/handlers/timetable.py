"""🗓 برنامجي: محاضرات اليوم والأسبوع والتقويم الأكاديمي للطالب، وتغيير الدكتور لموعد محاضرة محددة."""

from __future__ import annotations

import html
import logging
from datetime import date

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import TchCB, TtCB
from bot.context import AppContext
from bot.db.models import (
    SLOT_CANCELLED,
    SLOT_MOVED,
    LectureSlot,
    Staff,
    Subject,
    TimetableOptIn,
    User,
)
from bot.filters import IsApproved, IsTeacher
from bot.handlers.common import show
from bot.keyboards import btn, markup
from bot.services import academic, roles, teaching, timetable
from bot.services.exams import now_local

log = logging.getLogger("audit")

student_router = Router(name="timetable_student")
student_router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
student_router.callback_query.filter(IsApproved())

teacher_router = Router(name="timetable_teacher")
teacher_router.message.filter(F.chat.type == ChatType.PRIVATE, IsTeacher())
teacher_router.callback_query.filter(IsTeacher())


class SlotEdit(StatesGroup):
    cancel_note = State()
    move = State()


# ======================== الطالب ========================


async def _subject_ids(session: AsyncSession, user: User | None, user_id: int) -> set[int]:
    """الكادر: مواده المعيّنة. الطالب: موادي، وإلا مواد سنته."""
    if await session.get(Staff, user_id) is not None:
        ids = await roles.staff_subject_ids(session, user_id)
        if ids:
            return ids
    return await views.relevant_subject_ids(session, user_id, user.year if user else None)


async def _view(session: AsyncSession, ctx: AppContext, user: User | None, user_id: int, tab: str):
    today = now_local(ctx).date()
    if tab == "cal":
        text = await academic.calendar_text(session, today, user.year if user else None)
    else:
        ids = await _subject_ids(session, user, user_id)
        if tab == "week":
            text = await timetable.week_text(session, ids, today)
        else:
            title = f"📅 <b>محاضرات اليوم</b> — {timetable.day_name(today.weekday())} {today:%d/%m}"
            text = await timetable.day_text(session, ids, today, title)
            if not await timetable.slots_for(session, ids):
                text = "📅 <b>محاضرات اليوم</b>\n\n📭 لم يُرفع برنامج لموادك بعد."
    subscribed = await session.get(TimetableOptIn, user_id) is not None
    tabs = [("today", "📅 اليوم"), ("week", "🗓 الأسبوع"), ("cal", "📆 التقويم")]
    rows = [
        [btn(("• " if key == tab else "") + label, TtCB(a=key)) for key, label in tabs],
        [btn(f"☀️ تذكير صباحي بمحاضرات اليوم: {'🟢' if subscribed else '🔴'}", TtCB(a="rem", v={"today": 0, "week": 1, "cal": 2}[tab]))],
    ]
    return text, markup(rows)


@student_router.message(F.text == texts.BTN_TIMETABLE)
async def my_timetable(message: Message, session: AsyncSession, db_user: User | None, ctx: AppContext) -> None:
    text, kb = await _view(session, ctx, db_user, message.from_user.id, "today")
    await message.answer(text, reply_markup=kb)


@student_router.callback_query(TtCB.filter(F.a.in_({"today", "week", "cal"})))
async def switch_tab(
    call: CallbackQuery, callback_data: TtCB, session: AsyncSession, db_user: User | None, ctx: AppContext
) -> None:
    await show(call, *await _view(session, ctx, db_user, call.from_user.id, callback_data.a))


@student_router.callback_query(TtCB.filter(F.a == "rem"))
async def toggle_reminder(
    call: CallbackQuery, callback_data: TtCB, session: AsyncSession, db_user: User | None, ctx: AppContext
) -> None:
    on = await timetable.toggle_optin(session, call.from_user.id)
    await call.answer(
        f"☀️ سيصلك كل صباح ({timetable.MORNING_HOUR}:{timetable.MORNING_MINUTE:02d}) برنامج اليوم."
        if on else "🔕 أُوقف التذكير الصباحي.",
        show_alert=True,
    )
    tab = ("today", "week", "cal")[callback_data.v] if 0 <= callback_data.v <= 2 else "today"
    await show(call, *await _view(session, ctx, db_user, call.from_user.id, tab))


# ======================== الدكتور: تغيير موعد محدد ========================


async def occurrence_picker(session: AsyncSession, ctx: AppContext, subject: Subject):
    """أقرب 6 مواعيد قادمة للمادة. None إن لم يكن للمادة برنامج."""
    slots = list((await session.scalars(select(LectureSlot).where(LectureSlot.subject_id == subject.id))).all())
    if not slots:
        return None
    rows = []
    for slot, day in timetable.next_occurrences(slots, now_local(ctx)):
        label = f"{timetable.day_name(day.weekday())} {day:%d/%m} • {slot.start}"
        if slot.kind or slot.section:
            label += f" • {' '.join(x for x in (slot.kind, slot.section) if x)}"
        rows.append([btn(label, TtCB(a="cxs", id=slot.id, v=day.toordinal(), sid=subject.id))])
    rows.append([btn("✍️ إعلان نصي بدلاً من ذلك", TchCB(a="cxt", sid=subject.id))])
    rows.append([btn(texts.BTN_BACK, TchCB(a="sj", sid=subject.id))])
    return f"⛔ <b>إلغاء أو نقل محاضرة</b>\n📚 {html.escape(subject.title)}\n\nاختر الموعد:", markup(rows)


async def _own_occurrence(
    session: AsyncSession, ctx: AppContext, staff: Staff, slot_id: int, ordinal: int
) -> tuple[LectureSlot, Subject, date] | None:
    """الموعد إن كان لمادة معيّنة لهذا الكادر، ويوم صحيح للمحاضرة، وليس في الماضي."""
    slot = await session.get(LectureSlot, slot_id)
    if slot is None or not await roles.is_subject_staff(session, staff.tg_id, slot.subject_id):
        return None
    try:
        day = date.fromordinal(ordinal)
    except ValueError:
        return None
    if day.weekday() != slot.weekday or day < now_local(ctx).date():
        return None
    subject = await session.get(Subject, slot.subject_id)
    if subject is None or subject.removed:
        return None
    return slot, subject, day


@teacher_router.callback_query(TtCB.filter(F.a == "cxs"))
async def occurrence_actions(
    call: CallbackQuery, callback_data: TtCB, session: AsyncSession, staff: Staff, ctx: AppContext
) -> None:
    found = await _own_occurrence(session, ctx, staff, callback_data.id, callback_data.v)
    if found is None:
        await call.answer("⚠️ هذا الموعد غير متاح.", show_alert=True)
        return
    slot, subject, day = found
    cb = {"id": slot.id, "v": callback_data.v, "sid": subject.id}
    await show(
        call,
        f"📚 <b>{html.escape(subject.title)}</b>\n🗓 {timetable.day_name(day.weekday())} {day:%d/%m} • {slot.start}"
        + (f" • 📍 {html.escape(slot.room)}" if slot.room else ""),
        markup([
            [btn("⛔ إلغاء هذه المحاضرة", TtCB(a="cxc", **cb))],
            [btn("🔁 نقلها (وقت أو قاعة)", TtCB(a="cxm", **cb))],
            [btn(texts.BTN_BACK, TchCB(a="cx", sid=subject.id))],
        ]),
    )


@teacher_router.callback_query(TtCB.filter(F.a.in_({"cxc", "cxm"})))
async def occurrence_prompt(
    call: CallbackQuery, callback_data: TtCB, session: AsyncSession, staff: Staff, ctx: AppContext, state: FSMContext
) -> None:
    if await _own_occurrence(session, ctx, staff, callback_data.id, callback_data.v) is None:
        await call.answer("⚠️ هذا الموعد غير متاح.", show_alert=True)
        return
    await state.update_data(slot_id=callback_data.id, ordinal=callback_data.v)
    if callback_data.a == "cxc":
        await state.set_state(SlotEdit.cancel_note)
        prompt = "📝 اكتب ملاحظة للطلاب (مثلاً موعد التعويض)، أو أرسل <b>-</b> بلا ملاحظة."
    else:
        await state.set_state(SlotEdit.move)
        prompt = (
            "🔁 اكتب الموعد الجديد بأحد الأشكال:\n<code>12:00 قاعة 4</code>\n<code>قاعة 4</code>\n<code>12:00</code>"
        )
    await call.message.answer(f"{prompt}\n\n/cancel للإلغاء")
    await call.answer()


async def _apply(
    message: Message, state: FSMContext, session: AsyncSession, staff: Staff, ctx: AppContext, bot: Bot,
    status: str, **change,
) -> None:
    data = await state.get_data()
    await state.clear()
    found = await _own_occurrence(session, ctx, staff, data.get("slot_id", 0), data.get("ordinal", 0))
    if found is None:
        await message.answer("⚠️ انتهت صلاحية هذه الخطوة، ابدأ من جديد.")
        return
    slot, subject, day = found
    ch = await timetable.set_change(session, slot.id, day, status, staff.tg_id, **change)
    body = timetable.change_announcement(slot, subject, day, ch)
    log.info("staff %s %s slot %s on %s", staff.tg_id, status, slot.id, day)
    await message.answer(f"✅ سُجّل التغيير ويظهر في برنامج الطلاب، وجارٍ إبلاغ المشتركين:\n\n{html.escape(body)}")
    ctx.spawn(teaching.announce(bot, ctx, subject, staff, "cancel", body))


@teacher_router.message(SlotEdit.cancel_note, F.text)
async def cancel_with_note(
    message: Message, state: FSMContext, session: AsyncSession, staff: Staff, ctx: AppContext, bot: Bot
) -> None:
    note = message.text.strip()
    if note.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await _apply(message, state, session, staff, ctx, bot, SLOT_CANCELLED, note="" if note == "-" else note[:300])


@teacher_router.message(SlotEdit.move, F.text)
async def move_slot(
    message: Message, state: FSMContext, session: AsyncSession, staff: Staff, ctx: AppContext, bot: Bot
) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    parsed = timetable.parse_move(message.text)
    if parsed is None:
        await message.answer("⚠️ اكتب الوقت أو القاعة، مثال: <code>12:00 قاعة 4</code>")
        return
    new_start, new_room = parsed
    await _apply(message, state, session, staff, ctx, bot, SLOT_MOVED, new_start=new_start, new_room=new_room)


@teacher_router.message(StateFilter(SlotEdit.cancel_note, SlotEdit.move))
async def slot_text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب نصاً، أو /cancel للإلغاء.")
