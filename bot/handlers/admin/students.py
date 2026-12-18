"""إدارة الطلاب: بحث، بطاقة الطالب، تغيير السنة، حظر، حذف، مراسلة، تصدير."""

from __future__ import annotations

import csv
import html
import io
import logging
import math
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, ReqCB, StuCB
from bot.context import AppContext
from bot.db.models import (
    APPROVED,
    BANNED,
    PENDING,
    REJECTED,
    DownloadLog,
    Favorite,
    User,
)
from bot.handlers.admin.states import AdminStates
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, pagination_row, short
from bot.services import feed, groups
from bot.utils.arabic import normalize, to_ascii_digits
from bot.utils.tg import user_link

audit = logging.getLogger("audit")
router = Router(name="admin_students")

STATUS_CODES = {1: PENDING, 2: APPROVED, 3: REJECTED, 4: BANNED}
PAGE = 15


def _menu():
    return (
        "👥 <b>إدارة الطلاب</b>",
        markup(
            [
                [btn("🔎 بحث عن طالب", StuCB(a="search"))],
                [btn("✅ المقبولون", StuCB(a="list", v=2)), btn("⏳ المعلقون", StuCB(a="list", v=1))],
                [btn("🚫 المحظورون", StuCB(a="list", v=4)), btn("❌ المرفوضون", StuCB(a="list", v=3))],
                [btn("📋 تصدير CSV", StuCB(a="csv"))],
                [btn("🔙 لوحة الإدارة", AdmCB(a="home"))],
            ]
        ),
    )


