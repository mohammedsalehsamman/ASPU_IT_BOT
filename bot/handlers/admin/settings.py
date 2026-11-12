"""الإعدادات: التسجيل، حماية المحتوى، الصيانة، المشرفون، قناة التخزين."""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, SetCB
from bot.context import AppContext
from bot.db.models import APPROVED, User
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, markup, short
from bot.utils.arabic import to_ascii_digits

audit = logging.getLogger("audit")
router = Router(name="admin_settings")

TOGGLES = {
    "reg": ("registration_open", "📝 التسجيل", "مفتوح", "مغلق"),
    "prot": ("protect_content", "🔒 حماية المحتوى (منع التوجيه والحفظ)", "مفعّلة", "متوقفة"),
    "maint": ("maintenance", "🛠 وضع الصيانة", "مفعّل", "متوقف"),
}


def _settings_view(ctx: AppContext):
    lines = ["⚙️ <b>الإعدادات</b>\n"]
    rows = []
    for code, (key, label, on, off) in TOGGLES.items():
        state = ctx.settings.get_bool(key)
        lines.append(f"{label}: {'🟢 ' + on if state else '🔴 ' + off}")
        rows.append([btn(f"{label}: {on if state else off}", SetCB(a=code))])
    limit = ctx.settings.get_int("daily_file_limit")
    limit_text = f"{limit} ملف / 24 ساعة" if limit else "بلا حد"
    lines.append(f"📥 حد التحميل لكل طالب: {limit_text}")
    rows.append([btn(f"📥 حد التحميل: {limit_text}", SetCB(a="limit"))])
    group = ctx.admin_group_id
    channel = ctx.storage_channel_id
    lines.append(f"\n👥 مجموعة الإدارة: {'<code>' + str(group) + '</code>' if group else 'غير محددة (الطلبات تصل للخاص)'}")
    lines.append(f"🗄 قناة التخزين: {'<code>' + str(channel) + '</code>' if channel else 'غير محددة'}")
    lines.append(
        "\nℹ️ لتحديد مجموعة الإدارة: أضف البوت للمجموعة كمشرف ثم أرسل فيها /set_admin_group"
    )
    rows.append([btn("👮 المشرفون", SetCB(a="admins")), btn("🗄 قناة التخزين", SetCB(a="storage"))])
    rows.append([btn("🔙 لوحة الإدارة", AdmCB(a="home"))])
    return "\n".join(lines), markup(rows)


@router.callback_query(AdmCB.filter(F.a == "settings"))
async def settings_menu(call: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *_settings_view(ctx))


@router.callback_query(SetCB.filter(F.a.in_(TOGGLES)))
async def toggle_setting(call: CallbackQuery, callback_data: SetCB, ctx: AppContext) -> None:
    key = TOGGLES[callback_data.a][0]
    value = await ctx.settings.toggle(key)
    audit.info("admin %s set %s=%s", call.from_user.id, key, value)
    await show(call, *_settings_view(ctx))


# ---------- حد التحميل اليومي ----------


