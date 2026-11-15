"""الإعدادات: التسجيل، حماية المحتوى، الصيانة، المشرفون، قناة التخزين، قائمة الطلاب، المواعيد."""

from __future__ import annotations

import html
import io
import logging
from datetime import datetime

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
from bot.keyboards import btn, chunk, markup, short
from bot.services import roster
from bot.services.schedule import WEEKDAYS, apply_schedule
from bot.utils.arabic import to_ascii_digits

audit = logging.getLogger("audit")
router = Router(name="admin_settings")

TOGGLES = {
    "reg": ("registration_open", "📝 التسجيل", "مفتوح", "مغلق"),
    "prot": ("protect_content", "🔒 حماية المحتوى (منع التوجيه والحفظ)", "مفعّلة", "متوقفة"),
    "maint": ("maintenance", "🛠 وضع الصيانة", "مفعّل", "متوقف"),
    "ctb": ("contributions_open", "📤 مساهمات الطلاب", "مفتوحة", "مغلقة"),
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
    roster_on = ctx.settings.get_bool("roster_mode")
    lines.append(f"📋 القبول التلقائي بقائمة الطلاب: {'🟢 مفعّل' if roster_on else '🔴 متوقف'}")
    rows.append([btn("👮 المشرفون", SetCB(a="admins")), btn("🗄 قناة التخزين", SetCB(a="storage"))])
    rows.append([btn("📋 قائمة الطلاب", SetCB(a="roster")), btn("⏱ المواعيد", SetCB(a="sched"))])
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


# ---------- قائمة الطلاب ----------

MAX_ROSTER_BYTES = 2 * 1024 * 1024


async def _roster_view(session: AsyncSession, ctx: AppContext):
    count = await roster.roster_count(session)
    on = ctx.settings.get_bool("roster_mode")
    updated = ctx.settings.get("roster_updated_at") or "—"
    text = (
        "📋 <b>قائمة الطلاب</b>\n\n"
        f"👥 عدد الطلاب في القائمة: {count}\n"
        f"🕒 آخر رفع: {updated}\n"
        f"⚙️ القبول التلقائي: {'🟢 مفعّل' if on else '🔴 متوقف'}\n\n"
        "عند التفعيل: الطالب الذي يطابق <b>رقمه الجامعي</b> القائمة، ويطابق <b>اسمه الأول واسم عائلته</b> "
        "الاسمَ المسجّل، يُقبل فوراً. ومن لا يطابق يصل طلبه للإدارة كالمعتاد."
    )
    rows = [
        [btn("🔴 إيقاف القبول التلقائي" if on else "🟢 تفعيل القبول التلقائي", SetCB(a="rmode"))],
        [btn("📤 رفع ملف CSV", SetCB(a="rup"))],
    ]
    if count:
        rows.append([btn("🗑 حذف القائمة", SetCB(a="rclr"))])
    rows.append([btn("🔙 رجوع", AdmCB(a="settings"))])
    return text, markup(rows)


@router.callback_query(SetCB.filter(F.a == "roster"))
async def roster_menu(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *await _roster_view(session, ctx))


@router.callback_query(SetCB.filter(F.a == "rmode"))
async def roster_toggle(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    if not ctx.settings.get_bool("roster_mode") and not await roster.roster_count(session):
        await call.answer("⚠️ ارفع ملف قائمة الطلاب أولاً.", show_alert=True)
        return
    value = await ctx.settings.toggle("roster_mode")
    audit.info("admin %s set roster_mode=%s", call.from_user.id, value)
    await show(call, *await _roster_view(session, ctx))


@router.callback_query(SetCB.filter(F.a == "rup"))
async def roster_upload_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.roster_upload)
    await call.message.answer(
        "📤 أرسل ملف <b>CSV</b> فيه عمودان: <b>الرقم الجامعي</b> و<b>الاسم</b>.\n\n"
        "<code>university_id,full_name\n2024123,محمد أحمد الخطيب</code>\n\n"
        "• من Excel: «حفظ باسم» ← <b>CSV UTF-8</b>.\n"
        "• سطر العناوين اختياري، وترتيب العمودين لا يهم.\n"
        "• الملف الجديد <b>يستبدل</b> القائمة الحالية بالكامل.\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.roster_upload, F.document)
async def roster_upload(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    doc = message.document
    name = (doc.file_name or "").lower()
    if not name.endswith((".csv", ".txt")):
        await message.answer("⚠️ أرسل ملفاً بصيغة <b>.csv</b>. /cancel للإلغاء")
        return
    if doc.file_size and doc.file_size > MAX_ROSTER_BYTES:
        await message.answer("⚠️ الملف كبير جداً (الحد 2MB).")
        return
    buf = await bot.download(doc, destination=io.BytesIO())
    parsed = roster.parse_roster(buf.getvalue())
    if not parsed.rows:
        reasons = "\n".join(f"• {html.escape(e)}" for e in parsed.errors[:10])
        await message.answer(
            f"❌ لم أستورد أي طالب، والقائمة الحالية لم تتغير.\n{reasons}\n\nأرسل ملفاً آخر أو /cancel"
        )
        return
    await state.clear()
    await roster.replace_roster(session, parsed.rows)
    await ctx.settings.set("roster_updated_at", datetime.now().strftime("%Y-%m-%d %H:%M"))
    audit.info("admin %s uploaded roster: %s students", message.from_user.id, len(parsed.rows))
    lines = [f"✅ تم استيراد <b>{len(parsed.rows)}</b> طالب."]
    if parsed.duplicates:
        lines.append(f"🔁 أرقام مكررة (اعتُمد آخر سطر): {parsed.duplicates}")
    if parsed.errors:
        lines.append(f"⚠️ أسطر مرفوضة: {len(parsed.errors)}")
        lines += [f"• {html.escape(e)}" for e in parsed.errors[:10]]
        if len(parsed.errors) > 10:
            lines.append("…")
    await message.answer("\n".join(lines))
    text, kb = await _roster_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.message(AdminStates.roster_upload)
async def roster_upload_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("📎 أرسل ملف CSV كمستند (Document)، أو /cancel للإلغاء.")


@router.callback_query(SetCB.filter(F.a == "rclr"))
async def roster_clear_confirm(call: CallbackQuery) -> None:
    await show(
        call,
        "⚠️ حذف قائمة الطلاب بالكامل؟ (سيتوقف القبول التلقائي، ولن يتأثر الطلاب المقبولون)",
        markup([[btn("🗑 نعم، احذف", SetCB(a="rclr_yes")), btn("❌ لا", SetCB(a="roster"))]]),
    )


@router.callback_query(SetCB.filter(F.a == "rclr_yes"))
async def roster_clear(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    await roster.clear_roster(session)
    await ctx.settings.set("roster_mode", False)
    audit.info("admin %s cleared roster", call.from_user.id)
    await call.answer("✅ حُذفت القائمة")
    await show(call, *await _roster_view(session, ctx))


# ---------- المواعيد ----------

# (المفتاح، العنوان، أقل قيمة، أكبر قيمة، الوحدة)
NUM_FIELDS = [
    ("sync_interval_hours", "🔄 مزامنة Drive كل", 1, 168, "ساعة"),
    ("backup_hour", "💾 ساعة النسخة الاحتياطية اليومية", 0, 23, ""),
    ("weekly_report_hour", "📊 ساعة التقرير الأسبوعي", 0, 23, ""),
    ("reapply_cooldown_min", "⏳ مهلة إعادة التقديم بعد الرفض", 0, 1440, "دقيقة"),
    ("exam_reminder_hour", "📅 ساعة تذكير الامتحانات (مساء اليوم السابق)", 0, 23, ""),
]
WEEKDAY_NAMES = texts.WEEKDAY_NAMES
SCHEDULE_KEYS = [f[0] for f in NUM_FIELDS] + ["weekly_report_day"]


def _num_value(ctx: AppContext, key: str) -> int:
    return {
        "sync_interval_hours": ctx.sync_interval_hours,
        "backup_hour": ctx.backup_hour,
        "weekly_report_hour": ctx.weekly_report_hour,
        "reapply_cooldown_min": ctx.reapply_cooldown_minutes,
        "exam_reminder_hour": ctx.exam_reminder_hour,
    }[key]


def _fmt(key: str, value: int, unit: str) -> str:
    if key in ("backup_hour", "weekly_report_hour", "exam_reminder_hour"):
        return f"{value:02d}:00"
    return f"{value} {unit}"


def _schedule_view(ctx: AppContext):
    day = WEEKDAY_NAMES.get(ctx.weekly_report_day, ctx.weekly_report_day)
    lines = ["⏱ <b>المواعيد</b>\n"]
    rows = []
    for i, (key, label, _lo, _hi, unit) in enumerate(NUM_FIELDS):
        value = _fmt(key, _num_value(ctx, key), unit)
        lines.append(f"{label}: <b>{value}</b>")
        rows.append([btn(f"{label}: {value}", SetCB(a="num", v=i))])
    lines.append(f"📅 يوم التقرير الأسبوعي: <b>{day}</b>")
    rows.append([btn(f"📅 يوم التقرير: {day}", SetCB(a="wdays"))])
    lines.append(f"\n🕒 المنطقة الزمنية: {html.escape(ctx.config.timezone)}")
    lines.append("ℹ️ التغييرات تُطبَّق فوراً بدون إعادة تشغيل.")
    rows.append([btn("↩️ استرجاع قيم .env", SetCB(a="sreset"))])
    rows.append([btn("🔙 رجوع", AdmCB(a="settings"))])
    return "\n".join(lines), markup(rows)


@router.callback_query(SetCB.filter(F.a == "sched"))
async def schedule_menu(call: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *_schedule_view(ctx))


@router.callback_query(SetCB.filter(F.a == "num"))
async def num_prompt(call: CallbackQuery, callback_data: SetCB, state: FSMContext) -> None:
    if not 0 <= callback_data.v < len(NUM_FIELDS):
        await call.answer()
        return
    _key, label, lo, hi, unit = NUM_FIELDS[callback_data.v]
    await state.set_state(AdminStates.number_input)
    await state.update_data(field=callback_data.v)
    await call.message.answer(
        f"{label}\n\nأرسل رقماً من {lo} إلى {hi}{' ' + unit if unit else ''}. /cancel للإلغاء"
    )
    await call.answer()


@router.message(AdminStates.number_input, F.text)
async def num_set(message: Message, state: FSMContext, ctx: AppContext) -> None:
    raw = to_ascii_digits(message.text.strip())
    if raw.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    index = (await state.get_data()).get("field", -1)
    if not 0 <= index < len(NUM_FIELDS):
        await state.clear()
        return
    key, _label, lo, hi, _unit = NUM_FIELDS[index]
    if not raw.isdigit() or not lo <= int(raw) <= hi:
        await message.answer(f"⚠️ أرسل رقماً صحيحاً من {lo} إلى {hi}.")
        return
    await state.clear()
    await ctx.settings.set(key, int(raw))
    apply_schedule(ctx)
    audit.info("admin %s set %s=%s", message.from_user.id, key, raw)
    text, kb = _schedule_view(ctx)
    await message.answer(text, reply_markup=kb)


@router.callback_query(SetCB.filter(F.a == "wdays"))
async def weekday_menu(call: CallbackQuery) -> None:
    buttons = [btn(WEEKDAY_NAMES[d], SetCB(a="wday", v=i)) for i, d in enumerate(WEEKDAYS)]
    await show(
        call, "📅 اختر يوم التقرير الأسبوعي:", markup(chunk(buttons, 3) + [[btn("🔙 رجوع", SetCB(a="sched"))]])
    )


@router.callback_query(SetCB.filter(F.a == "wday"))
async def weekday_set(call: CallbackQuery, callback_data: SetCB, ctx: AppContext) -> None:
    if not 0 <= callback_data.v < len(WEEKDAYS):
        await call.answer()
        return
    day = WEEKDAYS[callback_data.v]
    await ctx.settings.set("weekly_report_day", day)
    apply_schedule(ctx)
    audit.info("admin %s set weekly_report_day=%s", call.from_user.id, day)
    await show(call, *_schedule_view(ctx))


@router.callback_query(SetCB.filter(F.a == "sreset"))
async def schedule_reset(call: CallbackQuery, ctx: AppContext) -> None:
    for key in SCHEDULE_KEYS:
        await ctx.settings.set(key, "")
    apply_schedule(ctx)
    audit.info("admin %s reset schedule to .env defaults", call.from_user.id)
    await call.answer("✅ استُرجعت القيم الافتراضية")
    await show(call, *_schedule_view(ctx))
