from __future__ import annotations

from collections.abc import Callable

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from bot import texts
from bot.callbacks import FileCB, NavCB


def main_menu(is_admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=texts.BTN_MY), KeyboardButton(text=texts.BTN_SUBJECTS)],
        [KeyboardButton(text=texts.BTN_TIMETABLE), KeyboardButton(text=texts.BTN_EXAMS)],
        [KeyboardButton(text=texts.BTN_SEARCH), KeyboardButton(text=texts.BTN_LATEST)],
        [KeyboardButton(text=texts.BTN_FAVS), KeyboardButton(text=texts.BTN_ACCOUNT)],
        [KeyboardButton(text=texts.BTN_SUPPORT), KeyboardButton(text=texts.BTN_COMPLAINT)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=texts.BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


def btn(text: str, cb: CallbackData | str) -> InlineKeyboardButton:
    data = cb if isinstance(cb, str) else cb.pack()
    return InlineKeyboardButton(text=text, callback_data=data)


def url_btn(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=url)


def markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


def noop(text: str) -> InlineKeyboardButton:
    return btn(text, NavCB(to="noop"))


def chunk(buttons: list[InlineKeyboardButton], size: int) -> list[list[InlineKeyboardButton]]:
    return [buttons[i : i + size] for i in range(0, len(buttons), size)]


def pagination_row(
    page: int, pages: int, make_cb: Callable[[int], CallbackData]
) -> list[InlineKeyboardButton]:
    if pages <= 1:
        return []
    row = []
    if page > 0:
        row.append(btn("◀️", make_cb(page - 1)))
    row.append(noop(f"{page + 1}/{pages}"))
    if page < pages - 1:
        row.append(btn("▶️", make_cb(page + 1)))
    return row


def short(text: str, limit: int = 48) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def file_icon(name: str, mime: str = "") -> str:
    n = name.lower()
    if n.endswith(".pdf") or mime == "application/pdf":
        return "📕"
    if n.endswith((".ppt", ".pptx")) or "presentation" in mime:
        return "📙"
    if n.endswith((".doc", ".docx")) or "document" in mime:
        return "📘"
    if n.endswith((".xls", ".xlsx", ".csv")) or "spreadsheet" in mime:
        return "📗"
    if n.endswith((".zip", ".rar", ".7z")):
        return "🗜"
    if mime.startswith("image/"):
        return "🖼"
    if mime.startswith("video/"):
        return "🎬"
    if mime.startswith("audio/"):
        return "🎧"
    return "📄"


def file_actions(file_id: int, is_fav: bool, is_admin: bool, hidden: bool) -> InlineKeyboardMarkup:
    rows = [[btn("💔 إزالة من المفضلة" if is_fav else "⭐ أضف للمفضلة", FileCB(a="f", id=file_id))]]
    if is_admin:
        rows.append([btn("👁 إظهار للطلاب" if hidden else "🙈 إخفاء عن الطلاب", FileCB(a="h", id=file_id))])
    return markup(rows)
