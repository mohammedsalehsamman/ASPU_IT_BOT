"""👨‍🏫 الكادر والغروبات: دعوة الدكاترة والعمادة برابط رسمي، تعيين المواد، وإنشاء غروبات المواد.

إدارة الكادر (manage_router) متاحة للأدمن وللعميد ورئيس القسم، لكن العمادة تدير الدكاترة والمعيدين
والمندوبين فقط. إنشاء الغروبات وحمايتها (router) للأدمن فقط."""

from __future__ import annotations

import html
import logging
import secrets

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, DeanCB, GrpCB, StaffCB
from bot.context import AppContext
from bot.db.models import VISIBLE_SUBJECT, CourseGroup, Staff, Subject, SubjectStaff
from bot.filters import CanManage
from bot.handlers.admin.panel import back_to_panel
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, short
from bot.services import groups, roles
from bot.services.notify import safe_send

router = Router(name="admin_staff")  # داخل راوتر الأدمن
manage_router = Router(name="staff_manage")
manage_router.message.filter(CanManage())  # رسائله كلها حالات FSM
manage_router.callback_query.filter(CanManage(StaffCB.__prefix__))
audit = logging.getLogger("audit")
log = logging.getLogger(__name__)


class Invite(StatesGroup):
    name = State()


# ---------- القائمة ----------


def _back_home(is_admin: bool) -> list:
    """زر الرجوع: لوحة الإدارة للأدمن، ولوحة العمادة للعميد ورئيس القسم."""
    return back_to_panel() if is_admin else [btn("🔙 لوحة العمادة", DeanCB(a="home"))]


async def _menu_view(session: AsyncSession, ctx: AppContext, is_admin: bool = True):
    staff = (await session.scalars(select(Staff).order_by(Staff.role, Staff.official_name))).all()
    lines = ["👨‍🏫 <b>الكادر" + (" والغروبات" if is_admin else "") + "</b>\n"]
    if is_admin:
        total = await session.scalar(select(func.count()).select_from(Subject).where(VISIBLE_SUBJECT)) or 0
        have = await session.scalar(
            select(func.count()).select_from(CourseGroup).where(CourseGroup.status == "active")
        ) or 0
        lines += [
            f"👥 غروبات المواد: {have} من {total}",
            f"🤖 الحساب المساعد: {'مفعّل ✅' if ctx.group_creator else 'غير مفعّل (الربط يدوي)'}",
            f"🏛 مجموعة العمادة: {'مضبوطة ✅' if ctx.dean_group_id else 'غير مضبوطة (/set_dean_group)'}",
        ]
    lines.append(f"👨‍🏫 الكادر المعتمد: {len(staff)}")
    text = "\n".join(lines)
    rows = [[btn("➕ دعوة عضو كادر", StaffCB(a="new"))]]
    for st in staff[:40]:
        label = roles.ROLE_LABELS[st.role].split()[0]
        rows.append([btn(short(f"{label} {st.official_name}"), StaffCB(a="card", id=st.tg_id))])
    if not is_admin:
        rows.append(_back_home(False))
        return text, markup(rows)
    if ctx.group_creator:
        rows.append([btn("🧪 تجربة أول مادتين", GrpCB(a="pilot"))])
        rows.append([btn("🏗 إنشاء كل الغروبات الناقصة", GrpCB(a="make"))])
        enabled = ctx.settings.get_bool("group_on_subscribe")
        rows.append([btn(f"إنشاء تلقائي عند إضافة الطالب مادة: {'🟢' if enabled else '🔴'}", GrpCB(a="auto"))])
    rows.append([btn("🛡 حماية الغروبات والأرشفة", GrpCB(a="prot"))])
    rows.append(back_to_panel())
    return text, markup(rows)


@router.callback_query(AdmCB.filter(F.a == "staff"))
async def staff_menu(call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext) -> None:
    await state.clear()
    await show(call, *await _menu_view(session, ctx))


@manage_router.callback_query(StaffCB.filter(F.a == "menu"))
async def staff_menu_any(
    call: CallbackQuery, state: FSMContext, session: AsyncSession, ctx: AppContext, is_admin: bool
) -> None:
    await state.clear()
    await show(call, *await _menu_view(session, ctx, is_admin))


