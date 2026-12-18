"""أزرار الدكتور والمعيد الثابتة: كل زر يفتح الإجراء مباشرة، أو يسأل عن المادة إن كان له أكثر من مادة.

الراوتر يأتي قبل البحث النصي (user_extra) لأن الأزرار نصوص. يطابق نص الزر أولاً بلا قاعدة بيانات،
ثم يتحقق أن المرسل دكتور أو معيد، فلا تكلّف رسائل الطلاب أي استعلام. الإجراءات نفسها تمر بنفس
handlers الأزرار في staff.py وcoursework.py، فتبقى فحوص ملكية المادة في مكان واحد.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AsgCB, TchCB
from bot.context import AppContext
from bot.db.models import Staff, Subject
from bot.filters import IsTeacher
from bot.handlers import coursework
from bot.handlers import staff as staff_handlers
from bot.keyboards import btn, markup, short

router = Router(name="staff_menu")
router.message.filter(F.chat.type == ChatType.PRIVATE, F.text.in_(texts.TEACHER_BUTTONS), IsTeacher())

# الزر ← (الإجراء، سؤال اختيار المادة)
ACTIONS = {
    texts.BTN_T_UPLOAD: ("up", "📤 لأي مادة تريد رفع المحتوى؟"),
    texts.BTN_T_ANNOUNCE: ("ann", "📢 لأي مادة الإعلان؟"),
    texts.BTN_T_CANCEL: ("cx", "⛔ أي مادة تريد إلغاء أو نقل محاضرتها؟"),
    texts.BTN_T_HW: ("hw", "📝 لأي مادة الوظيفة الجديدة؟"),
    texts.BTN_T_SUBMISSIONS: ("tl", "📥 تسليمات أي مادة؟"),
}


def _callback(action: str, subject_id: int) -> CallbackData:
    if action in ("hw", "tl"):
        return AsgCB(a=action, sid=subject_id)
    return TchCB(a=action, sid=subject_id)


async def _run(
    action: str, subject: Subject, session: AsyncSession, state: FSMContext, ctx: AppContext
) -> tuple[str, InlineKeyboardMarkup | None]:
    if action == "up":
        return await staff_handlers.begin_upload(state, subject), None
    if action in ("ann", "cx"):
        return await staff_handlers.begin_announce(state, session, ctx, subject, action)
    if action == "hw":
        return await coursework.begin_hw(state, subject), None
    return await coursework.submissions_list_view(session, subject)


@router.message(F.text == texts.BTN_T_SUBJECTS)
async def my_teaching(message: Message, session: AsyncSession, staff: Staff, state: FSMContext) -> None:
    await state.clear()
    text, kb = await staff_handlers._panel_view(session, staff)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_T_CONTACT)
async def contact_settings(message: Message, session: AsyncSession, staff: Staff, state: FSMContext) -> None:
    await state.clear()
    text, kb = await staff_handlers.contact_view(session, staff)
    await message.answer(text, reply_markup=kb)


@router.message(F.text.in_(ACTIONS))
async def action(message: Message, session: AsyncSession, staff: Staff, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    subjects = await staff_handlers.own_subjects(session, staff)
    if not subjects:
        await message.answer(staff_handlers.NO_SUBJECTS)
        return
    action_key, question = ACTIONS[message.text]
    if len(subjects) == 1:
        text, kb = await _run(action_key, subjects[0], session, state, ctx)
        await message.answer(text, reply_markup=kb)
        return
    rows = [[btn(short(s.title), _callback(action_key, s.id))] for s in subjects]
    await message.answer(question, reply_markup=markup(rows))
