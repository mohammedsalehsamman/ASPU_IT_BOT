"""📅 امتحاناتي: مواعيد امتحانات مواد الطالب."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import ExamCB
from bot.context import AppContext
from bot.db.models import User
from bot.filters import IsApproved
from bot.handlers.common import show
from bot.keyboards import btn, markup
from bot.services import exams

router = Router(name="exams")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
router.callback_query.filter(IsApproved())

MAX_SHOWN = 25


async def _exams_view(session: AsyncSession, ctx: AppContext, user: User | None, user_id: int, whole_year: bool):
    now = exams.now_local(ctx)
    year = user.year if user else None
    if whole_year and year:
        subject_ids = await views.year_subject_ids(session, year)
        title = f"📅 <b>امتحانات {texts.year_label(year)}</b>"
    else:
        subject_ids = await views.relevant_subject_ids(session, user_id, year)
        title = "📅 <b>امتحاناتي</b>"
    items = await exams.upcoming_exams(session, now, subject_ids)
    rows = []
    if year:
        rows.append(
            [btn("📌 امتحانات موادي فقط", ExamCB(a="mine"))]
            if whole_year
            else [btn("🗂 كل امتحانات سنتي", ExamCB(a="year"))]
        )
    if not items:
        return f"{title}\n\n📭 لا توجد امتحانات قادمة مسجّلة.", markup(rows)
    body = "\n\n".join(exams.exam_line(e, subj, now) for e, subj in items[:MAX_SHOWN])
    more = f"\n\n… و{len(items) - MAX_SHOWN} امتحان آخر" if len(items) > MAX_SHOWN else ""
    footer = f"\n\n⏰ يصلك تذكير مساء اليوم السابق لكل امتحان ({ctx.exam_reminder_hour:02d}:00)."
    return f"{title}\n\n{body}{more}{footer}", markup(rows)


@router.message(F.text == texts.BTN_EXAMS)
async def my_exams(message: Message, session: AsyncSession, db_user: User | None, ctx: AppContext) -> None:
    text, kb = await _exams_view(session, ctx, db_user, message.from_user.id, whole_year=False)
    await message.answer(text, reply_markup=kb)


@router.callback_query(ExamCB.filter())
async def exams_switch(
    call: CallbackQuery, callback_data: ExamCB, session: AsyncSession, db_user: User | None, ctx: AppContext
) -> None:
    await show(
        call, *await _exams_view(session, ctx, db_user, call.from_user.id, whole_year=callback_data.a == "year")
    )
