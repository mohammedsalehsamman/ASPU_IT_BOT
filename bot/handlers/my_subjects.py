"""📌 موادي: الطالب يختار المواد المسجل بها (من أي سنة) فتظهر أولاً وتصله إشعاراتها فقط."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import MyCB
from bot.context import AppContext
from bot.db.models import UserSubject
from bot.filters import IsApproved
from bot.handlers.common import show

router = Router(name="my_subjects")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
router.callback_query.filter(IsApproved())

MAX_MY_SUBJECTS = 40


async def _toggle(session: AsyncSession, user_id: int, subject_id: int, is_admin: bool) -> str | None:
    """يضيف المادة أو يزيلها. يعيد نص التنبيه، أو None إذا المادة غير متاحة."""
    if await views.subject_accessible(session, subject_id, is_admin) is None:
        return None
    row = await session.get(UserSubject, (user_id, subject_id))
    if row:
        await session.delete(row)
        note = "🗑 أُزيلت من موادي"
    else:
        count = await session.scalar(
            select(func.count()).select_from(UserSubject).where(UserSubject.user_id == user_id)
        )
        if (count or 0) >= MAX_MY_SUBJECTS:
            return f"⚠️ الحد الأقصى {MAX_MY_SUBJECTS} مادة."
        session.add(UserSubject(user_id=user_id, subject_id=subject_id))
        note = "📌 أُضيفت لموادي"
    await session.commit()
    return note


@router.message(F.text == texts.BTN_MY)
async def my_subjects(message: Message, session: AsyncSession) -> None:
    text, kb = await views.my_subjects_view(session, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(MyCB.filter(F.a == "list"))
async def my_list(call: CallbackQuery, session: AsyncSession) -> None:
    await show(call, *await views.my_subjects_view(session, call.from_user.id))


@router.callback_query(MyCB.filter(F.a == "edit"))
async def my_edit(call: CallbackQuery, session: AsyncSession) -> None:
    await show(call, *await views.my_edit_years_view(session))


@router.callback_query(MyCB.filter(F.a == "year"))
async def my_edit_year(call: CallbackQuery, callback_data: MyCB, session: AsyncSession) -> None:
    await show(call, *await views.my_edit_year_view(session, call.from_user.id, callback_data.v))


@router.callback_query(MyCB.filter(F.a == "t"))
async def my_toggle_in_list(call: CallbackQuery, callback_data: MyCB, session: AsyncSession, is_admin: bool) -> None:
    note = await _toggle(session, call.from_user.id, callback_data.id, is_admin)
    if note is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    text, kb = await views.my_edit_year_view(session, call.from_user.id, callback_data.v)
    await call.answer(note)
    await show(call, text, kb)


@router.callback_query(MyCB.filter(F.a == "ts"))
async def my_toggle_from_subject(
    call: CallbackQuery, callback_data: MyCB, session: AsyncSession, is_admin: bool, ctx: AppContext
) -> None:
    note = await _toggle(session, call.from_user.id, callback_data.id, is_admin)
    if note is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    text, kb = await views.subject_view(
        session, callback_data.id, user_id=call.from_user.id, is_admin=is_admin,
        can_contribute=ctx.settings.get_bool("contributions_open"),
    )
    await call.answer(note)
    await show(call, text, kb)
