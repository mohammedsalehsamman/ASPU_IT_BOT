"""البحث المضمّن: @bot كلمة — النتيجة رابط يفتح الملف داخل البوت (للمقبولين فقط)."""

from __future__ import annotations

import html

from aiogram import Router
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultsButton,
    InputTextMessageContent,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.context import AppContext
from bot.db.models import APPROVED, Subject, User

router = Router(name="inline")


@router.inline_query()
async def inline_search(
    query: InlineQuery, session: AsyncSession, db_user: User | None, is_admin: bool, ctx: AppContext
) -> None:
    if not is_admin and (db_user is None or db_user.status != APPROVED):
        await query.answer(
            [],
            cache_time=5,
            is_personal=True,
            button=InlineQueryResultsButton(text="🔒 سجّل في البوت أولاً", start_parameter="register"),
        )
        return
    q = query.query.strip()
    if len(q) < 2:
        await query.answer([], cache_time=5, is_personal=True)
        return
    subjects, files = await views.search(session, q, file_limit=40, subject_limit=10)
    titles = {
        x.id: x.title
        for x in (
            await session.scalars(select(Subject).where(Subject.id.in_({f.subject_id for f in files})))
        ).all()
    }
    base = f"https://t.me/{ctx.bot_username}?start="
    results = []
    for subj in subjects:
        results.append(
            InlineQueryResultArticle(
                id=f"s{subj.id}",
                title=f"📚 {subj.title}",
                description=f"{texts.year_label(subj.year)} • {subj.code}",
                input_message_content=InputTextMessageContent(
                    message_text=f"📚 <b>{html.escape(subj.title)}</b>"
                ),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="📂 فتح المادة في البوت", url=f"{base}s_{subj.id}")]]
                ),
            )
        )
    for f in files:
        results.append(
            InlineQueryResultArticle(
                id=f"f{f.id}",
                title=f.name,
                description=f"{titles.get(f.subject_id, '')} • {texts.SECTION_LABELS.get(f.section, '')}",
                input_message_content=InputTextMessageContent(
                    message_text=f"📄 <b>{html.escape(f.name)}</b>\n📚 {html.escape(titles.get(f.subject_id, ''))}"
                ),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="📥 تحميل من البوت", url=f"{base}f_{f.id}")]]
                ),
            )
        )
    await query.answer(results[:50], cache_time=30, is_personal=True)
