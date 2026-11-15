"""مساهمات الطلاب: رفع ملف لمادة، وتصفح المساهمات المنشورة."""

from __future__ import annotations

import html
import logging
import math
from pathlib import PurePath

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import CtbCB, SubjCB
from bot.context import AppContext
from bot.db.models import APPROVED, PENDING, Contribution, Subject, User
from bot.filters import IsApproved
from bot.handlers.common import show
from bot.keyboards import btn, file_icon, markup, pagination_row, short
from bot.services import contributions as ctb
from bot.utils import pdfscan

log = logging.getLogger("audit")

router = Router(name="contributions")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
router.callback_query.filter(IsApproved())

PAGE_SIZE = 10

_REEXPORT = "صدّره من جديد كـ PDF عادي (Save as PDF أو Print ← Microsoft Print to PDF) ثم أرسله."
SCAN_REJECTIONS = {
    pdfscan.ACTIVE_CONTENT: (
        "⚠️ الملف فيه <b>محتوى تفاعلي</b> (سكربتات أو ملفات مضمّنة أو أوامر تلقائية) ولا نقبله لأسباب أمنية.\n"
        + _REEXPORT
    ),
    pdfscan.ENCRYPTED: "⚠️ الملف <b>محمي بكلمة سر</b>. أزل الحماية أو " + _REEXPORT,
    pdfscan.NOT_PDF: "⚠️ هذا الملف ليس PDF حقيقياً. أرسل ملف PDF، أو /cancel",
    pdfscan.TOO_MANY_PAGES: f"⚠️ الملف أكثر من {pdfscan.MAX_PAGES} صفحة. قسّمه إلى ملفات أصغر.",
    pdfscan.CORRUPT: "⚠️ تعذرت قراءة الملف (قد يكون تالفاً). " + _REEXPORT,
    pdfscan.TIMEOUT: "⚠️ استغرق فحص الملف وقتاً طويلاً. " + _REEXPORT,
    pdfscan.ERROR: "⚠️ تعذر فحص الملف حالياً. حاول مرة أخرى بعد قليل، أو /cancel",
}


class Contrib(StatesGroup):
    file = State()
    title = State()
    confirm = State()


# ---------- الرفع ----------


@router.callback_query(CtbCB.filter(F.a == "new"))
async def contrib_start(
    call: CallbackQuery, callback_data: CtbCB, state: FSMContext, session: AsyncSession, ctx: AppContext,
    is_admin: bool,
) -> None:
    if not ctx.settings.get_bool("contributions_open"):
        await call.answer("⚠️ استقبال المساهمات متوقف حالياً.", show_alert=True)
        return
    subject = await views.subject_accessible(session, callback_data.sid, is_admin)
    if subject is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    if await ctb.pending_count(session, call.from_user.id) >= ctb.MAX_PENDING_PER_USER:
        await call.answer(
            f"⏳ لديك {ctb.MAX_PENDING_PER_USER} مساهمات قيد المراجعة. انتظر مراجعتها أولاً.", show_alert=True
        )
        return
    await state.set_state(Contrib.file)
    await state.update_data(sid=subject.id)
    await call.message.answer(
        f"📤 <b>مساهمة في «{html.escape(subject.title)}»</b>\n\n"
        f"أرسل الملف <b>بصيغة PDF</b> فقط، وحجمه أقل من {ctb.MAX_SIZE_MB}MB.\n"
        "سيظهر للطلاب بعد موافقة الإدارة.\n\n/cancel للإلغاء"
    )
    await call.answer()


@router.message(Contrib.file, F.document)
async def contrib_file(message: Message, state: FSMContext, bot: Bot) -> None:
    doc = message.document
    name = doc.file_name or "file"
    if not ctb.is_allowed_file(name, doc.mime_type):
        await message.answer("⚠️ نقبل ملفات <b>PDF</b> فقط. حوّل الملف إلى PDF وأرسله، أو /cancel")
        return
    if not doc.file_size or doc.file_size >= ctb.MAX_SIZE:
        await message.answer(f"⚠️ حجم الملف يجب أن يكون أقل من {ctb.MAX_SIZE_MB}MB. أرسل ملفاً أصغر أو /cancel")
        return
    checking = await message.answer("🛡 جارٍ فحص الملف…")
    scan = await ctb.inspect_pdf(bot, doc.file_id)
    try:
        await bot.delete_message(checking.chat.id, checking.message_id)
    except TelegramBadRequest:
        pass
    if not scan.ok:
        log.info("contribution file rejected for %s: %s %s", message.from_user.id, scan.reason, scan.detail)
        await message.answer(SCAN_REJECTIONS.get(scan.reason, SCAN_REJECTIONS[pdfscan.ERROR]))
        return
    await state.update_data(
        file_id=doc.file_id, file_name=name[:256], mime=(doc.mime_type or "")[:128], size=doc.file_size,
        pages=scan.pages, links=scan.links,
    )
    await state.set_state(Contrib.title)
    await message.answer(
        "✏️ اكتب <b>عنواناً قصيراً</b> للملف (مثال: ملخص المحاضرة 3)\n"
        "أو أرسل <code>-</code> لاستخدام اسم الملف."
    )


@router.message(Contrib.file)
async def contrib_file_expected(message: Message) -> None:
    await message.answer("📎 أرسل ملف PDF كمستند (Document)، أو /cancel للإلغاء.")