@router.callback_query(SetCB.filter(F.a == "limit"))
async def limit_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.daily_limit)
    await call.message.answer(
        "📥 أرسل الحد الأقصى لعدد الملفات لكل طالب خلال 24 ساعة.\n"
        "أرسل 0 لإلغاء الحد. (المقترح: 300) /cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.daily_limit, F.text)
async def limit_set(message: Message, state: FSMContext, ctx: AppContext) -> None:
    raw = to_ascii_digits(message.text.strip())
    if raw.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if not raw.isdigit() or int(raw) > 100000:
        await message.answer("⚠️ أرسل رقماً صحيحاً (0 = بلا حد).")
        return
    await state.clear()
    await ctx.settings.set("daily_file_limit", int(raw))
    audit.info("admin %s set daily_file_limit=%s", message.from_user.id, raw)
    text, kb = _settings_view(ctx)
    await message.answer(text, reply_markup=kb)


# ---------- المشرفون ----------


async def _admins_view(session: AsyncSession, ctx: AppContext):
    db_admins = (await session.scalars(select(User).where(User.is_admin.is_(True)))).all()
    lines = ["👮 <b>المشرفون</b>\n", "<b>من ملف .env (دائمون):</b>"]
    lines += [f"• <code>{uid}</code>" for uid in sorted(ctx.config.admins)] or ["—"]
    lines.append("\n<b>مضافون من البوت:</b>")
    rows = []
    for u in db_admins:
        lines.append(f"• {html.escape(u.full_name)} — <code>{u.tg_id}</code>")
        rows.append([btn(f"❌ إزالة {short(u.full_name, 25)}", SetCB(a="rmadm", v=u.tg_id))])
    if not db_admins:
        lines.append("—")
    rows.append([btn("➕ إضافة مشرف", SetCB(a="addadm"))])
    rows.append([btn("🔙 رجوع", AdmCB(a="settings"))])
    return "\n".join(lines), markup(rows)


@router.callback_query(SetCB.filter(F.a == "admins"))
async def admins_menu(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    await show(call, *await _admins_view(session, ctx))


@router.callback_query(SetCB.filter(F.a == "rmadm"))
async def remove_admin(call: CallbackQuery, callback_data: SetCB, session: AsyncSession, ctx: AppContext) -> None:
    user = await session.get(User, callback_data.v)
    if user:
        user.is_admin = False
        await session.commit()
    await call.answer("✅ أُزيل")
    await show(call, *await _admins_view(session, ctx))


@router.callback_query(SetCB.filter(F.a == "addadm"))
async def add_admin_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.add_admin)
    await call.message.answer(
        "➕ أرسل رقم حساب (id) المشرف الجديد.\n"
        "يمكنه معرفة رقمه من @userinfobot. /cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.add_admin, F.text)
async def add_admin(message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    raw = to_ascii_digits(message.text.strip())
    if raw.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if not raw.isdigit():
        await message.answer("⚠️ أرسل رقماً فقط.")
        return
    await state.clear()
    uid = int(raw)
    user = await session.get(User, uid)
    if user is None:
        user = User(tg_id=uid, full_name=f"مشرف {uid}", status=APPROVED, university_id="admin")
        session.add(user)
    user.is_admin = True
    user.status = APPROVED
    await session.commit()
    text, kb = await _admins_view(session, ctx)
    await message.answer("✅ تمت الإضافة. يجب أن يرسل المشرف /start للبوت.\n\n" + text, reply_markup=kb)


# ---------- قناة التخزين ----------


@router.callback_query(SetCB.filter(F.a == "storage"))
async def storage_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.storage_channel)
    await call.message.answer(
        "🗄 <b>قناة التخزين</b> (اختيارية، لازمة فقط لـ «تسخين الكاش»)\n\n"
        "1. أنشئ قناة خاصة.\n"
        "2. أضف البوت إليها كمشرف.\n"
        "3. انشر أي رسالة في القناة ثم <b>أعد توجيهها (Forward)</b> إلى هنا.\n\n"
        "أرسل - لإلغاء القناة الحالية. /cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.storage_channel)
async def storage_set(message: Message, state: FSMContext, ctx: AppContext, bot: Bot) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if message.text and message.text.strip() == "-":
        await state.clear()
        await ctx.settings.set("storage_channel_id", "")
        await message.answer("✅ أُلغيت قناة التخزين.")
        return
    origin = message.forward_origin
    chat = getattr(origin, "chat", None)
    if chat is None or chat.type != "channel":
        await message.answer("⚠️ أعد توجيه رسالة من القناة نفسها (Forward).")
        return
    try:
        member = await bot.get_chat_member(chat.id, bot.id)
        is_channel_admin = member.status in ("administrator", "creator")
    except (TelegramBadRequest, TelegramForbiddenError):
        is_channel_admin = False
    if not is_channel_admin:
        await message.answer("⚠️ البوت ليس مشرفاً في هذه القناة. أضفه كمشرف ثم أعد المحاولة.")
        return
    await state.clear()
    await ctx.settings.set("storage_channel_id", chat.id)
    await message.answer(f"✅ تم اعتماد القناة «{html.escape(chat.title or '')}» للتخزين.")
