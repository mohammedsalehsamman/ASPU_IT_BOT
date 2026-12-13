"""تشغيل لمرة واحدة لتوليد جلسة الحساب المساعد: python -m bot.userbot.login"""

from __future__ import annotations

import asyncio


async def main() -> None:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id = int(input("api_id: ").strip())
    api_hash = input("api_hash: ").strip()
    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        # يطلب رقم الهاتف ثم الكود (وكلمة سر التحقق بخطوتين إن وُجدت)
        print("\nضع هذا السطر في ملف .env (لا تشاركه مع أحد، فهو يعادل الحساب كاملاً):\n")
        print(f"TG_USERBOT_SESSION={client.session.save()}")


if __name__ == "__main__":
    asyncio.run(main())
