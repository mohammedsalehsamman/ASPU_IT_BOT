"""آخر الإضافات، المفضلة، حسابي، التواصل مع الإدارة."""

from __future__ import annotations

import html
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import AccCB
from bot.context import AppContext
from bot.db.models import DownloadLog, Favorite, SupportLink, User
from bot.filters import IsApproved
from bot.handlers.common import menu_for, show
from bot.keyboards import btn, markup
from bot.services import feed
from bot.services.notify import admin_targets
from bot.utils.tg import user_link

router = Router(name="user_extra")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
router.callback_query.filter(IsApproved())


class Support(StatesGroup):
    waiting = State()


@router.message(F.text == texts.BTN_LATEST)
async def latest(message: Message, session: AsyncSession) -> None:
    text, kb = await views.latest_view(session)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_FAVS)
async def favorites(message: Message, session: AsyncSession) -> None:
    text, kb = await views.favorites_view(session, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(F.text == texts.BTN_SEARCH)
async def search_prompt(message: Message) -> None:
    await message.answer(texts.SEARCH_PROMPT)


# ---------- حسابي ----------


async def _account_view(session: AsyncSession, user: User, ctx: AppContext):
    downloads = await session.scalar(
        select(func.count()).select_from(DownloadLog).where(DownloadLog.user_id == user.tg_id)
    )
    favs = await session.scalar(
        select(func.count()).select_from(Favorite).where(Favorite.user_id == user.tg_id)
    )
    text = (
        "👤 <b>حسابي</b>\n\n"
        f"الاسم: {html.escape(user.full_name)}\n"
        f"الرقم الجامعي: <code>{html.escape(user.university_id or '-')}</code>\n"
        f"السنة: {texts.year_label(user.year)}\n"
        f"الحالة: {texts.STATUS_LABELS.get(user.status, user.status)}\n"
        f"📥 التحميلات: {downloads or 0} • ⭐ المفضلة: {favs or 0}\n\n"
        "لتغيير السنة تواصل مع الإدارة."
    )
    rows = [[btn(("🔔 الإشعارات: مفعّلة" if user.notify_new_files else "🔕 الإشعارات: متوقفة"), AccCB(a="notify"))]]
    if (join := feed.join_markup(ctx)) is not None:
        rows += join.inline_keyboard
    return text, markup(rows)


@router.message(F.text == texts.BTN_ACCOUNT)
async def account(message: Message, session: AsyncSession, db_user: User | None, ctx: AppContext) -> None:
    if db_user is None:
        return
    text, kb = await _account_view(session, db_user, ctx)
    await message.answer(text, reply_markup=kb)


@router.callback_query(AccCB.filter(F.a == "notify"))
async def toggle_notify(call: CallbackQuery, session: AsyncSession, db_user: User | None, ctx: AppContext) -> None:
    if db_user is None:
        await call.answer()
        return
    db_user.notify_new_files = not db_user.notify_new_files
    await session.commit()
    await show(call, *await _account_view(session, db_user, ctx))


# ---------- التواصل مع الإدارة ----------


SUPPORT_COOLDOWN_SECONDS = 60
_last_support: dict[int, float] = {}


def _support_wait(user_id: int, is_admin: bool) -> bool:
    return not is_admin and time.monotonic() - _last_support.get(user_id, -1e9) < SUPPORT_COOLDOWN_SECONDS


@router.message(F.text == texts.BTN_SUPPORT)
async def support_start(message: Message, state: FSMContext, is_admin: bool) -> None:
    if _support_wait(message.from_user.id, is_admin):
        await message.answer(texts.SUPPORT_COOLDOWN)
        return
    await state.set_state(Support.waiting)
    await message.answer(
        "📞 اكتب رسالتك للإدارة (نص، صورة أو ملف) وسنرد عليك هنا.\n/cancel للإلغاء"
    )


@router.message(Support.waiting)
async def support_send(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: User | None,
    ctx: AppContext,
    bot: Bot,
    is_admin: bool,
) -> None:
    await state.clear()
    menu = await menu_for(session, message.from_user.id, is_admin)
    if _support_wait(message.from_user.id, is_admin):
        await message.answer(texts.SUPPORT_COOLDOWN, reply_markup=menu)
        return
    _last_support[message.from_user.id] = time.monotonic()
    full_name = db_user.full_name if db_user else message.from_user.full_name
    header = (
        f"📩 <b>رسالة من طالب</b>\n👤 {html.escape(full_name)} • "
        f"{texts.year_label(db_user.year if db_user else None)}\n"
        f"💬 {user_link(message.from_user.id, full_name, message.from_user.username)}\n\n"
        "↩️ رد على هذه الرسالة أو على الرسالة التالية للإجابة."
    )
    delivered = False
    for chat_id in admin_targets(ctx):
        try:
            h = await bot.send_message(chat_id, header, disable_web_page_preview=True)
            c = await message.copy_to(chat_id)
            session.add(SupportLink(chat_id=chat_id, message_id=h.message_id, user_id=message.from_user.id))
            session.add(SupportLink(chat_id=chat_id, message_id=c.message_id, user_id=message.from_user.id))
            delivered = True
        except (TelegramBadRequest, TelegramForbiddenError):
            continue
    await session.commit()
    if delivered:
        await message.answer("✅ وصلت رسالتك للإدارة، سيصلك الرد هنا.", reply_markup=menu)
    else:
        await message.answer("⚠️ تعذر إيصال الرسالة حالياً، حاول لاحقاً.", reply_markup=menu)


# ---------- البحث النصي (آخر معالج للرسائل النصية) ----------


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def text_search(message: Message, session: AsyncSession) -> None:
    query = message.text.strip()
    if len(query) < 2:
        await message.answer(texts.SEARCH_SHORT)
        return
    text, kb = await views.search_view(session, query[:60])
    await message.answer(text, reply_markup=kb)
