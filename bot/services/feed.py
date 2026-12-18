"""📢 غروب الإعلانات العامة: نسخة من كل إعلان مهم في مكان واحد.

يُنشر فيه: الإعلانات الرسمية، إعلانات الدكاترة (إعلان، إلغاء أو نقل محاضرة)، التقويم الأكاديمي،
وجدول الامتحانات. إذاعات الأدمن لا تُنشر فيه. يدخله بطلب انضمام من هو مقبول في البوت فقط،
والكتابة فيه مغلقة على الأعضاء.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ChatPermissions
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import AppContext
from bot.db.models import APPROVED, User
from bot.keyboards import markup, url_btn
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter

log = logging.getLogger("audit")

MAX_MESSAGE = 3900  # حد تيليغرام 4096، مع هامش
JOIN_BUTTON = "📢 انضم لغروب الإعلانات"
NOT_ALLOWED = (
    "غروب الإعلانات لطلاب الكلية وكادرها المسجلين في البوت فقط.\n"
    "سجّل في البوت أولاً، وبعد قبولك أعد طلب الانضمام."
)


def join_markup(ctx: AppContext):
    """زر الانضمام إن كان الغروب مضبوطاً، وإلا None."""
    link = ctx.announce_group_link
    return markup([[url_btn(JOIN_BUTTON, link)]]) if ctx.announce_group_id and link else None


def _chunks(text: str) -> list[str]:
    """يقسم النص الطويل على الفقرات حتى لا يتجاوز حد الرسالة."""
    if len(text) <= MAX_MESSAGE:
        return [text]
    parts, current = [], ""
    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= MAX_MESSAGE:
            current = candidate
            continue
        if current:
            parts.append(current)
        current = para[:MAX_MESSAGE]
    if current:
        parts.append(current)
    return parts


async def post(bot: Bot, ctx: AppContext, text: str) -> bool:
    """ينشر في غروب الإعلانات إن كان مضبوطاً. لا يرمي أي خطأ: الإعلان الأصلي وصل أصحابه أصلاً."""
    chat_id = ctx.announce_group_id
    if not chat_id:
        return False
    ok = True
    for part in _chunks(text):
        ok = await safe_send(bot, chat_id, part, disable_web_page_preview=True) and ok
    return ok


async def may_join(session: AsyncSession, ctx: AppContext, user_id: int) -> bool:
    """الطالب المقبول، والكادر (حسابهم مقبول عند قبول الدعوة)، والأدمن."""
    user = await session.get(User, user_id)
    if ctx.is_admin(user_id, user):
        return True
    return user is not None and user.status == APPROVED


async def remove(bot: Bot, ctx: AppContext, user_id: int) -> None:
    """عند الحظر أو الحذف: يُطرد من غروب الإعلانات أيضاً."""
    if ctx.announce_group_id:
        from bot.services.groups import kick

        await kick(bot, ctx.announce_group_id, user_id)


class SetupError(Exception):
    pass


async def setup(bot: Bot, ctx: AppContext, chat_id: int) -> list[str]:
    """يعتمد الغروب: رابط بطلب انضمام، وإغلاق الكتابة. يعيد ملاحظات لما لم يتم (فارغة = كل شيء تم)."""
    try:
        link = await bot.create_chat_invite_link(chat_id, name="طلاب الكلية", creates_join_request=True)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        raise SetupError(
            "لا أستطيع إنشاء رابط دعوة. اجعلني مشرفاً في الغروب بصلاحية «إضافة أعضاء / دعوة المستخدمين»."
        ) from e
    notes = []
    try:
        await bot.set_chat_permissions(chat_id, ChatPermissions(
            can_send_messages=False, can_send_audios=False, can_send_documents=False, can_send_photos=False,
            can_send_videos=False, can_send_video_notes=False, can_send_voice_notes=False, can_send_polls=False,
            can_send_other_messages=False, can_add_web_page_previews=False, can_invite_users=False,
            can_change_info=False, can_pin_messages=False,
        ))
    except (TelegramBadRequest, TelegramForbiddenError):
        notes.append("⚠️ لم أستطع إغلاق الكتابة على الأعضاء. أغلقها يدوياً من صلاحيات الغروب، "
                     "أو امنحني صلاحية «حظر المستخدمين» وأعد الأمر.")
    await ctx.settings.set("announce_group_id", chat_id)
    await ctx.settings.set("announce_group_link", link.invite_link)
    log.info("announce group set to %s", chat_id)
    return notes


async def send_link_to_students(bot: Bot, ctx: AppContext) -> int:
    """رسالة لمرة واحدة لكل طالب مقبول فيها زر الانضمام."""
    kb = join_markup(ctx)
    if kb is None:
        return 0
    async with ctx.session_maker() as s:
        ids = (await s.scalars(
            select(User.tg_id).where(User.status == APPROVED, User.university_id != "staff")
        )).all()
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, "📢 <b>غروب الإعلانات العامة للكلية</b>\n"
                           "تصله كل الإعلانات الرسمية وإعلانات الدكاترة والتقويم وجداول الامتحانات. "
                           "اضغط للانضمام 👇", reply_markup=kb):
            sent += 1
    return sent
