"""الإعلانات الرسمية (كتابة، اعتماد العمادة) وصندوق الشكاوى والمقترحات."""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import OffCB
from bot.context import AppContext
from bot.db.models import (
    ANN_PENDING,
    SCOPE_FACULTY,
    SCOPE_SUBJECT,
    SCOPE_YEAR,
    VISIBLE_SUBJECT,
    Announcement,
    Subject,
    User,
)
from bot.filters import IsApproved
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, short
from bot.services import official, roles

log = logging.getLogger("audit")

router = Router(name="official")
student_router = Router(name="official_student")
student_router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
student_router.callback_query.filter(IsApproved())


class Ann(StatesGroup):
    text = State()


class Complain(StatesGroup):
    text = State()


# ---------- كتابة إعلان ----------


def announce_start_view():
    """أول شاشة في كتابة إعلان رسمي (من /announce أو من لوحة العمادة)."""
    return "📌 <b>إعلان رسمي</b>\nلمن يُوجَّه؟", markup([
        [btn("🏛 كل طلاب الكلية", OffCB(a="sc", v=0))],
        [btn("🎓 سنة دراسية", OffCB(a="sc", v=1)), btn("📚 مادة", OffCB(a="sc", v=2))],
    ])


@router.message(Command("announce"), F.chat.type == ChatType.PRIVATE)
async def cmd_announce(message: Message, session: AsyncSession, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    if not await official.can_write(ctx, session, message.from_user.id):
        await message.answer("⛔ هذا الأمر للعمادة ورؤساء الأقسام والإدارة فقط.")
        return
    text, kb = announce_start_view()
    await message.answer(text, reply_markup=kb)


@router.callback_query(OffCB.filter(F.a == "sc"))
async def pick_scope(
    call: CallbackQuery, callback_data: OffCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    if not await official.can_write(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    if callback_data.v == 0:
        await _ask_text(call, state, SCOPE_FACULTY, 0, "كل طلاب الكلية")
        return
    buttons = [btn(name, OffCB(a="yr", id=callback_data.v, v=y)) for y, name in texts.YEAR_NAMES.items()]
    await show(call, "🎓 اختر السنة:", markup(chunk(buttons, 2)))


@router.callback_query(OffCB.filter(F.a == "yr"))
async def pick_year(
    call: CallbackQuery, callback_data: OffCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    if not await official.can_write(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    if callback_data.id == 1:  # نطاق سنة
        await _ask_text(call, state, SCOPE_YEAR, callback_data.v, texts.year_label(callback_data.v))
        return
    subjects = (await session.scalars(
        select(Subject).where(VISIBLE_SUBJECT, Subject.year == callback_data.v).order_by(Subject.semester, Subject.code)
    )).all()
    rows = [[btn(short(s.title), OffCB(a="sj", id=s.id))] for s in subjects]
    await show(call, "📚 اختر المادة:", markup(rows))


@router.callback_query(OffCB.filter(F.a == "sj"))
async def pick_subject(
    call: CallbackQuery, callback_data: OffCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    if not await official.can_write(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    subject = await session.get(Subject, callback_data.id)
    if subject is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    await _ask_text(call, state, SCOPE_SUBJECT, subject.id, f"مادة {subject.title}")


async def _ask_text(call: CallbackQuery, state: FSMContext, scope: str, target: int, label: str) -> None:
    await state.set_state(Ann.text)
    await state.update_data(scope=scope, target=target)
    await call.message.answer(f"✍️ اكتب نص الإعلان (الموجَّه إلى: {html.escape(label)}).\n/cancel للإلغاء")
    await call.answer()


@router.message(Ann.text, F.text)
async def ann_text(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    body = message.text.strip()
    if body.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(body) > official.MAX_ANNOUNCEMENT:
        await message.answer(f"⚠️ النص طويل جداً (الحد {official.MAX_ANNOUNCEMENT} حرفاً).")
        return
    data = await state.get_data()
    await state.clear()
    if not await official.can_write(ctx, session, message.from_user.id):
        await message.answer("⛔ غير مصرح.")
        return
    ann = Announcement(scope=data["scope"], target=data["target"], author_id=message.from_user.id, text=body)
    session.add(ann)
    await session.commit()
    # العمادة (عميد، نائب، رئيس دائرة) يعتمد بنفسه، وغيره يحتاج اعتماداً
    if roles.has_perm(await official.role_of(session, message.from_user.id), "announce.approve"):
        await official.publish(bot, ctx, session, ann, approver=message.from_user.id)
        await message.answer("✅ اعتُمد إعلانك وبدأ إرساله للطلاب.")
        return
    await official.submit(bot, ctx, session, ann)
    await message.answer(f"📨 أُرسل إعلانك #{ann.id} للعمادة للاعتماد، وسيصلك إشعار بالنتيجة.")


@router.message(Ann.text)
async def ann_text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب الإعلان نصاً، أو /cancel للإلغاء.")


# ---------- اعتماد العمادة ----------


@router.callback_query(OffCB.filter(F.a.in_({"ok", "no"})))
async def review(
    call: CallbackQuery, callback_data: OffCB, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    if not await official.can_review(ctx, session, call.from_user.id, call.message.chat.id):
        await call.answer("⛔ الاعتماد للعميد ورؤساء الأقسام فقط.", show_alert=True)
        return
    ann = await session.get(Announcement, callback_data.id)
    if ann is None or ann.status != ANN_PENDING:
        await call.answer("تمت معالجة هذا الإعلان مسبقاً.", show_alert=True)
        return
    if callback_data.a == "ok":
        await official.publish(bot, ctx, session, ann, approver=call.from_user.id)
        note = f"✅ اعتُمد بواسطة {html.escape(call.from_user.full_name)}"
    else:
        await official.reject(bot, session, ann, call.from_user.id)
        note = f"❌ رُفض بواسطة {html.escape(call.from_user.full_name)}"
    await call.message.edit_text(f"{call.message.html_text}\n\n{note}", reply_markup=None)
    await call.answer()


# ---------- الرد على الشكاوى من مجموعة العمادة ----------


class ComplaintReply(Filter):
    async def __call__(self, message: Message, session: AsyncSession) -> bool | dict[str, Any]:
        reply = message.reply_to_message
        if reply is None:
            return False
        c = await official.find_complaint(session, message.chat.id, reply.message_id)
        return {"complaint": c} if c else False


@router.message(ComplaintReply())
async def complaint_reply(
    message: Message, complaint, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    if not await official.can_review(ctx, session, message.from_user.id, message.chat.id):
        return
    if not message.text:
        await message.reply("✏️ اكتب الرد نصاً.")
        return
    ok = await official.answer_complaint(bot, session, complaint, message.text)
    await message.reply("✅ وصل الرد للطالب." if ok else "⚠️ تعذر إيصال الرد (ربما أوقف البوت).")
    log.info("complaint %s answered by %s", complaint.id, message.from_user.id)


# ---------- جهة الطالب: صندوق الشكاوى ----------


COMPLAINT_LIMIT = "⏳ وصلت الحد اليومي للشكاوى، حاول غداً."
COMPLAINT_PROMPT = (
    "📮 <b>شكوى أو مقترح لعمادة الكلية</b>\n\n"
    "✍️ اكتب شكواك أو مقترحك الآن.\n"
    "👤 تصل للعمادة <b>باسمك ورقمك الجامعي وسنتك</b>، وسيصلك الرد هنا.\n/cancel للإلغاء"
)


@student_router.message(F.text == texts.BTN_COMPLAINT)
async def complaint_start(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    if await official.complaints_today(session, message.from_user.id) >= official.COMPLAINTS_PER_DAY:
        await message.answer(COMPLAINT_LIMIT)
        return
    await state.set_state(Complain.text)
    await message.answer(COMPLAINT_PROMPT)


@student_router.callback_query(OffCB.filter(F.a == "cp"))
async def complaint_old_button(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    """أزرار «باسمي / مجهولة» في رسائل قديمة: الشكوى الآن باسم الطالب دائماً."""
    if await official.complaints_today(session, call.from_user.id) >= official.COMPLAINTS_PER_DAY:
        await call.answer(COMPLAINT_LIMIT, show_alert=True)
        return
    await state.set_state(Complain.text)
    await call.message.answer(COMPLAINT_PROMPT)
    await call.answer()


@student_router.message(Complain.text, F.text)
async def complaint_send(
    message: Message, state: FSMContext, session: AsyncSession, db_user: User | None, ctx: AppContext, bot: Bot
) -> None:
    text = message.text.strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(text) < 5:
        await message.answer("✏️ اكتب تفاصيل أكثر من ذلك.")
        return
    if len(text) > official.MAX_COMPLAINT:
        await message.answer(texts.TOO_LONG)
        return
    await state.clear()
    if db_user is None or await official.complaints_today(session, db_user.tg_id) >= official.COMPLAINTS_PER_DAY:
        await message.answer(COMPLAINT_LIMIT)
        return
    c = await official.file_complaint(bot, ctx, session, db_user, text)
    if c is None:
        await message.answer("⚠️ تعذر إيصال الشكوى حالياً، حاول لاحقاً.")
        return
    await message.answer(f"✅ وصلت شكواك (رقم #{c.id}) للعمادة، وسيصلك الرد هنا.")


@student_router.message(Complain.text)
async def complaint_text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب نصاً، أو /cancel للإلغاء.")
