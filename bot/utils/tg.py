"""أدوات خاصة بتيليغرام."""

from __future__ import annotations

import html


def user_link(tg_id: int, full_name: str | None, username: str | None) -> str:
    """رابط يفتح حساب الطالب: @username إن وُجد، وإلا اسمه كرابط مباشر للحساب."""
    if username:
        return f'<a href="https://t.me/{html.escape(username)}">@{html.escape(username)}</a>'
    name = html.escape(full_name or "الحساب")
    return f'<a href="tg://user?id={int(tg_id)}">{name}</a> (بدون username)'
