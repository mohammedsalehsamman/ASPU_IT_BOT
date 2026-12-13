"""🛡 حماية غروبات المواد وأرشفة الفصل: تُضبط من لوحة الإدارة ← الكادر والغروبات."""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot import texts
from bot.callbacks import AdmCB, GrpCB
from bot.context import AppContext
from bot.handlers.common import show
from bot.keyboards import btn, markup
from bot.services import moderation

router = Router(name="admin_protection")
audit = logging.getLogger("audit")

PROTECTION_KEYS = {1: "group_anti_link", 2: "group_anti_forward", 3: "group_night_mode"}


class Words(StatesGroup):
    text = State()


def _back() -> list:
    return [btn("🔙 الحماية", GrpCB(a="prot"))]


def _prot_view(ctx: AppContext):
    on = ctx.settings.get_bool
    words = moderation.banned_words(ctx)
    text = (
        "🛡 <b>حماية غروبات المواد</b>\n\n"
        "تُطبَّق على الطلاب فقط (الكادر والمندوبون والإدارة مستثنون). "
        f"بعد {moderation.WARN_LIMIT} مخالفات: كتم {moderation.MUTE_HOURS} ساعة.\n"
        f"🌙 الوضع الليلي يُغلق الكتابة من {moderation.NIGHT_START_HOUR}:00 إلى {moderation.NIGHT_END_HOUR}:00.\n\n"
        f"🚫 الكلمات المحظورة: {len(words)}"
    )
    rows = [
        [btn(f"🔗 منع الروابط: {'🟢' if on('group_anti_link') else '🔴'}", GrpCB(a="tg", v=1))],
        [btn(f"↪️ منع إعادة التوجيه: {'🟢' if on('group_anti_forward') else '🔴'}", GrpCB(a="tg", v=2))],
        [btn(f"🌙 الوضع الليلي: {'🟢' if on('group_night_mode') else '🔴'}", GrpCB(a="tg", v=3))],
        [btn("🚫 تعديل الكلمات المحظورة", GrpCB(a="words"))],
        [btn("📦 أرشفة الفصل (قراءة فقط)", GrpCB(a="arch")), btn("↩️ استعادة الغروبات", GrpCB(a="restore"))],
        [btn(texts.BTN_BACK, AdmCB(a="staff"))],
    ]
    return text, markup(rows)


@router.callback_query(GrpCB.filter(F.a == "prot"))
async def prot_menu(call: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *_prot_view(ctx))


@router.callback_query(GrpCB.filter(F.a == "tg"))
async def prot_toggle(call: CallbackQuery, callback_data: GrpCB, ctx: AppContext, bot: Bot) -> None:
    key = PROTECTION_KEYS.get(callback_data.v)
    if key is None:
        await call.answer()
        return
    new = await ctx.settings.toggle(key)
    audit.info("admin %s set %s=%s", call.from_user.id, key, new)
    if key == "group_night_mode" and not new:
        ctx.spawn(moderation.night_off(bot, ctx))  # إيقافه ليلاً يفتح الغروبات فوراً
    await show(call, *_prot_view(ctx))


@router.callback_query(GrpCB.filter(F.a == "words"))
async def words_prompt(call: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.set_state(Words.text)
    current = ctx.settings.get("group_banned_words") or "—"
    await call.message.answer(
        f"🚫 الكلمات الحالية: <code>{html.escape(current)}</code>\n\n"
        "أرسل القائمة الجديدة مفصولة بفواصل (تُستبدل بالكامل)، أو <code>-</code> لمسحها.\n"
        "/cancel للإلغاء"
    )
    await call.answer()


@router.message(Words.text, F.text)
async def words_set(message: Message, state: FSMContext, ctx: AppContext) -> None:
    raw = message.text.strip()
    if raw.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(raw) > 1000:
        await message.answer("⚠️ القائمة طويلة جداً (الحد 1000 حرف).")
        return
    await state.clear()
    await ctx.settings.set("group_banned_words", "" if raw == "-" else raw)
    audit.info("admin %s updated banned words", message.from_user.id)
    await message.answer(f"✅ حُفظت {len(moderation.banned_words(ctx))} كلمة.", reply_markup=markup([_back()]))


@router.callback_query(GrpCB.filter(F.a == "arch"))
async def archive_confirm(call: CallbackQuery) -> None:
    await show(
        call,
        "📦 <b>أرشفة الفصل؟</b>\nستصبح كل غروبات المواد للقراءة فقط ولا تقبل أعضاء جدداً. يمكنك استعادتها لاحقاً.",
        markup([[btn("📦 نعم أرشف", GrpCB(a="archyes")), btn("❌ لا", GrpCB(a="prot"))]]),
    )


@router.callback_query(GrpCB.filter(F.a == "archyes"))
async def archive_run(call: CallbackQuery, bot: Bot, ctx: AppContext) -> None:
    audit.info("admin %s archived all groups", call.from_user.id)
    await call.answer("📦 بدأت الأرشفة…")
    done = await moderation.archive_groups(bot, ctx)
    await show(call, f"✅ أُرشفت {done} مجموعة.", markup([_back()]))


@router.callback_query(GrpCB.filter(F.a == "restore"))
async def restore_run(call: CallbackQuery, bot: Bot, ctx: AppContext) -> None:
    audit.info("admin %s restored all groups", call.from_user.id)
    await call.answer("↩️ جارٍ الاستعادة…")
    done = await moderation.restore_groups(bot, ctx)
    await show(call, f"✅ استُعيدت {done} مجموعة.", markup([_back()]))
