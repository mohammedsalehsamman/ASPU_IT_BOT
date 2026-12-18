"""أدوات الكادر (دكتور/معيد): رفع المحتوى، إعلان للمادة، إلغاء محاضرة، وتواصل الطلاب معهم."""

from __future__ import annotations

import html
import logging
import math

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import AsgCB, SubjCB, TchCB
from bot.context import AppContext
from bot.db.models import (
    APPROVED,
    CourseMaterial,
    Staff,
    Subject,
    User,
)
from bot.filters import IsApproved, IsTeacher, RelayReply
from bot.handlers.common import show
from bot.keyboards import btn, file_icon, markup, pagination_row, short
from bot.services import roles, teaching

log = logging.getLogger("audit")

PAGE_SIZE = 12
MAX_TITLE = 120
MAX_TEXT = 1000

router = Router(name="staff")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsTeacher())
router.callback_query.filter(IsTeacher())

student_router = Router(name="teaching_student")
student_router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
student_router.callback_query.filter(IsApproved())


class Upload(StatesGroup):
    file = State()
    pick = State()  # ملف أُرسل مباشرة: بانتظار اختيار المادة
    title = State()


class Announce(StatesGroup):
    text = State()


class Contact(StatesGroup):
    text = State()


async def _own_subject(session: AsyncSession, staff: Staff, subject_id: int) -> Subject | None:
    """المادة إن كانت معيّنة لهذا الكادر فعلاً. الأزرار قابلة للتزوير فنتحقق في الخادم دائماً."""
    if not await roles.is_subject_staff(session, staff.tg_id, subject_id):
        return None
    subject = await session.get(Subject, subject_id)
    return subject if subject is not None and not subject.removed else None


# ---------- لوحة الكادر ----------


NO_SUBJECTS = "📭 لم تُعيَّن لك مواد بعد. ستظهر هنا فور تعيينها من الإدارة."


async def own_subjects(session: AsyncSession, staff: Staff) -> list[Subject]:
    """المواد المعيّنة لهذا الكادر (غير المحذوفة)، مرتبة حسب السنة والرمز."""
    ids = await roles.staff_subject_ids(session, staff.tg_id)
    if not ids:
        return []
    rows = await session.scalars(
        select(Subject).where(Subject.id.in_(ids), Subject.removed.is_(False)).order_by(Subject.year, Subject.code)
    )
    return list(rows.all())


def _contact_rows(prefs, back: int) -> list:
    return [
        [btn(f"📨 التواصل: {teaching.MODE_LABELS[prefs.contact_mode]}", TchCB(a="mode", p=back))],
        [btn("🔔 استقبال رسائل الطلاب: " + ("مفتوح" if prefs.accepting else "متوقف"), TchCB(a="acc", p=back))],
    ]


async def _panel_view(session: AsyncSession, staff: Staff):
    subjects = await own_subjects(session, staff)
    prefs = await teaching.get_prefs(session, staff.tg_id)
    text = (
        f"🎓 <b>لوحة الكادر</b>\n👤 {html.escape(staff.official_name)} ✅\n\n"
        + ("اختر المادة 👇" if subjects else NO_SUBJECTS)
    )
    rows = [[btn(short(s.title), TchCB(a="sj", sid=s.id))] for s in subjects]
    rows += _contact_rows(prefs, back=0)
    return text, markup(rows)


async def contact_view(session: AsyncSession, staff: Staff):
    prefs = await teaching.get_prefs(session, staff.tg_id)
    text = (
        "⚙️ <b>إعدادات التواصل مع الطلاب</b>\n\n"
        "📨 <b>طريقة التواصل:</b> عبر البوت (حسابك مخفي وترد بـ Reply)، أو مباشرة على حسابك، أو الاثنان.\n"
        "🔔 <b>الاستقبال:</b> أوقفه مؤقتاً إذا لم تعد تريد رسائل جديدة.\n\n"
        "اضغط على الزر لتغييره 👇"
    )
    return text, markup(_contact_rows(prefs, back=1))


async def _after_toggle(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff) -> None:
    view = contact_view if callback_data.p == 1 else _panel_view
    await show(call, *await view(session, staff))