async def _target(session: AsyncSession, staff_id: int, is_admin: bool) -> Staff | None:
    """عضو كادر يملك صاحب الطلب إدارته. العمادة لا تدير العميد ولا رئيس القسم."""
    st = await session.get(Staff, staff_id)
    if st is None or not roles.can_manage_role(st.role, is_admin=is_admin):
        return None
    return st


# ---------- دعوة عضو كادر ----------


@manage_router.callback_query(StaffCB.filter(F.a == "new"))
async def invite_pick_role(call: CallbackQuery, is_admin: bool) -> None:
    rows = [
        [btn(label, StaffCB(a="role", v=i))]
        for i, (role, label) in enumerate(roles.ROLE_LABELS.items())
        if roles.can_manage_role(role, is_admin=is_admin)
    ]
    rows.append([btn(texts.BTN_BACK, StaffCB(a="menu"))])
    await show(call, "اختر دور الشخص:", markup(rows))


@manage_router.callback_query(StaffCB.filter(F.a == "role"))
async def invite_ask_name(call: CallbackQuery, callback_data: StaffCB, state: FSMContext, is_admin: bool) -> None:
    all_roles = list(roles.ROLE_LABELS)
    role = all_roles[callback_data.v] if 0 <= callback_data.v < len(all_roles) else None
    if role is None or not roles.can_manage_role(role, is_admin=is_admin):
        await call.answer("⛔ دعوة هذا الدور من صلاحية إدارة البوت فقط.", show_alert=True)
        return
    await state.set_state(Invite.name)
    await state.update_data(role=role)
    await call.message.answer(
        "✍️ أرسل <b>الاسم الرسمي</b> كما سيظهر للطلاب، مثال:\n<i>د. أحمد محمد الخطيب</i>\n\n/cancel للإلغاء"
    )
    await call.answer()


@manage_router.message(Invite.name, F.text)
async def invite_create(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext, is_admin: bool
) -> None:
    name = " ".join(message.text.split())
    if name.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if not 3 <= len(name) <= 100:
        await message.answer("⚠️ أرسل اسماً صحيحاً (3 إلى 100 حرف).")
        return
    data = await state.get_data()
    await state.clear()
    if not roles.can_manage_role(data.get("role", ""), is_admin=is_admin):
        await message.answer("⛔ دعوة هذا الدور من صلاحية إدارة البوت فقط.")
        return
    invite = await roles.create_invite(session, data["role"], name, message.from_user.id)
    link = roles.invite_link(ctx.bot_username, invite.token)
    await message.answer(
        f"✅ رابط دعوة لـ <b>{html.escape(invite.official_name)}</b> ({roles.ROLE_LABELS[invite.role]})\n\n"
        f"<code>{link}</code>\n\n"
        f"⏳ صالح {roles.INVITE_TTL_HOURS} ساعة ويعمل <b>مرة واحدة</b> فقط. أرسله له عبر قناة رسمية.",
        reply_markup=markup([[btn("🔙 الكادر", StaffCB(a="menu"))]]),
        disable_web_page_preview=True,
    )


# ---------- بطاقة عضو الكادر وتعيين المواد ----------


async def _card_view(session: AsyncSession, staff_id: int, is_admin: bool = True):
    st = await session.get(Staff, staff_id)
    if st is None:
        return "⚠️ غير موجود.", markup([[btn(texts.BTN_BACK, StaffCB(a="menu"))]])
    subjects = (await session.scalars(
        select(Subject).join(SubjectStaff, SubjectStaff.subject_id == Subject.id)
        .where(SubjectStaff.staff_id == staff_id).order_by(Subject.year, Subject.code)
    )).all()
    lines = [
        f"{roles.ROLE_LABELS[st.role]}",
        f"👤 <b>{html.escape(st.official_name)}</b>",
        f"🆔 <code>{st.tg_id}</code>",
        "",
        "📚 المواد المعيّنة:" if subjects else "📭 لا مواد معيّنة بعد.",
    ]
    lines += [f"• {html.escape(s.title)}" for s in subjects]
    rows = []
    if roles.can_manage_role(st.role, is_admin=is_admin):
        rows += [
            [btn("📚 تعيين / إلغاء مواد", StaffCB(a="yr", id=staff_id))],
            [btn("🗑 إزالة من الكادر", StaffCB(a="del", id=staff_id))],
        ]
    rows.append([btn(texts.BTN_BACK, StaffCB(a="menu"))])
    return "\n".join(lines), markup(rows)


