from __future__ import annotations

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup


async def show(call: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    """يعدّل الرسالة الحالية، وإن تعذر (مثلاً رسالة ملف) يرسل رسالة جديدة."""
    msg = call.message
    try:
        if msg is not None and msg.text is not None:
            await msg.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        elif msg is not None:
            await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            pass
        elif msg is not None:
            await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)
    try:
        await call.answer()
    except TelegramBadRequest:
        pass


async def edit_review_message(
    bot: Bot, chat_id: int, message_id: int, base_html: str, note: str, has_caption: bool
) -> None:
    """يضيف نتيجة المراجعة (قبول/رفض) لرسالة الطلب ويزيل أزرارها."""
    text = f"{base_html}\n\n{note}"
    try:
        if has_caption:
            await bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=text, reply_markup=None)
        else:
            await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=None)
    except TelegramBadRequest:
        pass