@router.message(Command("staff"))
async def cmd_staff(message: Message, session: AsyncSession, staff: Staff, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _panel_view(session, staff)
    await message.answer(text, reply_markup=kb)


@router.callback_query(TchCB.filter(F.a == "home"))
async def panel_home(call: CallbackQuery, session: AsyncSession, staff: Staff, state: FSMContext) -> None:
    await state.clear()
    await show(call, *await _panel_view(session, staff))


@router.callback_query(TchCB.filter(F.a == "mode"))
async def toggle_mode(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff) -> None:
    prefs = await teaching.get_prefs(session, staff.tg_id)
    prefs.contact_mode = teaching.next_mode(prefs.contact_mode)
    if prefs.contact_mode != "relay" and not call.from_user.username:
        await call.answer("⚠️ ليس لحسابك username، لذلك سيتواصل الطلاب عبر البوت فقط.", show_alert=True)
    await session.commit()
    await _after_toggle(call, callback_data, session, staff)


@router.callback_query(TchCB.filter(F.a == "acc"))
async def toggle_accepting(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff) -> None:
    prefs = await teaching.get_prefs(session, staff.tg_id)
    prefs.accepting = not prefs.accepting
    await session.commit()
    await _after_toggle(call, callback_data, session, staff)


@router.callback_query(TchCB.filter(F.a == "sj"))
async def subject_page(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff, state: FSMContext
) -> None:
    await state.clear()
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    sid = subject.id
    rows = [
        [btn("📤 رفع محتوى", TchCB(a="up", sid=sid))],
        [btn("📢 إعلان للطلاب", TchCB(a="ann", sid=sid)), btn("⛔ إلغاء/تأجيل محاضرة", TchCB(a="cx", sid=sid))],
        [btn("📝 وظيفة جديدة", AsgCB(a="hw", sid=sid)), btn("📥 التسليمات", AsgCB(a="tl", sid=sid))],
        [btn("🗂 محتواي (حذف)", TchCB(a="mats", sid=sid))],
        [btn(texts.BTN_BACK, TchCB(a="home"))],
    ]
    count = len(await teaching.subscribers(session, sid, only_notifiable=False))
    await show(call, f"📚 <b>{html.escape(subject.title)}</b>\n👥 مشتركو المادة في «موادي»: {count}", markup(rows))


# ---------- رفع محتوى ----------


@router.callback_query(TchCB.filter(F.a == "up"))
async def upload_start(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff, state: FSMContext
) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    await call.message.answer(await begin_upload(state, subject))
    await call.answer()


async def begin_upload(state: FSMContext, subject: Subject) -> str:
    await state.set_state(Upload.file)
    await state.update_data(sid=subject.id)
    return f"📤 أرسل الملف الآن كمستند (File) لمادة <b>{html.escape(subject.title)}</b>.\n/cancel للإلغاء"


def _title_prompt(subject: Subject) -> str:
    return (
        f"📚 <b>{html.escape(subject.title)}</b>\n"
        "✍️ أرسل <b>عنواناً</b> للملف (أو <code>-</code> لاستخدام اسمه).\n/cancel للإلغاء"
    )


@router.message(StateFilter(None), F.document)
async def upload_direct(message: Message, session: AsyncSession, staff: Staff, state: FSMContext) -> None:
    """الدكتور يرسل ملفاً مباشرة بلا أزرار: نسأله عن المادة (أو نتخطى السؤال إن كانت مادة واحدة)."""
    doc = message.document
    if teaching.is_blocked_file(doc.file_name):
        await message.answer("🚫 هذا النوع من الملفات غير مسموح. أرسل PDF أو عرضاً أو مستنداً.")
        return
    subjects = await own_subjects(session, staff)
    if not subjects:
        await message.answer(NO_SUBJECTS)
        return
    await state.update_data(
        file_id=doc.file_id, file_name=doc.file_name or "", mime=doc.mime_type or "", size=doc.file_size
    )
    if len(subjects) == 1:
        await state.update_data(sid=subjects[0].id)
        await state.set_state(Upload.title)
        await message.answer(_title_prompt(subjects[0]))
        return
    await state.set_state(Upload.pick)
    rows = [[btn(short(s.title), TchCB(a="upf", sid=s.id))] for s in subjects]
    rows.append([btn(texts.BTN_CANCEL, TchCB(a="cancel"))])
    await message.answer("📚 لأي مادة هذا الملف؟", reply_markup=markup(rows))


@router.callback_query(TchCB.filter(F.a == "upf"), StateFilter(Upload.pick))
async def upload_pick(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff, state: FSMContext
) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    await state.update_data(sid=subject.id)
    await state.set_state(Upload.title)
    await show(call, _title_prompt(subject))


@router.callback_query(TchCB.filter(F.a == "upf"))
async def upload_pick_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة، أرسل الملف من جديد.", show_alert=True)


@router.message(Upload.pick)
async def upload_pick_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("👆 اختر المادة من الأزرار، أو /cancel للإلغاء.")


@router.message(Upload.file, F.document)
async def upload_file(message: Message, state: FSMContext) -> None:
    doc = message.document
    if teaching.is_blocked_file(doc.file_name):
        await message.answer("🚫 هذا النوع من الملفات غير مسموح. أرسل PDF أو عرضاً أو مستنداً.")
        return
    await state.update_data(
        file_id=doc.file_id, file_name=doc.file_name or "", mime=doc.mime_type or "", size=doc.file_size
    )
    await state.set_state(Upload.title)
    await message.answer("✍️ أرسل <b>عنواناً</b> للملف (أو <code>-</code> لاستخدام اسمه).")


@router.message(Upload.file)
async def upload_file_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("📎 أرسل الملف كمستند (File)، أو /cancel للإلغاء.")


@router.message(Upload.title, F.text)
async def upload_title(
    message: Message, state: FSMContext, session: AsyncSession, staff: Staff, ctx: AppContext, bot: Bot
) -> None:
    raw = " ".join(message.text.split())
    if raw.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    data = await state.get_data()
    subject = await _own_subject(session, staff, data.get("sid", 0))
    if subject is None:
        await state.clear()
        await message.answer("⚠️ لم تعد هذه المادة معيّنة لك.")
        return
    name = data.get("file_name", "")
    title = (name.rsplit(".", 1)[0] if raw == "-" else raw)[:MAX_TITLE] or "ملف"
    material = CourseMaterial(
        subject_id=subject.id, uploader_id=staff.tg_id, title=title, file_name=name,
        tg_file_id=data["file_id"], mime=data.get("mime", ""), size=data.get("size"),
    )
    session.add(material)
    await session.commit()
    await state.clear()
    log.info("staff %s uploaded material %s to subject %s", staff.tg_id, material.id, subject.id)
    await message.answer(
        f"✅ نُشر «{html.escape(title)}» في مادة {html.escape(subject.title)}، وسيصل إشعار للمشتركين وفي مجموعة المادة."
    )
    ctx.spawn(teaching.notify_material(bot, ctx, material, subject, staff))


@router.message(Upload.title)
async def upload_title_expected(message: Message) -> None:
    await message.answer("✏️ أرسل العنوان نصاً، أو /cancel للإلغاء.")


# ---------- إعلان وإلغاء محاضرة ----------


@router.callback_query(TchCB.filter(F.a.in_({"ann", "cx", "cxt"})))
async def announce_start(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff, state: FSMContext,
    ctx: AppContext,
) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    text, kb = await begin_announce(state, session, ctx, subject, callback_data.a)
    if kb is not None:
        await show(call, text, kb)
        return
    await call.message.answer(text)
    await call.answer()


async def begin_announce(
    state: FSMContext, session: AsyncSession, ctx: AppContext, subject: Subject, action: str
) -> tuple[str, InlineKeyboardMarkup | None]:
    """ann: إعلان • cx: إلغاء/نقل (يختار موعداً من البرنامج إن وُجد) • cxt: إلغاء نصي."""
    if action == "cx":
        # للمادة برنامج أسبوعي: يختار الدكتور الموعد فيُسجَّل في برنامج الطلاب ويُعلن
        from bot.handlers.timetable import occurrence_picker

        picker = await occurrence_picker(session, ctx, subject)
        if picker is not None:
            await state.clear()
            return picker
    kind = "cancel" if action in ("cx", "cxt") else "ann"
    await state.set_state(Announce.text)
    await state.update_data(sid=subject.id, kind=kind)
    hint = (
        "اكتب تفاصيل الإلغاء أو التأجيل (المحاضرة، الموعد الجديد إن وُجد)."
        if kind == "cancel" else "اكتب نص الإعلان."
    )
    return f"{hint}\n📚 {html.escape(subject.title)}\n\n/cancel للإلغاء", None


@router.message(Announce.text, F.text)
async def announce_preview(message: Message, state: FSMContext) -> None:
    body = message.text.strip()
    if body.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(body) > MAX_TEXT:
        await message.answer(f"⚠️ النص طويل جداً (الحد {MAX_TEXT} حرفاً).")
        return
    data = await state.get_data()
    await state.update_data(body=body)
    await message.answer(
        f"{teaching.KIND_HEADERS[data['kind']]}\n\n{html.escape(body)}\n\nإرسال للمشتركين وفي مجموعة المادة؟",
        reply_markup=markup([[btn("✅ إرسال", TchCB(a="annok")), btn("❌ إلغاء", TchCB(a="cancel"))]]),
    )


@router.message(Announce.text)
async def announce_text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب نصاً، أو /cancel للإلغاء.")


@router.callback_query(TchCB.filter(F.a == "cancel"))
async def announce_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(texts.CANCELLED)
    await call.answer()


@router.callback_query(TchCB.filter(F.a == "annok"), StateFilter(Announce.text))
async def announce_send(
    call: CallbackQuery, session: AsyncSession, staff: Staff, state: FSMContext, ctx: AppContext, bot: Bot
) -> None:
    data = await state.get_data()
    await state.clear()
    subject = await _own_subject(session, staff, data.get("sid", 0))
    if subject is None or not data.get("body"):
        await call.answer("انتهت صلاحية هذه الخطوة.", show_alert=True)
        return
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer("✅ جارٍ الإرسال للمشتركين...")
    await call.answer()
    ctx.spawn(teaching.announce(bot, ctx, subject, staff, data["kind"], data["body"]))


@router.callback_query(TchCB.filter(F.a == "annok"))
async def announce_send_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة، ابدأ من جديد.", show_alert=True)


# ---------- إدارة المحتوى المرفوع ----------


@router.callback_query(TchCB.filter(F.a == "mats"))
async def my_materials(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    items = (await session.scalars(
        select(CourseMaterial).where(CourseMaterial.subject_id == subject.id)
        .order_by(CourseMaterial.id.desc()).limit(20)
    )).all()
    rows = [[btn(f"🗑 {short(m.title, 40)}", TchCB(a="del", id=m.id, sid=subject.id))] for m in items]
    rows.append([btn(texts.BTN_BACK, TchCB(a="sj", sid=subject.id))])
    await show(call, "🗂 اضغط على الملف لحذفه من المادة:" if items else "📭 لا محتوى مرفوعاً.", markup(rows))


@router.callback_query(TchCB.filter(F.a == "del"))
async def delete_material(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, staff: Staff) -> None:
    material = await session.get(CourseMaterial, callback_data.id)
    if material is None or await _own_subject(session, staff, material.subject_id) is None:
        await call.answer("⚠️ غير متاح.", show_alert=True)
        return
    await session.delete(material)
    await session.commit()
    log.info("staff %s deleted material %s", staff.tg_id, callback_data.id)
    await call.answer("🗑 حُذف")
    callback_data = TchCB(a="mats", sid=material.subject_id)
    await my_materials(call, callback_data, session, staff)


# ======================== جهة الطالب ========================


async def materials_view(session: AsyncSession, subject_id: int, page: int, is_admin: bool):
    subject = await views.subject_accessible(session, subject_id, is_admin)
    if subject is None:
        return texts.SUBJECT_UNAVAILABLE, markup([])
    items = (await session.scalars(
        select(CourseMaterial).where(CourseMaterial.subject_id == subject_id).order_by(CourseMaterial.id.desc())
    )).all()
    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    rows = [
        [btn(f"{file_icon(m.file_name, m.mime)} {short(m.title, 40)}", TchCB(a="get", id=m.id))]
        for m in items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    ]
    rows.append(pagination_row(page, pages, lambda p: TchCB(a="list", sid=subject_id, p=p)))
    rows.append([btn(texts.BTN_BACK, SubjCB(id=subject_id))])
    text = f"📢 <b>من الدكتور</b>\n📚 {html.escape(subject.title)}\n\n" + (
        f"{len(items)} ملف رفعه الكادر المعتمد." if items else "📭 لا يوجد محتوى بعد."
    )
    return text, markup(rows)


@student_router.callback_query(TchCB.filter(F.a == "list"))
async def materials_list(call: CallbackQuery, callback_data: TchCB, session: AsyncSession, is_admin: bool) -> None:
    await show(call, *await materials_view(session, callback_data.sid, callback_data.p, is_admin))


@student_router.callback_query(TchCB.filter(F.a == "get"))
async def material_get(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, ctx: AppContext, bot: Bot, is_admin: bool
) -> None:
    material = await session.get(CourseMaterial, callback_data.id)
    subject = await views.subject_accessible(session, material.subject_id, is_admin) if material else None
    if material is None or subject is None:
        await call.answer(texts.FILE_UNAVAILABLE, show_alert=True)
        return
    await call.answer()
    await bot.send_document(
        call.from_user.id, material.tg_file_id,
        caption=f"{html.escape(material.title)}\n📚 {html.escape(subject.title)}",
        protect_content=ctx.settings.get_bool("protect_content"),
    )
    material.downloads += 1
    await session.commit()


# ---------- مراسلة الكادر ----------


@student_router.callback_query(TchCB.filter(F.a == "msg"))
async def contact_start(
    call: CallbackQuery, callback_data: TchCB, session: AsyncSession, state: FSMContext, is_admin: bool
) -> None:
    subject = await views.subject_accessible(session, callback_data.sid, is_admin)
    row = next((r for r in await teaching.staff_for_subject(session, callback_data.sid)
                if r[0].tg_id == callback_data.id and r[0].role in teaching.TEACHING_ROLES), None) if subject else None
    if row is None:
        await call.answer("⚠️ غير متاح حالياً.", show_alert=True)
        return
    staff, prefs, _ = row
    if prefs is not None and not prefs.accepting:
        await call.answer("📴 هذا الكادر أوقف استقبال الرسائل حالياً.", show_alert=True)
        return
    if not is_admin and teaching.relay_wait(call.from_user.id, staff.tg_id):
        await call.answer("⏳ أرسلت رسالة له قبل قليل، انتظر بضع دقائق.", show_alert=True)
        return
    await state.set_state(Contact.text)
    await state.update_data(staff_id=staff.tg_id, sid=callback_data.sid)
    await call.message.answer(
        f"✉️ اكتب رسالتك إلى <b>{html.escape(staff.official_name)}</b> (نص، صورة أو ملف).\n"
        "حسابك يظهر له باسمك وسنتك. /cancel للإلغاء"
    )
    await call.answer()


@student_router.message(Contact.text)
async def contact_send(
    message: Message, state: FSMContext, session: AsyncSession, db_user: User | None, bot: Bot, is_admin: bool
) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if message.text and len(message.text) > MAX_TEXT:
        await message.answer(texts.TOO_LONG)
        return
    data = await state.get_data()
    await state.clear()
    subject = await session.get(Subject, data.get("sid", 0))
    staff = await session.get(Staff, data.get("staff_id", 0))
    if subject is None or staff is None or db_user is None:
        await message.answer("⚠️ تعذر الإرسال حالياً.")
        return
    ok = await teaching.deliver(
        bot, session, message, target=staff.tg_id,
        header=teaching.relay_header_to_staff(db_user, subject),
        subject_id=subject.id, reply_to=message.from_user.id, to_staff=False,
    )
    if ok:
        teaching.mark_relay(message.from_user.id, staff.tg_id)
        await message.answer("✅ وصلت رسالتك، سيصلك الرد هنا.")
    else:
        await message.answer("⚠️ تعذر إيصال الرسالة حالياً، حاول لاحقاً.")


@student_router.message(StateFilter(None), RelayReply())
async def relay_reply(
    message: Message, relay, session: AsyncSession, bot: Bot, db_user: User | None
) -> None:
    """رد على رسالة مراسلة: من الكادر للطالب، أو من الطالب للكادر."""
    subject = await session.get(Subject, relay.subject_id)
    if subject is None:
        await message.answer("⚠️ المادة لم تعد متاحة.")
        return
    if relay.to_staff:  # كاتب الرد طالب
        staff = await session.get(Staff, relay.reply_to_user)
        if staff is None or db_user is None:
            await message.answer("⚠️ لم يعد هذا الكادر متاحاً.")
            return
        header = teaching.relay_header_to_staff(db_user, subject)
        target = staff.tg_id
    else:  # كاتب الرد كادر
        staff = await session.get(Staff, message.from_user.id)
        student = await session.get(User, relay.reply_to_user)
        if staff is None or student is None or student.status != APPROVED:
            await message.answer("⚠️ لا يمكن الإرسال لهذا الطالب حالياً.")
            return
        header = teaching.relay_header_to_student(staff, subject)
        target = student.tg_id
    ok = await teaching.deliver(
        bot, session, message, target=target, header=header, subject_id=subject.id,
        reply_to=message.from_user.id, to_staff=not relay.to_staff,
    )
    await message.answer("✅ وصل ردك." if ok else "⚠️ تعذر الإيصال حالياً.")

