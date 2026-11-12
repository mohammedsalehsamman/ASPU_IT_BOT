"""الإذاعة: إرسال رسالة لكل الطلاب أو لسنة معينة مع معاينة قبل الإرسال."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, BcCB
from bot.context import AppContext
from bot.db.models import APPROVED, User
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup
from bot.services.notify import broadcast

router = Router(name="admin_broadcast")


def _target_label(v: int) -> str:
    return "كل الطلاب" if v == 0 else f"طلاب {texts.year_label(v)}"


async def _recipients(session: AsyncSession, target: int) -> list[int]:
    q = select(User.tg_id).where(User.status == APPROVED)
    if target:
        q = q.where(User.year == target)
    return list((await session.scalars(q)).all())


@router.callback_query(AdmCB.filter(F.a == "broadcast"))
async def bc_menu(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    buttons = [btn(name, BcCB(a="t", v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = [[btn("👥 كل الطلاب", BcCB(a="t", v=0))], *chunk(buttons, 2), [btn("🔙 لوحة الإدارة", AdmCB(a="home"))]]
    await show(call, "📢 <b>إذاعة</b>\nلمن تريد الإرسال؟", markup(rows))


@router.callback_query(BcCB.filter(F.a == "t"))
async def bc_target(call: CallbackQuery, callback_data: BcCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.broadcast_message)
    await state.update_data(target=callback_data.v)
    await call.message.answer(
        f"📢 الإرسال إلى: <b>{_target_label(callback_data.v)}</b>\n"
        "أرسل الآن الرسالة (نص، صورة، ملف، فيديو…) كما تريدها أن تصل.\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.broadcast_message)
async def bc_preview(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if message.text and message.text.startswith("/cancel"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    count = len(await _recipients(session, data["target"]))
    await state.update_data(chat_id=message.chat.id, message_id=message.message_id)
    await message.answer("👀 <b>معاينة:</b>")
    await message.copy_to(message.chat.id)
    await message.answer(
        f"سيتم الإرسال إلى <b>{count}</b> طالب ({_target_label(data['target'])}). تأكيد؟",
        reply_markup=markup([[btn("✅ إرسال", BcCB(a="go")), btn("❌ إلغاء", BcCB(a="cancel"))]]),
    )


@router.callback_query(BcCB.filter(F.a == "cancel"))
async def bc_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await show(call, texts.CANCELLED, markup([[btn("🔙 لوحة الإدارة", AdmCB(a="home"))]]))


@router.callback_query(BcCB.filter(F.a == "go"))
async def bc_go(call: CallbackQuery, state: FSMContext, session: AsyncSession, bot: Bot, ctx: AppContext) -> None:
    data = await state.get_data()
    await state.clear()
    if "message_id" not in data:
        await call.answer("انتهت الجلسة، ابدأ من جديد.", show_alert=True)
        return
    users = await _recipients(session, data["target"])
    await show(call, f"📤 جارٍ الإرسال إلى {len(users)} طالب… سيصلك تقرير عند الانتهاء.")
    report_chat = call.message.chat.id

    async def job() -> None:
        ok, failed = await broadcast(bot, users, data["chat_id"], data["message_id"])
        await bot.send_message(report_chat, f"📢 <b>انتهت الإذاعة</b>\n✅ وصلت: {ok}\n❌ فشلت: {failed}")

    ctx.spawn(job())
