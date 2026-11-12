"""قبول ورفض طلبات الانتساب."""

from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ForceReply, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, MyCB, ReqCB
from bot.context import AppContext
from bot.db.models import APPROVED, PENDING, REJECTED, User
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, main_menu, markup
from bot.services.notify import request_keyboard, safe_send, send_request

log = logging.getLogger("audit")

router = Router(name="admin_requests")


async def _edit_caption(bot: Bot, chat_id: int, message_id: int, base_html: str, note: str, is_photo: bool) -> None:
    text = f"{base_html}\n\n{note}"
    try:
        if is_photo:
            await bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=text, reply_markup=None)
        else:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=None)
    except TelegramBadRequest:
        pass


async def approve_user(bot: Bot, user: User, admin_id: int, ctx: AppContext) -> None:
    user.status = APPROVED
    user.approved_by = admin_id
    user.reject_reason = None
    log.info("admin %s approved %s (%s)", admin_id, user.tg_id, user.university_id)
    if await safe_send(
        bot,
        user.tg_id,
        texts.approved_message(html.escape(user.full_name.split()[0] if user.full_name else "")),
        reply_markup=main_menu(ctx.is_admin(user.tg_id, user)),
    ):
        await safe_send(
            bot,
            user.tg_id,
            "📌 <b>خطوة أخيرة (اختيارية):</b> اختر المواد المسجل بها هذا الفصل، "
            "لتظهر لك مباشرة وتصلك إشعاراتها فقط.",
            reply_markup=markup([[btn("📌 اختر موادك", MyCB(a="edit"))]]),
        )


async def reject_user(bot: Bot, user: User, reason: str | None, admin_id: int = 0) -> None:
    log.info("admin %s rejected %s (%s): %s", admin_id, user.tg_id, user.university_id, reason)
    user.status = REJECTED
    user.reject_reason = reason
    await safe_send(bot, user.tg_id, texts.rejected_message(html.escape(reason) if reason else None))


def _already_done(user: User | None) -> str:
    if user is None:
        return "⚠️ الطالب غير موجود (ربما حُذف)."
    return f"تمت معالجة هذا الطلب مسبقاً: {texts.STATUS_LABELS.get(user.status, user.status)}"


@router.callback_query(ReqCB.filter(F.a == "ok"))
async def req_approve(
    call: CallbackQuery, callback_data: ReqCB, session: AsyncSession, bot: Bot, ctx: AppContext
) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None or user.status != PENDING:
        await call.answer(_already_done(user), show_alert=True)
        return
    await approve_user(bot, user, call.from_user.id, ctx)
    await session.commit()
    await call.answer("✅ تم القبول")
    await _edit_caption(
        bot,
        call.message.chat.id,
        call.message.message_id,
        call.message.html_text,
        f"✅ <b>تم القبول</b> بواسطة {html.escape(call.from_user.full_name)}",
        bool(call.message.photo),
    )


@router.callback_query(ReqCB.filter(F.a == "no"))
async def req_reject_menu(call: CallbackQuery, callback_data: ReqCB, session: AsyncSession) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None or user.status != PENDING:
        await call.answer(_already_done(user), show_alert=True)
        return
    uid = callback_data.uid
    rows = [[btn(f"❌ {r}", ReqCB(a="rs", uid=uid, r=i))] for i, r in enumerate(texts.REJECT_REASONS)]
    rows.append([btn("✍️ سبب آخر (اكتبه)", ReqCB(a="rc", uid=uid))])
    rows.append([btn("❌ رفض بدون سبب", ReqCB(a="rs", uid=uid, r=-1))])
    rows.append([btn("🔙 تراجع", ReqCB(a="back", uid=uid))])
    await call.message.edit_reply_markup(reply_markup=markup(rows))
    await call.answer()


@router.callback_query(ReqCB.filter(F.a == "back"))
async def req_back(call: CallbackQuery, callback_data: ReqCB) -> None:
    await call.message.edit_reply_markup(reply_markup=request_keyboard(callback_data.uid))
    await call.answer()


