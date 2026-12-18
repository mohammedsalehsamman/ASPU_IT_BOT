"""/start وطلب الانتساب: الاسم ← الرقم الجامعي ← السنة ← تأكيد."""

from __future__ import annotations

import html
import logging
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import RegCB
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import APPROVED, BANNED, DEAN_ROLES, PENDING, REJECTED, User
from bot.handlers.common import menu_for
from bot.keyboards import btn, chunk, main_menu, markup
from bot.services import roles, roster
from bot.services.approval import approve_user
from bot.services.notify import safe_send, send_request, send_to_admins
from bot.utils.arabic import is_arabic_name, to_ascii_digits
from bot.utils.tg import user_link

log = logging.getLogger(__name__)

router = Router(name="registration")
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

class Reg(StatesGroup):
    name = State()
    uni_id = State()
    year = State()
    confirm = State()


def _begin_kb():
    return markup([[btn("📝 تقديم طلب انتساب", RegCB(a="begin"))]])


def _reapply_wait_minutes(user: User | None, cooldown_minutes: int) -> int:
    """كم دقيقة باقية قبل أن يستطيع الطالب المرفوض إعادة التقديم."""
    if user is None or user.status != REJECTED or user.requested_at is None or cooldown_minutes <= 0:
        return 0
    remaining = user.requested_at + timedelta(minutes=cooldown_minutes) - utcnow()
    return max(0, int(remaining.total_seconds() // 60) + 1) if remaining.total_seconds() > 0 else 0


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    session: AsyncSession,
    db_user: User | None,
    is_admin: bool,
    ctx: AppContext,
    bot: Bot,
) -> None:
    await state.clear()
    if command.args and command.args.startswith("staff_"):
        await _redeem_staff_invite(message, command.args[len("staff_"):], session, ctx, bot)
        return
    if is_admin or (db_user and db_user.status == APPROVED):
        name = html.escape(db_user.full_name.split()[0]) if db_user and db_user.full_name else ""
        await message.answer(
            f"👋 أهلاً {name}\nاختر من القائمة بالأسفل 👇",
            reply_markup=await menu_for(session, message.from_user.id, is_admin),
        )
        await _handle_deep_link(command.args, message, session, ctx, bot, is_admin)
        return
    if db_user and db_user.status == PENDING:
        await message.answer(texts.PENDING)
        return
    if db_user and db_user.status == BANNED:
        await message.answer(texts.BANNED)
        return
    if not ctx.settings.get_bool("registration_open"):
        await message.answer(texts.REGISTRATION_CLOSED)
        return
    text = texts.WELCOME
    if db_user and db_user.status == REJECTED and db_user.reject_reason:
        text += f"\n\n⚠️ تم رفض طلبك السابق: {html.escape(db_user.reject_reason)}"
    await message.answer(text, reply_markup=_begin_kb())


def _staff_welcome_hint(role: str) -> str:
    if role in DEAN_ROLES:
        return (
            "كل أدواتك في الأزرار بالأسفل 👇: الإعلانات الرسمية، الشكاوى، الكادر، التقويم الأكاديمي، "
            "الاستبيانات، والتقارير. (أو الأمر /dean)"
        )
    return (
        "كل أدواتك في الأزرار بالأسفل 👇: رفع المحتوى، الإعلانات، إلغاء المحاضرات، الوظائف والتسليمات.\n"
        "💡 تستطيع أيضاً إرسال أي ملف هنا مباشرة لنشره في إحدى موادك.\n"
        "ستظهر موادك فور تعيينها من الإدارة."
    )


async def _redeem_staff_invite(
    message: Message, token: str, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    """رابط دعوة رسمي للكادر (دكتور، عميد…): يُستخدم مرة واحدة."""
    try:
        staff = await roles.redeem_invite(
            session, token[:32], message.from_user.id, message.from_user.username, message.from_user.full_name
        )
    except roles.InviteError as e:
        await message.answer(f"⚠️ {e}")
        return
    await message.answer(
        f"✅ أهلاً <b>{html.escape(staff.official_name)}</b>\n"
        f"تم اعتماد حسابك رسمياً بصفة: {roles.role_label(staff.role)}\n\n"
        + _staff_welcome_hint(staff.role),
        reply_markup=main_menu(ctx.is_admin(staff.tg_id), staff.role),
    )
    from bot.main import bot_staff_commands

    await bot_staff_commands(bot, staff.tg_id, staff.role)
    notice = (
        "🆕 <b>انضمام كادر معتمد</b>\n"
        f"{roles.role_label(staff.role)}: <b>{html.escape(staff.official_name)}</b>\n"
        f"💬 {user_link(staff.tg_id, staff.official_name, message.from_user.username)}"
    )
    if ctx.dean_group_id and ctx.dean_group_id != ctx.admin_group_id:
        await safe_send(bot, ctx.dean_group_id, notice, disable_web_page_preview=True)
    await send_to_admins(bot, ctx, notice, disable_web_page_preview=True)


async def _handle_deep_link(
    args: str | None, message: Message, session: AsyncSession, ctx: AppContext, bot: Bot, is_admin: bool
) -> None:
    if not args or len(args) > 32:
        return
    kind, _, raw_id = args.partition("_")
    if not raw_id.isdigit() or len(raw_id) > 9:
        return
    if kind == "f":
        await ctx.delivery.send(
            bot, message.chat.id, int(raw_id), user_id=message.from_user.id, is_admin=is_admin
        )
    elif kind == "s":
        text, kb = await views.subject_view(
            session, int(raw_id), user_id=message.from_user.id, is_admin=is_admin,
            can_contribute=ctx.settings.get_bool("contributions_open"),
        )
        await message.answer(text, reply_markup=kb)


@router.message(Command("cancel"))
@router.message(F.text == texts.BTN_CANCEL)
async def cmd_cancel(
    message: Message, state: FSMContext, db_user: User | None, is_admin: bool, session: AsyncSession
) -> None:
    await state.clear()
    approved = is_admin or (db_user is not None and db_user.status == APPROVED)
    kb = await menu_for(session, message.from_user.id, is_admin) if approved else ReplyKeyboardRemove()
    await message.answer(texts.CANCELLED, reply_markup=kb)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "ℹ️ <b>المساعدة</b>\n\n"
        f"{texts.BTN_MY}: موادك التي اخترتها (تصلك إشعاراتها)\n"
        f"{texts.BTN_SUBJECTS}: تصفح المواد حسب السنة\n"
        f"{texts.BTN_SEARCH}: اكتب أي كلمة للبحث مباشرة\n"
        f"{texts.BTN_LATEST}: آخر الملفات المضافة\n"
        f"{texts.BTN_FAVS}: ملفاتك المحفوظة\n"
        f"{texts.BTN_EXAMS}: مواعيد امتحانات موادك (ويصلك تذكير قبلها بيوم)\n"
        "📤 ساهم بملف: من صفحة أي مادة، ارفع ملخصاً أو حلاً ليستفيد منه زملاؤك\n"
        f"{texts.BTN_SUPPORT}: راسل الإدارة\n\n"
        "/start القائمة الرئيسية • /cancel إلغاء العملية الحالية"
    )


# ---------- خطوات الطلب ----------


@router.callback_query(RegCB.filter(F.a == "begin"))
async def reg_begin(call: CallbackQuery, state: FSMContext, db_user: User | None, ctx: AppContext) -> None:
    if db_user and db_user.status in (APPROVED, PENDING, BANNED):
        await call.answer("لديك حساب أو طلب مسبق.", show_alert=True)
        return
    if not ctx.settings.get_bool("registration_open"):
        await call.answer(texts.REGISTRATION_CLOSED, show_alert=True)
        return
    wait = _reapply_wait_minutes(db_user, ctx.reapply_cooldown_minutes)
    if wait:
        await call.answer(texts.REAPPLY_WAIT.format(minutes=wait), show_alert=True)
        return
    await state.set_state(Reg.name)
    await call.message.answer(
        "1️⃣ أرسل <b>اسمك الثلاثي</b> باللغة العربية:\n"
        "<i>مثال: محمد أحمد الخطيب</i>\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(Reg.name, F.text)
async def reg_name(message: Message, state: FSMContext) -> None:
    name = " ".join(message.text.split())
    if len(name) > 80 or not is_arabic_name(name, 3):
        await message.answer("⚠️ أرسل الاسم الثلاثي بالأحرف العربية فقط (3 كلمات على الأقل).")
        return
    await state.update_data(full_name=name)
    await state.set_state(Reg.uni_id)
    await message.answer("2️⃣ أرسل <b>رقمك الجامعي</b> (أرقام فقط):")


@router.message(Reg.uni_id, F.text)
async def reg_uni_id(message: Message, state: FSMContext, session: AsyncSession) -> None:
    uni_id = to_ascii_digits(message.text.strip()).replace(" ", "")
    if not uni_id.isdigit() or not 3 <= len(uni_id) <= 15:
        await message.answer("⚠️ الرقم الجامعي يجب أن يتكون من أرقام فقط.")
        return
    taken = await session.scalar(
        select(User.tg_id).where(
            User.university_id == uni_id,
            User.tg_id != message.from_user.id,
            User.status.in_([PENDING, APPROVED, BANNED]),
        )
    )
    if taken:
        await message.answer(
            "⚠️ هذا الرقم الجامعي مسجّل بحساب آخر.\nإذا كان هذا خطأ، تواصل مع الإدارة. /cancel"
        )
        return
    await state.update_data(university_id=uni_id)
    await state.set_state(Reg.year)
    buttons = [btn(name, RegCB(a="year", v=y)) for y, name in texts.YEAR_NAMES.items()]
    await message.answer("3️⃣ اختر <b>سنتك الدراسية</b>:", reply_markup=markup(chunk(buttons, 2)))


@router.callback_query(Reg.year, RegCB.filter(F.a == "year"))
async def reg_year(call: CallbackQuery, callback_data: RegCB, state: FSMContext) -> None:
    if callback_data.v not in texts.YEAR_NAMES:
        await call.answer()
        return
    await state.update_data(year=callback_data.v)
    await state.set_state(Reg.confirm)
    data = await state.get_data()
    text = (
        "📋 <b>راجع بياناتك قبل الإرسال</b>\n\n"
        f"👤 الاسم: {html.escape(data['full_name'])}\n"
        f"🎫 الرقم الجامعي: {data['university_id']}\n"
        f"🎓 السنة: {texts.year_label(data['year'])}"
    )
    kb = markup(
        [[btn("✅ تأكيد وإرسال", RegCB(a="confirm")), btn("✏️ إعادة الإدخال", RegCB(a="restart"))]]
    )
    await call.message.edit_text(text, reply_markup=kb)
    await call.answer()


@router.callback_query(Reg.confirm, RegCB.filter(F.a == "restart"))
async def reg_restart(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Reg.name)
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer("1️⃣ أرسل <b>اسمك الثلاثي</b> باللغة العربية:")
    await call.answer()


@router.callback_query(Reg.confirm, RegCB.filter(F.a == "confirm"))
async def reg_confirm(
    call: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: User | None,
    ctx: AppContext,
    bot: Bot,
) -> None:
    data = await state.get_data()
    await state.clear()
    if db_user and db_user.status in (APPROVED, PENDING, BANNED):
        await call.answer("لديك حساب أو طلب مسبق.", show_alert=True)
        return
    user = db_user
    if user is None:
        user = User(tg_id=call.from_user.id)
        session.add(user)
    user.username = call.from_user.username
    user.full_name = data["full_name"]
    user.university_id = data["university_id"]
    user.year = data["year"]
    user.status = PENDING
    user.reject_reason = None
    user.requested_at = utcnow()
    await session.commit()
    log.info("registration request from %s (%s)", user.tg_id, user.university_id)
    await call.message.edit_reply_markup(reply_markup=None)

    # التحقق بقائمة الطلاب: الرقم موجود والاسم مطابق ← قبول فوري
    if ctx.settings.get_bool("roster_mode") and await roster.matches(
        session, user.university_id, user.full_name
    ):
        await approve_user(bot, user, None, ctx)
        await session.commit()
        await call.answer()
        await send_to_admins(
            bot,
            ctx,
            "✅ <b>قبول تلقائي (من قائمة الطلاب)</b>\n\n"
            f"👤 {html.escape(user.full_name)}\n"
            f"🎫 <code>{html.escape(user.university_id or '')}</code>\n"
            f"🎓 {texts.year_label(user.year)}\n"
            f"💬 {user_link(user.tg_id, user.full_name, user.username)}",
        )
        return

    await call.message.answer(
        "✅ <b>تم إرسال طلبك بنجاح!</b>\n\nستتم مراجعته من الإدارة وستصلك رسالة فور القبول ⏳"
    )
    await call.answer()
    await send_request(bot, ctx, user)


@router.callback_query(RegCB.filter())
async def reg_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة، أرسل /start من جديد.", show_alert=True)


@router.message(StateFilter(Reg.name, Reg.uni_id))
async def reg_text_expected(message: Message) -> None:
    await message.answer("⚠️ أرسل نصاً من فضلك. /cancel للإلغاء")


@router.message(StateFilter(Reg.year, Reg.confirm))
async def reg_button_expected(message: Message) -> None:
    await message.answer("👆 اختر من الأزرار في الرسالة السابقة، أو /cancel للإلغاء.")
