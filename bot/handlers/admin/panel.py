"""لوحة الإدارة الرئيسية، Drive، الإحصائيات، النسخ الاحتياطي، الرد على الطلاب."""

from __future__ import annotations

import html
import logging
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, DeanCB, TtCB
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    APPROVED,
    PENDING,
    DownloadLog,
    File,
    Subject,
    User,
)
from bot.filters import SupportReply
from bot.handlers.common import show
from bot.keyboards import btn, markup, short
from bot.services import feed
from bot.services.contributions import pending_count as pending_contributions_count
from bot.services.jobs import run_sync, send_backup
from bot.services.notify import safe_send
from bot.services.reports import send_weekly_report

router = Router(name="admin_panel")
audit = logging.getLogger("audit")


def contributions_toggle_button(ctx: AppContext):
    is_open = ctx.settings.get_bool("contributions_open")
    return btn(f"📤 رفع المساهمات: {'🟢 مفتوح' if is_open else '🔴 موقوف'}", AdmCB(a="ctbtoggle"))


async def panel_view(session: AsyncSession, ctx: AppContext):
    pending = await session.scalar(select(func.count()).where(User.status == PENDING)) or 0
    approved = await session.scalar(select(func.count()).where(User.status == APPROVED)) or 0
    contribs = await pending_contributions_count(session)
    text = (
        "🛠 <b>لوحة الإدارة</b>\n\n"
        f"👥 الطلاب المقبولون: {approved}\n"
        f"⏳ طلبات معلقة: {pending}\n"
        f"📤 مساهمات تنتظر المراجعة: {contribs}"
    )
    rows = [
        [btn(f"📝 الطلبات المعلقة ({pending})", AdmCB(a="requests"))],
        [btn(f"📤 المساهمات ({contribs})", AdmCB(a="contribs")), btn("📅 الامتحانات", AdmCB(a="exams"))],
        [contributions_toggle_button(ctx)],
        [btn("👥 الطلاب", AdmCB(a="students")), btn("📚 المواد", AdmCB(a="subjects"))],
        [btn("🔄 Google Drive", AdmCB(a="drive")), btn("📢 إذاعة", AdmCB(a="broadcast"))],
        [btn("📊 إحصائيات", AdmCB(a="stats")), btn("⚙️ الإعدادات", AdmCB(a="settings"))],
        [btn("👨‍🏫 الكادر والغروبات", AdmCB(a="staff")), btn("💾 نسخة احتياطية", AdmCB(a="backup"))],
        [btn("🗓 البرنامج الأسبوعي", TtCB(a="home")), btn("🏛 لوحة العمادة", DeanCB(a="home"))],
        [btn("📢 غروب الإعلانات العامة", AdmCB(a="feed"))],
    ]
    return text, markup(rows)


def back_to_panel() -> list:
    return [btn("🔙 لوحة الإدارة", AdmCB(a="home"))]


@router.message(Command("admin"))
@router.message(F.text == texts.BTN_ADMIN)
async def cmd_admin(message: Message, session: AsyncSession, ctx: AppContext) -> None:
    text, kb = await panel_view(session, ctx)
    await message.answer(text, reply_markup=kb)


