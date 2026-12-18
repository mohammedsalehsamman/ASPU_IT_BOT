"""أحداث غروبات المواد: طلبات الانضمام، تتبع العضوية، وربط مجموعة جديدة بمادة."""

from __future__ import annotations

import html
import logging

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, Filter
from aiogram.types import CallbackQuery, ChatJoinRequest, ChatMemberUpdated, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import GrpCB
from bot.context import AppContext
from bot.db.models import VISIBLE_SUBJECT, Staff, Subject, SubjectStaff, User
from bot.filters import IsAdmin
from bot.handlers.common import show
from bot.keyboards import btn, chunk, markup, short
from bot.services import feed, groups, moderation
from bot.services.notify import safe_send
from bot.services.roles import GROUP_ADMIN_ROLES

log = logging.getLogger("audit")

router = Router(name="groups")

_MEMBER_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}


# ---------- طلب الانضمام ----------


@router.chat_join_request()
async def on_join_request(event: ChatJoinRequest, bot: Bot, session: AsyncSession, ctx: AppContext) -> None:
    if ctx.announce_group_id and event.chat.id == ctx.announce_group_id:
        await _feed_join(event, bot, session, ctx)
        return
    group = await groups.group_by_chat(session, event.chat.id)
    if group is None:
        return  # مجموعة لا يديرها البوت
    user_id = event.from_user.id
    allowed, reason = await groups.join_decision(session, ctx, group, user_id)
    if not allowed:
        try:
            await bot.decline_chat_join_request(event.chat.id, user_id)
        except TelegramBadRequest as e:  # الطلب قد يكون سُحب
            log.info("cannot decline %s in %s: %s", user_id, event.chat.id, e)
        await safe_send(bot, event.user_chat_id, f"⚠️ لم يُقبل طلب انضمامك.\n{reason}")
        return
    try:
        await bot.approve_chat_join_request(event.chat.id, user_id)
    except TelegramBadRequest as e:  # سحب الطالب طلبه أو دخل بطريقة أخرى
        log.info("cannot approve %s in %s: %s", user_id, event.chat.id, e)
        return
    await groups.record_member(session, event.chat.id, user_id)
    await session.commit()
    staff = await session.get(Staff, user_id)
    if staff and staff.role in GROUP_ADMIN_ROLES and await session.get(SubjectStaff, (group.subject_id, user_id)):
        await groups.promote_staff(bot, event.chat.id, user_id)


async def _feed_join(event: ChatJoinRequest, bot: Bot, session: AsyncSession, ctx: AppContext) -> None:
    """غروب الإعلانات العامة: يدخله المقبول في البوت فقط."""
    user_id = event.from_user.id
    try:
        if await feed.may_join(session, ctx, user_id):
            await bot.approve_chat_join_request(event.chat.id, user_id)
            return
        await bot.decline_chat_join_request(event.chat.id, user_id)
    except TelegramBadRequest as e:  # الطلب قد يكون سُحب
        log.info("join request %s in announce group: %s", user_id, e)
        return
    await safe_send(bot, event.user_chat_id, f"⚠️ لم يُقبل طلب انضمامك.\n{feed.NOT_ALLOWED}")


# ---------- تتبع العضوية ----------


@router.chat_member()
async def on_member_update(event: ChatMemberUpdated, session: AsyncSession) -> None:
    if await groups.group_by_chat(session, event.chat.id) is None:
        return
    user_id = event.new_chat_member.user.id
    if event.new_chat_member.user.is_bot:
        return
    status = event.new_chat_member.status
    is_member = status in _MEMBER_STATUSES or (
        status == ChatMemberStatus.RESTRICTED and getattr(event.new_chat_member, "is_member", False)
    )
    if is_member:
        await groups.record_member(session, event.chat.id, user_id)
    else:
        await groups.forget_member(session, event.chat.id, user_id)
    await session.commit()


# ---------- ربط مجموعة جديدة بمادة (احتياط يدوي) ----------


