"""الحساب المساعد (Telethon): ينشئ مجموعات المواد فقط.

بوت تيليغرام لا يستطيع إنشاء مجموعات، لذلك يعمل حساب حقيقي مخصص للكلية بجانبه.
هذا الحساب لا يضيف أي طالب أبداً (يسبب PEER_FLOOD)، فالدخول عبر رابط طلب انضمام يوافق عليه البوت.
الجلسة (TG_USERBOT_SESSION) تعادل الحساب كاملاً: لا تطبعها في السجل ولا تشاركها.
"""

from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)


class TelethonGroupCreator:
    def __init__(self, api_id: int, api_hash: str, session: str) -> None:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        self._client = TelegramClient(StringSession(session), api_id, api_hash)
        self._lock = asyncio.Lock()  # إنشاء واحد في كل مرة

    async def start(self) -> None:
        await self._client.connect()
        if not await self._client.is_user_authorized():
            raise RuntimeError("جلسة الحساب المساعد غير صالحة: شغّل python -m bot.userbot.login")
        me = await self._client.get_me()
        log.info("userbot ready (id=%s)", me.id)

    async def stop(self) -> None:
        await self._client.disconnect()

    async def create_group(self, title: str, about: str, bot_username: str) -> int:
        from telethon import errors
        from telethon.tl.functions.channels import (
            CreateChannelRequest,
            EditAdminRequest,
        )
        from telethon.tl.types import ChatAdminRights

        async with self._lock:
            while True:
                try:
                    result = await self._client(CreateChannelRequest(title=title[:128], about=about[:255], megagroup=True))
                    break
                except errors.FloodWaitError as e:
                    log.warning("flood wait %ss while creating group", e.seconds)
                    await asyncio.sleep(e.seconds + 1)
            channel = result.chats[0]
            bot_entity = await self._client.get_input_entity(bot_username)
            rights = ChatAdminRights(
                change_info=True,
                delete_messages=True,
                ban_users=True,
                invite_users=True,
                pin_messages=True,
                add_admins=True,  # لترقية الدكتور والمندوب
                manage_call=False,
            )
            await self._client(EditAdminRequest(channel, bot_entity, rights, rank="bot"))
            # رقم المجموعة كما يراه Bot API
            return int(f"-100{channel.id}")