@router.callback_query(AdmCB.filter(F.a == "home"))
async def adm_home(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    await show(call, *await panel_view(session, ctx))


@router.callback_query(AdmCB.filter(F.a == "ctbtoggle"))
async def toggle_contributions(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    is_open = await ctx.settings.toggle("contributions_open")
    audit.info("admin %s set contributions_open=%s", call.from_user.id, is_open)
    await call.answer("🟢 رفع المساهمات مفتوح للطلاب" if is_open else "🔴 أُوقف رفع المساهمات", show_alert=True)
    await show(call, *await panel_view(session, ctx))


@router.message(Command("set_admin_group"))
async def set_admin_group(message: Message, ctx: AppContext) -> None:
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("أرسل هذا الأمر داخل مجموعة الإدارة.")
        return
    await ctx.settings.set("admin_group_id", message.chat.id)
    await message.answer(
        "✅ تم اعتماد هذه المجموعة كمجموعة الإدارة.\n"
        "ستصل هنا طلبات الانتساب ورسائل الطلاب وتقارير المزامنة."
    )


@router.message(Command("set_dean_group"))
async def set_dean_group(message: Message, ctx: AppContext) -> None:
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("أرسل هذا الأمر داخل مجموعة عمادة الكلية.")
        return
    await ctx.settings.set("dean_group_id", message.chat.id)
    audit.info("admin %s set dean group %s", message.from_user.id, message.chat.id)
    await message.answer(
        "✅ تم اعتماد هذه المجموعة كمجموعة عمادة الكلية.\n"
        "ستصلها إشعارات انضمام الكادر المعتمد، وأي موافقات رسمية لاحقاً."
    )


@router.message(Command("set_faculty_name"))
async def set_faculty_name(message: Message, command: CommandObject, ctx: AppContext) -> None:
    name = " ".join((command.args or "").split())[:80]
    if not name:
        await message.answer("اكتب الاسم بعد الأمر، مثال:\n<code>/set_faculty_name كلية الهندسة المعلوماتية</code>")
        return
    await ctx.settings.set("faculty_name", name)
    audit.info("admin %s set faculty name %r", message.from_user.id, name)
    await message.answer(f"✅ سيظهر «{html.escape(name)}» في ختم الإعلانات الرسمية.")


@router.message(Command("set_announce_channel"))
async def set_announce_channel(message: Message, command: CommandObject, ctx: AppContext, bot: Bot) -> None:
    arg = (command.args or "").strip()
    if arg == "-":
        await ctx.settings.set("announce_channel_id", "")
        await message.answer("✅ أُلغي ربط قناة الإعلانات.")
        return
    if not arg.lstrip("-").isdigit():
        await message.answer(
            "أضف البوت مشرفاً (صلاحية نشر الرسائل) في قناة الإعلانات، ثم أرسل رقمها:\n"
            "<code>/set_announce_channel -1001234567890</code>\nولإلغاء الربط: <code>/set_announce_channel -</code>"
        )
        return
    try:
        await bot.send_message(int(arg), "✅ تم ربط هذه القناة كقناة الإعلانات الرسمية.")
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.answer("⚠️ لا أستطيع النشر في هذه القناة. تأكد أن البوت مشرف فيها وأن الرقم صحيح.")
        return
    await ctx.settings.set("announce_channel_id", int(arg))
    audit.info("admin %s set announce channel %s", message.from_user.id, arg)
    await message.answer("✅ ستُنشر الإعلانات المعتمدة في هذه القناة أيضاً.")


@router.message(Command("set_backup_channel"))
async def set_backup_channel(message: Message, command: CommandObject, ctx: AppContext, bot: Bot) -> None:
    """قناة خاصة تحفظ النسخ الاحتياطية اليومية خارج السيرفر (فيها بيانات الطلاب: الأدمن فقط)."""
    arg = (command.args or "").strip()
    if arg == "-":
        await ctx.settings.set("backup_channel_id", "")
        audit.info("admin %s unset backup channel", message.from_user.id)
        await message.answer("✅ أُلغي ربط قناة النسخ الاحتياطية. تبقى النسخة اليومية تصلك على الخاص.")
        return
    if not arg.lstrip("-").isdigit():
        await message.answer(
            "أنشئ قناة <b>خاصة</b> لا يوجد فيها غيرك، وأضف البوت مشرفاً بصلاحية النشر، ثم أرسل رقمها:\n"
            "<code>/set_backup_channel -1001234567890</code>\nولإلغاء الربط: <code>/set_backup_channel -</code>\n\n"
            "⚠️ النسخة فيها بيانات الطلاب، فلا تضف أحداً آخر للقناة."
        )
        return
    try:
        await bot.send_message(int(arg), "✅ تم ربط هذه القناة لحفظ النسخ الاحتياطية اليومية.")
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.answer("⚠️ لا أستطيع النشر في هذه القناة. تأكد أن البوت مشرف فيها وأن الرقم صحيح.")
        return
    await ctx.settings.set("backup_channel_id", int(arg))
    audit.info("admin %s set backup channel %s", message.from_user.id, arg)
    await message.answer("✅ ستصل النسخة الاحتياطية اليومية لهذه القناة أيضاً.")


@router.message(Command("set_announce_group"))
async def set_announce_group(message: Message, ctx: AppContext, bot: Bot) -> None:
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("أرسل هذا الأمر داخل غروب الإعلانات العامة، بعد إضافتي مشرفاً فيه.")
        return
    if message.chat.id in (ctx.admin_group_id, ctx.dean_group_id):
        await message.answer("⚠️ هذه مجموعة الإدارة أو العمادة. أنشئ غروباً منفصلاً للإعلانات العامة.")
        return
    try:
        notes = await feed.setup(bot, ctx, message.chat.id)
    except feed.SetupError as e:
        await message.answer(f"⚠️ {e}")
        return
    audit.info("admin %s set announce group %s", message.from_user.id, message.chat.id)
    await message.answer(
        "✅ تم اعتماد هذا الغروب كغروب الإعلانات العامة.\n"
        "تُنشر فيه: الإعلانات الرسمية، إعلانات الدكاترة، التقويم الأكاديمي، وجدول الامتحانات.\n"
        "الدخول بطلب انضمام، ويقبله البوت للمسجلين في البوت فقط."
        + ("\n\n" + "\n".join(notes) if notes else "")
    )
    text, kb = _feed_view(ctx)
    await safe_send(bot, message.from_user.id, text, reply_markup=kb)


@router.message(Command("unset_announce_group"))
async def unset_announce_group(message: Message, ctx: AppContext) -> None:
    await ctx.settings.set("announce_group_id", "")
    await ctx.settings.set("announce_group_link", "")
    audit.info("admin %s unset announce group", message.from_user.id)
    await message.answer("✅ أُلغي ربط غروب الإعلانات العامة.")


def _feed_view(ctx: AppContext):
    if ctx.announce_group_id and ctx.announce_group_link:
        text = (
            "📢 <b>غروب الإعلانات العامة</b> ✅\n\n"
            f"🔗 الرابط: {ctx.announce_group_link}\n\n"
            "تُنشر فيه الإعلانات الرسمية، إعلانات الدكاترة (وإلغاء المحاضرات)، التقويم، وجدول الامتحانات. "
            "يصل زر الانضمام تلقائياً لكل طالب جديد عند قبوله، ويظهر في «👤 حسابي».\n"
            "للطلاب الحاليين أرسل الرابط مرة واحدة 👇"
        )
        rows = [[btn("📣 أرسل الرابط لكل الطلاب", AdmCB(a="feedsend"))], back_to_panel()]
    else:
        text = (
            "📢 <b>غروب الإعلانات العامة</b> ❌ غير مضبوط\n\n"
            "1️⃣ أنشئ غروباً جديداً وأضفني <b>مشرفاً</b> بصلاحيات: دعوة المستخدمين، حظر المستخدمين.\n"
            "2️⃣ أرسل داخله: <code>/set_announce_group</code>\n\n"
            "سأغلق الكتابة على الأعضاء وأنشئ رابط انضمام يقبله البوت للطلاب المسجلين فقط."
        )
        rows = [back_to_panel()]
    return text, markup(rows)


@router.callback_query(AdmCB.filter(F.a == "feed"))
async def adm_feed(call: CallbackQuery, ctx: AppContext) -> None:
    await show(call, *_feed_view(ctx))


@router.callback_query(AdmCB.filter(F.a == "feedsend"))
async def adm_feed_send_confirm(call: CallbackQuery) -> None:
    await show(call, "📣 سيصل رابط غروب الإعلانات لكل طالب مقبول في رسالة واحدة. متابعة؟", markup([
        [btn("📣 نعم، أرسل", AdmCB(a="feedyes")), btn("❌ لا", AdmCB(a="feed"))],
    ]))


@router.callback_query(AdmCB.filter(F.a == "feedyes"))
async def adm_feed_send(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    if not ctx.announce_group_id:
        await call.answer("⚠️ الغروب غير مضبوط.", show_alert=True)
        return
    await call.answer("⏳ بدأ الإرسال…")
    chat_id = call.message.chat.id

    async def job() -> None:
        sent = await feed.send_link_to_students(bot, ctx)
        audit.info("admin %s sent announce group link to %s students", call.from_user.id, sent)
        await bot.send_message(chat_id, f"✅ وصل رابط غروب الإعلانات لـ {sent} طالب.")

    ctx.spawn(job())


@router.message(Command("unset_dean_group"))
async def unset_dean_group(message: Message, ctx: AppContext) -> None:
    await ctx.settings.set("dean_group_id", "")
    await message.answer("✅ أُلغي ربط مجموعة العمادة.")


@router.message(Command("unset_admin_group"))
async def unset_admin_group(message: Message, ctx: AppContext) -> None:
    await ctx.settings.set("admin_group_id", "")
    await message.answer("✅ ستصل الطلبات للأدمن في الخاص بدلاً من المجموعة.")


# ---------- Drive ----------


def _drive_view(ctx: AppContext):
    last = ctx.settings.get("last_sync_at") or "—"
    cached_note = "🔥 تسخين الكاش يعمل الآن…" if ctx.delivery.warming else ""
    running = "⏳ المزامنة تعمل الآن…" if ctx.sync.lock.locked() else ""
    text = (
        "🔄 <b>Google Drive</b>\n\n"
        f"🕒 آخر مزامنة: {last}\n"
        f"⏱ مزامنة تلقائية كل {ctx.sync_interval_hours} ساعة\n"
        f"{running}{cached_note}\n\n"
        f"{ctx.settings.get('last_sync_report')}"
    )
    rows = [
        [btn("🔄 مزامنة الآن", AdmCB(a="sync"))],
        [btn("🔥 تسخين الكاش (رفع كل الملفات مسبقاً)", AdmCB(a="warm"))],
        back_to_panel(),
    ]
    return text, markup(rows)


@router.callback_query(AdmCB.filter(F.a == "drive"))
async def adm_drive(call: CallbackQuery, ctx: AppContext) -> None:
    await show(call, *_drive_view(ctx))


@router.callback_query(AdmCB.filter(F.a == "sync"))
async def adm_sync(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    if ctx.sync.lock.locked():
        await call.answer("⏳ المزامنة تعمل حالياً، انتظر انتهاءها.", show_alert=True)
        return
    await call.answer("🔄 بدأت المزامنة، سيصلك التقرير عند الانتهاء.", show_alert=True)
    ctx.spawn(run_sync(bot, ctx, report_chat_id=call.message.chat.id))


@router.callback_query(AdmCB.filter(F.a == "warm"))
async def adm_warm(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    channel = ctx.storage_channel_id
    if not channel:
        await call.answer(
            "حدد قناة التخزين أولاً من ⚙️ الإعدادات ← قناة التخزين.", show_alert=True
        )
        return
    if ctx.delivery.warming:
        await call.answer("🔥 يعمل مسبقاً.", show_alert=True)
        return
    chat_id = call.message.chat.id
    await call.answer("🔥 بدأ التسخين بالخلفية.")

    async def progress(text: str) -> None:
        try:
            await bot.send_message(chat_id, text)
        except (TelegramBadRequest, TelegramForbiddenError):
            pass

    ctx.spawn(ctx.delivery.warm_cache(bot, channel, progress))


# ---------- الإحصائيات ----------


@router.callback_query(AdmCB.filter(F.a == "stats"))
async def adm_stats(call: CallbackQuery, session: AsyncSession) -> None:
    now = utcnow()
    by_status = dict((await session.execute(select(User.status, func.count()).group_by(User.status))).all())
    by_year = dict(
        (
            await session.execute(
                select(User.year, func.count()).where(User.status == APPROVED).group_by(User.year)
            )
        ).all()
    )
    active_day = await session.scalar(select(func.count()).where(User.last_active >= now - timedelta(days=1)))
    active_week = await session.scalar(select(func.count()).where(User.last_active >= now - timedelta(days=7)))
    files_total = await session.scalar(select(func.count()).where(File.removed.is_(False)))
    files_cached = await session.scalar(
        select(func.count()).where(File.removed.is_(False), File.tg_file_id.is_not(None))
    )
    subjects_total = await session.scalar(select(func.count()).where(Subject.removed.is_(False)))
    dl_total = await session.scalar(select(func.count()).select_from(DownloadLog))
    dl_day = await session.scalar(select(func.count()).where(DownloadLog.ts >= now - timedelta(days=1)))
    top_files = (
        await session.execute(
            select(File.name, File.downloads).where(File.downloads > 0).order_by(File.downloads.desc()).limit(10)
        )
    ).all()
    top_subjects = (
        await session.execute(
            select(Subject.name, func.sum(File.downloads).label("d"))
            .join(File, File.subject_id == Subject.id)
            .group_by(Subject.id)
            .having(func.sum(File.downloads) > 0)
            .order_by(func.sum(File.downloads).desc())
            .limit(5)
        )
    ).all()

    lines = [
        "📊 <b>الإحصائيات</b>\n",
        "<b>الطلاب</b>",
        *(f"{texts.STATUS_LABELS.get(k, k)}: {v}" for k, v in by_status.items()),
        "",
        "<b>المقبولون حسب السنة</b>",
        *(f"• {texts.year_label(y)}: {n}" for y, n in sorted(by_year.items(), key=lambda x: x[0] or 0)),
        "",
        f"🟢 نشطون اليوم: {active_day} • هذا الأسبوع: {active_week}",
        f"📚 المواد: {subjects_total} • 📄 الملفات: {files_total} (مرفوع لتيليغرام: {files_cached})",
        f"📥 التحميلات: {dl_total} (اليوم: {dl_day})",
    ]
    if top_subjects:
        lines += ["", "<b>🏆 أكثر المواد تحميلاً</b>"]
        lines += [f"{i}. {html.escape(short(n, 40))} — {d}" for i, (n, d) in enumerate(top_subjects, 1)]
    if top_files:
        lines += ["", "<b>🔥 أكثر الملفات تحميلاً</b>"]
        lines += [f"{i}. {html.escape(short(n, 40))} — {d}" for i, (n, d) in enumerate(top_files, 1)]
    rows = [[btn("📊 التقرير الأسبوعي الآن", AdmCB(a="weekly"))], back_to_panel()]
    await show(call, "\n".join(lines), markup(rows))


@router.callback_query(AdmCB.filter(F.a == "weekly"))
async def adm_weekly(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    await call.answer()
    await send_weekly_report(bot, ctx, chat_id=call.message.chat.id)


# ---------- النسخ الاحتياطي ----------


@router.callback_query(AdmCB.filter(F.a == "backup"))
async def adm_backup(call: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    await call.answer("💾 جارٍ تجهيز النسخة…")
    await send_backup(bot, ctx, [call.from_user.id])


# ---------- رد الأدمن على رسائل الطلاب ----------


@router.message(SupportReply())
async def support_reply(message: Message, support_user_id: int, bot: Bot) -> None:
    try:
        await bot.send_message(support_user_id, "📩 <b>رد من الإدارة:</b>")
        await message.copy_to(support_user_id)
        await message.reply("✅ تم إرسال الرد للطالب.")
    except (TelegramBadRequest, TelegramForbiddenError):
        await message.reply("⚠️ تعذر إرسال الرد (ربما حظر الطالب البوت).")