@router.callback_query(AdmCB.filter(F.a == "students"))
async def students_menu(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await show(call, *_menu())


def _user_button(u: User):
    label = f"{texts.STATUS_LABELS.get(u.status, '')[:1]} {short(u.full_name or str(u.tg_id), 28)} • {u.university_id or '-'}"
    return [btn(label, StuCB(a="card", uid=u.tg_id))]


@router.callback_query(StuCB.filter(F.a == "list"))
async def students_list(call: CallbackQuery, callback_data: StuCB, session: AsyncSession) -> None:
    status = STATUS_CODES.get(callback_data.v, APPROVED)
    total = await session.scalar(select(func.count()).where(User.status == status)) or 0
    pages = max(1, math.ceil(total / PAGE))
    page = min(callback_data.p, pages - 1)
    users = (
        await session.scalars(
            select(User).where(User.status == status).order_by(User.full_name).offset(page * PAGE).limit(PAGE)
        )
    ).all()
    rows = [_user_button(u) for u in users]
    rows.append(pagination_row(page, pages, lambda p: StuCB(a="list", v=callback_data.v, p=p)))
    rows.append([btn("🔙 رجوع", AdmCB(a="students"))])
    await show(call, f"{texts.STATUS_LABELS[status]} — العدد: {total}", markup(rows))


@router.callback_query(StuCB.filter(F.a == "search"))
async def search_prompt(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminStates.student_search)
    await call.message.answer("🔎 أرسل اسم الطالب أو رقمه الجامعي أو رقم حسابه (id):\n/cancel للإلغاء")
    await call.answer()


@router.message(AdminStates.student_search, F.text)
async def search_students(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await state.clear()
    q = to_ascii_digits(message.text.strip())
    users = list((await session.scalars(select(User))).all())
    if q.isdigit():
        found = [u for u in users if str(u.tg_id) == q or (u.university_id or "").startswith(q)]
    else:
        nq = normalize(q)
        found = [u for u in users if nq in normalize(u.full_name)] + [
            u for u in users if u.username and u.username.lower() == q.lstrip("@").lower()
        ]
    found = list({u.tg_id: u for u in found}.values())[:20]
    if not found:
        await message.answer("😕 لا يوجد طالب مطابق.", reply_markup=markup([[btn("🔙 رجوع", AdmCB(a="students"))]]))
        return
    rows = [_user_button(u) for u in found]
    rows.append([btn("🔙 رجوع", AdmCB(a="students"))])
    await message.answer(f"🔎 النتائج ({len(found)}):", reply_markup=markup(rows))


async def _card(session: AsyncSession, user: User):
    downloads = await session.scalar(
        select(func.count()).select_from(DownloadLog).where(DownloadLog.user_id == user.tg_id)
    )
    fmt =lambda d: d.strftime("%Y-%m-%d") if isinstance(d, datetime) else "—"
    text = (
        "🪪 <b>بطاقة الطالب</b>\n\n"
        f"👤 {html.escape(user.full_name)}\n"
        f"🎫 الرقم الجامعي: <code>{html.escape(user.university_id or '-')}</code>\n"
        f"🎓 {texts.year_label(user.year)}\n"
        f"📌 الحالة: {texts.STATUS_LABELS.get(user.status, user.status)}"
        + (f" ({html.escape(user.reject_reason)})" if user.reject_reason else "")
        + "\n"
        f"💬 الحساب: {user_link(user.tg_id, user.full_name, user.username)}\n"
        f"📅 التسجيل: {fmt(user.requested_at or user.created_at)} • آخر نشاط: {fmt(user.last_active)}\n"
        f"📥 التحميلات: {downloads or 0}"
        + ("\n👮 مشرف" if user.is_admin else "")
    )
    uid = user.tg_id
    rows = []
    if user.status == PENDING:
        rows.append([btn("✅ قبول", ReqCB(a="ok", uid=uid)), btn("❌ رفض", ReqCB(a="no", uid=uid))])
    rows.append([btn("🎓 تغيير السنة", StuCB(a="year", uid=uid))])
    rows.append(
        [
            btn("✅ فك الحظر" if user.status == BANNED else "🚫 حظر", StuCB(a="ban", uid=uid)),
            btn("✉️ مراسلة", StuCB(a="msg", uid=uid)),
        ]
    )
    if user.status in (REJECTED,):
        rows.append([btn("✅ قبول الآن", StuCB(a="approve", uid=uid))])
    rows.append([btn("🗑 حذف الحساب", StuCB(a="del", uid=uid))])
    rows.append([btn("🔙 رجوع", AdmCB(a="students"))])
    return text, markup(rows)


@router.callback_query(StuCB.filter(F.a == "card"))
async def student_card(call: CallbackQuery, callback_data: StuCB, session: AsyncSession) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None:
        await call.answer("⚠️ غير موجود.", show_alert=True)
        return
    await show(call, *await _card(session, user))


@router.callback_query(StuCB.filter(F.a == "year"))
async def student_year_menu(call: CallbackQuery, callback_data: StuCB) -> None:
    uid = callback_data.uid
    buttons = [btn(name, StuCB(a="sety", uid=uid, v=y)) for y, name in texts.YEAR_NAMES.items()]
    rows = chunk(buttons, 2) + [[btn("🔙 رجوع", StuCB(a="card", uid=uid))]]
    await show(call, "🎓 اختر السنة الجديدة:", markup(rows))


@router.callback_query(StuCB.filter(F.a == "sety"))
async def student_set_year(call: CallbackQuery, callback_data: StuCB, session: AsyncSession) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None:
        await call.answer()
        return
    user.year = callback_data.v
    await session.commit()
    audit.info("admin %s set year of %s to %s", call.from_user.id, user.tg_id, callback_data.v)
    await call.answer("✅ تم تغيير السنة")
    await show(call, *await _card(session, user))


@router.callback_query(StuCB.filter(F.a == "ban"))
async def student_ban(
    call: CallbackQuery, callback_data: StuCB, session: AsyncSession, bot: Bot, ctx: AppContext
) -> None:
    user = await session.get(User, callback_data.uid)
    if user is None:
        await call.answer()
        return
    if user.tg_id == call.from_user.id:
        await call.answer("لا يمكنك حظر نفسك 🙂", show_alert=True)
        return
    if user.status == BANNED:
        user.status = APPROVED
        note = "✅ تم فك الحظر"
    else:
        user.status = BANNED
        user.is_admin = False
        note = "🚫 تم الحظر"
    await session.commit()
    if user.status == BANNED:
        await groups.kick_everywhere(bot, session, user.tg_id)
        await feed.remove(bot, ctx, user.tg_id)
    audit.info("admin %s: user %s is now %s", call.from_user.id, user.tg_id, user.status)
    await call.answer(note)
    await show(call, *await _card(session, user))


@router.callback_query(StuCB.filter(F.a == "approve"))
async def student_approve(call: CallbackQuery, callback_data: StuCB, session: AsyncSession, bot: Bot, ctx) -> None:
    from bot.services.approval import approve_user

    user = await session.get(User, callback_data.uid)
    if user is None:
        await call.answer()
        return
    await approve_user(bot, user, call.from_user.id, ctx)
    await session.commit()
    await call.answer("✅ تم القبول")
    await show(call, *await _card(session, user))


@router.callback_query(StuCB.filter(F.a == "del"))
async def student_delete_confirm(call: CallbackQuery, callback_data: StuCB) -> None:
    uid = callback_data.uid
    await show(
        call,
        "⚠️ حذف الحساب نهائياً؟ سيحتاج الطالب لتقديم طلب جديد.",
        markup([[btn("🗑 نعم احذف", StuCB(a="delyes", uid=uid)), btn("❌ لا", StuCB(a="card", uid=uid))]]),
    )


@router.callback_query(StuCB.filter(F.a == "delyes"))
async def student_delete(
    call: CallbackQuery, callback_data: StuCB, session: AsyncSession, bot: Bot, ctx: AppContext
) -> None:
    if callback_data.uid == call.from_user.id:
        await call.answer("لا يمكنك حذف نفسك 🙂", show_alert=True)
        return
    await groups.kick_everywhere(bot, session, callback_data.uid)
    await feed.remove(bot, ctx, callback_data.uid)
    await session.execute(delete(Favorite).where(Favorite.user_id == callback_data.uid))
    await session.execute(delete(User).where(User.tg_id == callback_data.uid))
    await session.commit()
    audit.info("admin %s deleted user %s", call.from_user.id, callback_data.uid)
    await call.answer("🗑 تم الحذف")
    await show(call, *_menu())


@router.callback_query(StuCB.filter(F.a == "msg"))
async def student_message_prompt(call: CallbackQuery, callback_data: StuCB, state: FSMContext) -> None:
    await state.set_state(AdminStates.student_message)
    await state.update_data(uid=callback_data.uid)
    await call.message.answer("✉️ أرسل الرسالة (نص/صورة/ملف) لتصل للطالب:\n/cancel للإلغاء")
    await call.answer()


@router.message(AdminStates.student_message)
async def student_message_send(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.text and message.text.startswith("/cancel"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    await state.clear()
    try:
        await bot.send_message(data["uid"], "📩 <b>رسالة من الإدارة:</b>")
        await message.copy_to(data["uid"])
        await message.answer("✅ تم الإرسال.")
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.answer("⚠️ تعذر الإرسال (ربما حظر الطالب البوت).")


@router.callback_query(StuCB.filter(F.a == "csv"))
async def students_csv(call: CallbackQuery, session: AsyncSession) -> None:
    users = (await session.scalars(select(User).order_by(User.status, User.year, User.full_name))).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["الاسم", "الرقم الجامعي", "السنة", "الحالة", "المعرف", "id", "تاريخ الطلب", "آخر نشاط"])
    for u in users:
        writer.writerow(
            [
                u.full_name,
                u.university_id or "",
                texts.year_label(u.year),
                texts.STATUS_LABELS.get(u.status, u.status),
                f"@{u.username}" if u.username else "",
                u.tg_id,
                u.requested_at.strftime("%Y-%m-%d %H:%M") if u.requested_at else "",
                u.last_active.strftime("%Y-%m-%d %H:%M") if u.last_active else "",
            ]
        )
    data = buf.getvalue().encode("utf-8-sig")  # BOM ليظهر العربي صحيحاً في Excel
    await call.message.answer_document(
        BufferedInputFile(data, filename=f"students-{datetime.now():%Y%m%d}.csv"),
        caption=f"📋 {len(users)} طالب",
    )
    await call.answer()