@router.message(Contrib.title, F.text)
async def contrib_title(message: Message, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    raw = " ".join(message.text.split())
    title = PurePath(data["file_name"]).stem if raw == "-" else raw
    if not title or len(title) > 100:
        await message.answer("⚠️ العنوان يجب أن يكون بين 1 و100 حرف.")
        return
    await state.update_data(title=title)
    await state.set_state(Contrib.confirm)
    subject = await session.get(Subject, data["sid"])
    kb = markup(
        [
            [btn("✅ إرسال باسمي", CtbCB(a="send", v=1)), btn("🕶 إرسال بدون اسم", CtbCB(a="send", v=0))],
            [btn("❌ إلغاء", CtbCB(a="cancel"))],
        ]
    )
    await message.answer(
        "📋 <b>راجع مساهمتك</b>\n\n"
        f"📄 {html.escape(title)}\n"
        f"📎 {html.escape(data['file_name'])}\n"
        f"📚 {html.escape(subject.title) if subject else ''}\n\n"
        "هل تريد أن يظهر اسمك للطلاب؟ (الإدارة ترى اسمك دائماً)",
        reply_markup=kb,
    )


@router.message(Contrib.title)
async def contrib_title_expected(message: Message) -> None:
    await message.answer("✏️ اكتب العنوان نصاً، أو /cancel للإلغاء.")


@router.callback_query(Contrib.confirm, CtbCB.filter(F.a == "send"))
async def contrib_send(
    call: CallbackQuery, callback_data: CtbCB, state: FSMContext, session: AsyncSession, ctx: AppContext,
    bot: Bot, db_user: User | None,
) -> None:
    data = await state.get_data()
    await state.clear()
    if await ctb.pending_count(session, call.from_user.id) >= ctb.MAX_PENDING_PER_USER:
        await call.answer("⏳ لديك مساهمات كثيرة قيد المراجعة.", show_alert=True)
        return
    c = Contribution(
        user_id=call.from_user.id,
        subject_id=data["sid"],
        title=data["title"],
        file_name=data["file_name"],
        tg_file_id=data["file_id"],
        mime=data["mime"],
        size=data["size"],
        show_name=bool(callback_data.v),
        status=PENDING,
    )
    session.add(c)
    await session.commit()
    log.info("contribution %s from %s for subject %s", c.id, c.user_id, c.subject_id)
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer("✅ <b>وصلت مساهمتك!</b> ستظهر للطلاب بعد مراجعة الإدارة، وسنخبرك بالنتيجة. شكراً لك 🙏")
    await call.answer()
    subject = await session.get(Subject, c.subject_id)
    user = db_user or await session.get(User, c.user_id)
    await ctb.send_for_review(bot, ctx, c, subject, user, pages=data.get("pages"), links=data.get("links"))


@router.callback_query(CtbCB.filter(F.a == "cancel"))
async def contrib_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(texts.CANCELLED)
    await call.answer()


@router.callback_query(CtbCB.filter(F.a == "send"))
async def contrib_send_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة، ابدأ من جديد من صفحة المادة.", show_alert=True)


# ---------- التصفح ----------


async def contributions_view(session: AsyncSession, subject_id: int, page: int, is_admin: bool):
    subject = await views.subject_accessible(session, subject_id, is_admin)
    if subject is None:
        return texts.SUBJECT_UNAVAILABLE, markup([])
    items = list(
        (
            await session.scalars(
                select(Contribution)
                .where(Contribution.subject_id == subject_id, Contribution.status == APPROVED)
                .order_by(Contribution.approved_at.desc(), Contribution.id.desc())
            )
        ).all()
    )
    pages = max(1, math.ceil(len(items) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    rows = [
        [btn(f"{file_icon(c.file_name, c.mime)} {short(c.title, 40)}", CtbCB(a="get", id=c.id))]
        for c in items[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    ]
    rows.append(pagination_row(page, pages, lambda p: CtbCB(a="list", sid=subject_id, p=p)))
    rows.append([btn(texts.BTN_BACK, SubjCB(id=subject_id))])
    text = (
        f"👥 <b>مساهمات الطلاب</b>\n📚 {html.escape(subject.title)}\n\n"
        + (f"{len(items)} ملف رفعه الطلاب وراجعته الإدارة." if items else "📭 لا توجد مساهمات بعد.")
    )
    return text, markup(rows)


@router.callback_query(CtbCB.filter(F.a == "list"))
async def contrib_list(call: CallbackQuery, callback_data: CtbCB, session: AsyncSession, is_admin: bool) -> None:
    await show(call, *await contributions_view(session, callback_data.sid, callback_data.p, is_admin))


@router.callback_query(CtbCB.filter(F.a == "get"))
async def contrib_get(
    call: CallbackQuery, callback_data: CtbCB, session: AsyncSession, ctx: AppContext, bot: Bot, is_admin: bool
) -> None:
    c = await session.get(Contribution, callback_data.id)
    subject = await views.subject_accessible(session, c.subject_id, is_admin) if c else None
    if c is None or subject is None or (c.status != APPROVED and not is_admin):
        await call.answer(texts.FILE_UNAVAILABLE, show_alert=True)
        return
    # نفس الحد اليومي لملفات المحاضرات: المساهمات والمحاضرات تُحسب معاً
    if not is_admin and ctx.delivery.remaining_quota(call.from_user.id) == 0:
        await call.answer()
        await bot.send_message(
            call.from_user.id, texts.DAILY_LIMIT.format(limit=ctx.settings.get_int("daily_file_limit"))
        )
        return
    await call.answer()
    user = await session.get(User, c.user_id)
    kb = markup([[btn("🗑 حذف المساهمة", CtbCB(a="del", id=c.id))]]) if is_admin else None
    await bot.send_document(
        call.from_user.id,
        c.tg_file_id,
        caption=ctb.student_caption(c, subject, user),
        reply_markup=kb,
        protect_content=ctx.settings.get_bool("protect_content"),
    )
    # يُكتب مع دفعة التحميلات بالخلفية (يزيد العداد ويُحسب بالحد اليومي)
    ctx.activity.record_contribution_download(call.from_user.id, c.id)