@router.callback_query(ReqCB.filter(F.a == "rs"))
async def req_reject(call: CallbackQuery, callback_data: ReqCB, session: AsyncSession, bot: Bot) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None or user.status != PENDING:
        await call.answer(_already_done(user), show_alert=True)
        return
    r = callback_data.r
    reason = texts.REJECT_REASONS[r] if 0 <= r < len(texts.REJECT_REASONS) else None
    await reject_user(bot, user, reason, call.from_user.id)
    await session.commit()
    await call.answer("❌ تم الرفض")
    await _edit_caption(
        bot,
        call.message.chat.id,
        call.message.message_id,
        call.message.html_text,
        f"❌ <b>تم الرفض</b> بواسطة {html.escape(call.from_user.full_name)}"
        + (f"\nالسبب: {html.escape(reason)}" if reason else ""),
        bool(call.message.photo),
    )


@router.callback_query(ReqCB.filter(F.a == "rc"))
async def req_reject_custom(call: CallbackQuery, callback_data: ReqCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.reject_reason)
    await state.update_data(
        uid=callback_data.uid,
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        base=call.message.html_text,
        is_photo=bool(call.message.photo),
    )
    await call.message.answer(
        "✍️ اكتب سبب الرفض (أو /cancel):", reply_markup=ForceReply(selective=True)
    )
    await call.answer()


@router.message(AdminStates.reject_reason, F.text)
async def req_reject_custom_text(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    if message.text.startswith("/cancel"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    await state.clear()
    user = await session.get(User, data["uid"])
    if user is None or user.status != PENDING:
        await message.answer(_already_done(user))
        return
    reason = message.text.strip()[:250]
    await reject_user(bot, user, reason, message.from_user.id)
    await session.commit()
    await _edit_caption(
        bot,
        data["chat_id"],
        data["message_id"],
        data["base"],
        f"❌ <b>تم الرفض</b> بواسطة {html.escape(message.from_user.full_name)}\nالسبب: {html.escape(reason)}",
        data["is_photo"],
    )
    await message.answer("✅ تم الرفض وإبلاغ الطالب.")


# ---------- قائمة الطلبات من اللوحة ----------


@router.callback_query(AdmCB.filter(F.a == "requests"))
async def list_requests(call: CallbackQuery, session: AsyncSession, bot: Bot, ctx: AppContext) -> None:
    pending = list(
        (
            await session.scalars(select(User).where(User.status == PENDING).order_by(User.requested_at).limit(10))
        ).all()
    )
    total = len((await session.scalars(select(User.tg_id).where(User.status == PENDING))).all())
    if not pending:
        await call.answer("🎉 لا توجد طلبات معلقة.", show_alert=True)
        return
    await call.answer()
    for user in pending:
        await send_request(bot, ctx, user, [call.message.chat.id])
        await asyncio.sleep(0.1)
    rows = [[btn(f"✅ قبول كل المعلقين ({total})", AdmCB(a="approve_all"))]]
    if total > len(pending):
        rows.append([btn("⬇️ عرض المزيد", AdmCB(a="requests"))])
    await call.message.answer(
        f"📝 عُرض {len(pending)} من {total} طلب معلق.\n"
        "ملاحظة: الطلبات المعروضة تختفي من هذه القائمة بعد معالجتها.",
        reply_markup=markup(rows),
    )


@router.callback_query(AdmCB.filter(F.a == "approve_all"))
async def approve_all_confirm(call: CallbackQuery, session: AsyncSession) -> None:
    total = len((await session.scalars(select(User.tg_id).where(User.status == PENDING))).all())
    await show(
        call,
        f"⚠️ هل أنت متأكد من قبول <b>{total}</b> طلب دون مراجعتها واحداً واحداً؟",
        markup([[btn("✅ نعم، اقبل الكل", AdmCB(a="approve_all_yes")), btn("❌ لا", AdmCB(a="home"))]]),
    )


@router.callback_query(AdmCB.filter(F.a == "approve_all_yes"))
async def approve_all(call: CallbackQuery, session: AsyncSession, bot: Bot, ctx: AppContext) -> None:
    users = list((await session.scalars(select(User).where(User.status == PENDING))).all())
    await call.answer(f"⏳ جارٍ قبول {len(users)} طالب…")
    for user in users:
        await approve_user(bot, user, call.from_user.id, ctx)
        await asyncio.sleep(0.05)
    await session.commit()
    await show(call, f"✅ تم قبول {len(users)} طالب.", markup([[btn("🔙 لوحة الإدارة", AdmCB(a="home"))]]))