@router.my_chat_member(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def on_bot_added(event: ChatMemberUpdated, bot: Bot, session: AsyncSession, ctx: AppContext) -> None:
    """البوت أُضيف مشرفاً في مجموعة: نعرض للأدمن زر «اربطها بمادة» إن لم تكن مرتبطة."""
    if event.new_chat_member.status != ChatMemberStatus.ADMINISTRATOR:
        return
    if not ctx.is_admin(event.from_user.id, await session.get(User, event.from_user.id)):
        return
    if await groups.group_by_chat(session, event.chat.id) is not None:
        return
    await safe_send(
        bot,
        event.from_user.id,
        f"👥 أضفتَ البوت مشرفاً في «<b>{html.escape(event.chat.title or '')}</b>».\n"
        "هل هي مجموعة مادة؟ اربطها لتعمل «موادي» مع الدخول والطرد التلقائي:",
        reply_markup=markup([[btn("🔗 اربطها بمادة", GrpCB(a="yr", chat=event.chat.id))]]),
    )


admin_router = Router(name="groups_admin")
admin_router.callback_query.filter(IsAdmin())


@admin_router.callback_query(GrpCB.filter(F.a == "yr"))
async def pick_year(call: CallbackQuery, callback_data: GrpCB) -> None:
    buttons = [btn(name, GrpCB(a="sj", v=y, chat=callback_data.chat)) for y, name in texts.YEAR_NAMES.items()]
    await show(call, "🔗 اختر سنة المادة:", markup(chunk(buttons, 2)))


@admin_router.callback_query(GrpCB.filter(F.a == "sj"))
async def pick_subject(call: CallbackQuery, callback_data: GrpCB, session: AsyncSession) -> None:
    rows = (await session.scalars(
        select(Subject).where(VISIBLE_SUBJECT, Subject.year == callback_data.v).order_by(Subject.semester, Subject.code)
    )).all()
    buttons = [
        [btn(short(s.title), GrpCB(a="ok", id=s.id, chat=callback_data.chat))] for s in rows
    ]
    buttons.append([btn(texts.BTN_BACK, GrpCB(a="yr", chat=callback_data.chat))])
    await show(call, "🔗 اختر المادة:", markup(buttons))


@admin_router.callback_query(GrpCB.filter(F.a == "ok"))
async def link_group(
    call: CallbackQuery, callback_data: GrpCB, bot: Bot, session: AsyncSession, ctx: AppContext
) -> None:
    subject = await session.get(Subject, callback_data.id)
    if subject is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    try:
        await groups.register_group(bot, ctx, session, subject.id, callback_data.chat, via="manual")
    except Exception as e:  # noqa: BLE001 - غالباً البوت ليس مشرفاً بصلاحية الدعوات
        log.warning("manual link failed: %s", e)
        await call.answer(
            "⚠️ تعذر الربط. تأكد أن البوت مشرف في المجموعة وعنده صلاحية «دعوة المستخدمين».", show_alert=True
        )
        return
    log.info("admin %s linked group %s to subject %s", call.from_user.id, callback_data.chat, subject.id)
    await show(call, f"✅ رُبطت المجموعة بمادة <b>{html.escape(subject.title)}</b>.")



# ======================== حماية الغروبات والأوامر ========================

_GROUP_TYPES = {ChatType.GROUP, ChatType.SUPERGROUP}


class GroupViolation(Filter):
    """رسالة في غروب تخالف القواعد. الفحص بدون قاعدة بيانات حتى لا نكلّف كل رسالة استعلاماً."""

    async def __call__(self, message: Message, ctx: AppContext) -> bool | dict[str, str]:
        if message.chat.type not in _GROUP_TYPES or message.from_user is None or message.from_user.is_bot:
            return False
        reason = moderation.detect_violation(message, ctx)
        return {"violation": reason} if reason else False


@router.message(GroupViolation())
async def on_violation(
    message: Message, violation: str, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    group = await groups.group_by_chat(session, message.chat.id)
    if group is None or await moderation.is_exempt(session, ctx, group, message.from_user.id):
        return
    await moderation.delete_message(bot, message.chat.id, message.message_id)
    count, muted = await moderation.warn(bot, session, message.chat.id, message.from_user.id)
    name = html.escape(message.from_user.full_name)
    note = (
        f"🔇 {name} كُتم {moderation.MUTE_HOURS} ساعة بعد {moderation.WARN_LIMIT} مخالفات."
        if muted else f"⚠️ تحذير لـ {name} ({count}/{moderation.WARN_LIMIT}): {violation}"
    )
    await safe_send(bot, message.chat.id, note)
    log.info("violation %r by %s in %s (warn %d)", violation, message.from_user.id, message.chat.id, count)


async def _moderator_target(
    message: Message, session: AsyncSession, ctx: AppContext, need_target: bool = True
):
    """يتحقق أن المرسل مشرف مادة هذه المجموعة وأن الهدف عضو عادي. يعيد (group, target) أو None."""
    group = await groups.group_by_chat(session, message.chat.id)
    if group is None or not await moderation.is_exempt(session, ctx, group, message.from_user.id):
        return None
    if not need_target:
        return group, None
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if target is None:
        await message.reply("↩️ استخدم الأمر بالرد (Reply) على رسالة العضو.")
        return None
    if target.is_bot or await moderation.is_exempt(session, ctx, group, target.id):
        await message.reply("⛔ لا يمكن تطبيق هذا على المشرفين.")
        return None
    return group, target


@router.message(Command("warn"), F.chat.type.in_(_GROUP_TYPES))
async def cmd_warn(message: Message, session: AsyncSession, ctx: AppContext, bot: Bot) -> None:
    found = await _moderator_target(message, session, ctx)
    if found is None:
        return
    group, target = found
    count, muted = await moderation.warn(bot, session, group.chat_id, target.id)
    name = html.escape(target.full_name)
    log.info("%s warned %s in %s (%d)", message.from_user.id, target.id, group.chat_id, count)
    await message.reply(
        f"🔇 {name} كُتم {moderation.MUTE_HOURS} ساعة." if muted
        else f"⚠️ تحذير لـ {name} ({count}/{moderation.WARN_LIMIT})"
    )


@router.message(Command("mute"), F.chat.type.in_(_GROUP_TYPES))
async def cmd_mute(
    message: Message, command: CommandObject, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    found = await _moderator_target(message, session, ctx)
    if found is None:
        return
    group, target = found
    arg = (command.args or "").strip()
    hours = int(arg) if arg.isdigit() and 1 <= int(arg) <= 24 * 30 else moderation.MUTE_HOURS
    ok = await moderation.mute(bot, group.chat_id, target.id, hours)
    log.info("%s muted %s in %s for %dh", message.from_user.id, target.id, group.chat_id, hours)
    await message.reply(f"🔇 كُتم {html.escape(target.full_name)} {hours} ساعة." if ok else "⚠️ تعذر الكتم.")


@router.message(Command("unmute"), F.chat.type.in_(_GROUP_TYPES))
async def cmd_unmute(message: Message, session: AsyncSession, ctx: AppContext, bot: Bot) -> None:
    found = await _moderator_target(message, session, ctx)
    if found is None:
        return
    group, target = found
    ok = await moderation.unmute(bot, group.chat_id, target.id)
    await message.reply("🔊 أُعيدت صلاحية الكتابة." if ok else "⚠️ تعذر ذلك.")


@router.message(Command("kick"), F.chat.type.in_(_GROUP_TYPES))
async def cmd_kick(message: Message, session: AsyncSession, ctx: AppContext, bot: Bot) -> None:
    found = await _moderator_target(message, session, ctx)
    if found is None:
        return
    group, target = found
    ok = await groups.kick(bot, group.chat_id, target.id)
    await groups.forget_member(session, group.chat_id, target.id)
    await session.commit()
    log.info("%s kicked %s from %s", message.from_user.id, target.id, group.chat_id)
    await message.reply("👢 طُرد من المجموعة (يستطيع العودة إن كانت المادة في موادي)." if ok else "⚠️ تعذر الطرد.")