@manage_router.callback_query(StaffCB.filter(F.a == "card"))
async def staff_card(call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, is_admin: bool) -> None:
    await show(call, *await _card_view(session, callback_data.id, is_admin))


@manage_router.callback_query(StaffCB.filter(F.a == "yr"))
async def pick_year(call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, is_admin: bool) -> None:
    if await _target(session, callback_data.id, is_admin) is None:
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    buttons = [btn(name, StaffCB(a="sj", id=callback_data.id, v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = chunk(buttons, 2) + [[btn(texts.BTN_BACK, StaffCB(a="card", id=callback_data.id))]]
    await show(call, "📚 اختر سنة المادة:", markup(rows))


async def _subjects_view(session: AsyncSession, staff_id: int, year: int):
    subjects = (await session.scalars(
        select(Subject).where(VISIBLE_SUBJECT, Subject.year == year).order_by(Subject.semester, Subject.code)
    )).all()
    mine = await roles.staff_subject_ids(session, staff_id)
    rows = [
        [btn(short(("✅ " if s.id in mine else "▫️ ") + s.title), StaffCB(a="tg", id=staff_id, v=s.id))]
        for s in subjects
    ]
    rows.append([btn(texts.BTN_BACK, StaffCB(a="yr", id=staff_id))])
    return "اضغط على المادة لتعيينها أو إلغاء تعيينها:", markup(rows)


@manage_router.callback_query(StaffCB.filter(F.a == "sj"))
async def staff_subjects(call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, is_admin: bool) -> None:
    if await _target(session, callback_data.id, is_admin) is None:
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    await show(call, *await _subjects_view(session, callback_data.id, callback_data.v))


@manage_router.callback_query(StaffCB.filter(F.a == "tg"))
async def staff_toggle_subject(
    call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, bot: Bot, ctx: AppContext, is_admin: bool
) -> None:
    staff = await _target(session, callback_data.id, is_admin)
    subject = await session.get(Subject, callback_data.v)
    if staff is None or subject is None:
        await call.answer("⚠️ غير موجود", show_alert=True)
        return
    assigned = await roles.toggle_subject(session, staff.tg_id, subject.id)
    audit.info("%s %s %s subject %s for staff %s", "admin" if is_admin else "dean", call.from_user.id,
               "assigned" if assigned else "unassigned", subject.id, staff.tg_id)
    group = await groups.get_group(session, subject.id)
    if group is not None and staff.role in roles.GROUP_ADMIN_ROLES:
        ok = await groups.promote_staff(bot, group.chat_id, staff.tg_id, promote=assigned, role=staff.role)
        if assigned and not ok and group.invite_link:
            await safe_send(
                bot, staff.tg_id,
                f"👥 تم تعيينك لمادة <b>{html.escape(subject.title)}</b>. انضم لمجموعتها من هنا:\n{group.invite_link}",
            )
    await call.answer("✅ عُيّنت" if assigned else "🗑 أُلغي التعيين")
    year = subject.year or 0
    await show(call, *await _subjects_view(session, staff.tg_id, year))


@manage_router.callback_query(StaffCB.filter(F.a == "del"))
async def staff_delete_confirm(call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, is_admin: bool) -> None:
    if await _target(session, callback_data.id, is_admin) is None:
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    await show(
        call,
        "⚠️ إزالته من الكادر وسحب إشرافه من غروبات مواده؟",
        markup([[btn("🗑 نعم", StaffCB(a="delyes", id=callback_data.id)),
                 btn("❌ لا", StaffCB(a="card", id=callback_data.id))]]),
    )


@manage_router.callback_query(StaffCB.filter(F.a == "delyes"))
async def staff_delete(
    call: CallbackQuery, callback_data: StaffCB, session: AsyncSession, bot: Bot, ctx: AppContext, is_admin: bool
) -> None:
    if await _target(session, callback_data.id, is_admin) is None:
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    subject_ids = await roles.remove_staff(session, callback_data.id)
    for sid in subject_ids:
        group = await groups.get_group(session, sid)
        if group is not None:
            await groups.promote_staff(bot, group.chat_id, callback_data.id, promote=False)
    audit.info("%s %s removed staff %s", "admin" if is_admin else "dean", call.from_user.id, callback_data.id)
    await call.answer("🗑 تمت الإزالة")
    await show(call, *await _menu_view(session, ctx, is_admin))


# ---------- إنشاء الغروبات ----------


@router.callback_query(GrpCB.filter(F.a == "auto"))
async def toggle_auto(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    enabled = await ctx.settings.toggle("group_on_subscribe")
    audit.info("admin %s set group_on_subscribe=%s", call.from_user.id, enabled)
    await show(call, *await _menu_view(session, ctx))


@router.callback_query(GrpCB.filter(F.a.in_({"make", "pilot"})))
async def preview_groups(
    call: CallbackQuery, callback_data: GrpCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    if ctx.group_creator is None:
        await call.answer("الحساب المساعد غير مفعّل.", show_alert=True)
        return
    todo = await groups.missing_subject_ids(session)
    if not todo:
        await call.answer("✅ كل المواد لها غروب.", show_alert=True)
        return
    pilot = callback_data.a == "pilot"
    if pilot:
        todo = todo[:2]
    text = "🧪 تجربة محدودة" if pilot else "🏗 إنشاء جميع الغروبات الناقصة"
    text += f"\nعدد الغروبات التي سيُنشئها حساب الكلية: {len(todo)}"
    if pilot:
        for sid in todo:
            subject = await session.get(Subject, sid)
            text += "\n• " + html.escape(groups.group_title(subject))
        if ctx.settings.get_bool("group_on_subscribe"):
            text += "\n⚠️ الإنشاء التلقائي للطلاب مفعّل وقد ينشئ غروبات إضافية."
    token = secrets.randbits(48)
    await state.update_data(group_plan=todo, group_token=token)
    await show(call, text, markup([
        [btn(f"تأكيد إنشاء {len(todo)}", GrpCB(a="run", id=token))],
        [btn("إلغاء", AdmCB(a="staff"))],
    ]))


@router.callback_query(GrpCB.filter(F.a == "run"))
async def make_groups(
    call: CallbackQuery, callback_data: GrpCB, state: FSMContext, bot: Bot, ctx: AppContext
) -> None:
    data = await state.get_data()
    todo = data.get("group_plan")
    if not todo or data.get("group_token") != callback_data.id or ctx.group_creator is None:
        await call.answer("انتهت صلاحية التأكيد. افتح قائمة الكادر والغروبات مجدداً.", show_alert=True)
        return
    if ctx.provisioning:
        await call.answer("هناك عملية إنشاء جارية بالفعل.", show_alert=True)
        return
    chat_id = call.message.chat.id

    async def run() -> None:
        try:
            await groups.provision_missing(bot, ctx, report_chat_id=chat_id, subject_ids=todo)
        except Exception:
            log.exception("group provisioning interrupted")
            await safe_send(bot, chat_id, "⚠️ توقّف إنشاء الغروبات. راجع الغروبات المرتبطة قبل إعادة المحاولة.")
        finally:
            ctx.provisioning = False

    ctx.provisioning = True
    ctx.spawn(run())
    audit.info("admin %s started group provisioning (%d subjects)", call.from_user.id, len(todo))
    await state.clear()
    await show(
        call,
        f"🏗 بدأ إنشاء الغروبات ({len(todo)}). سأرسل النتيجة عند الانتهاء.",
        markup([[btn("🔙 الكادر والغروبات", AdmCB(a="staff"))]]),
    )


@manage_router.message(StateFilter(Invite.name))
async def invite_text_expected(message: Message) -> None:
    await message.answer("⚠️ أرسل الاسم نصاً. /cancel للإلغاء")
