"""مراجعة مساهمات الطلاب: نشر، رفض مع سبب، حذف."""

from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts
from bot.callbacks import AdmCB, CtbCB
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import APPROVED, PENDING, REJECTED, Contribution, Subject, User
from bot.handlers.admin.panel import contributions_toggle_button
from bot.handlers.common import edit_review_message, show
from bot.keyboards import btn, markup
from bot.services import contributions as ctb
from bot.services.notify import safe_send

audit = logging.getLogger("audit")
router = Router(name="admin_contributions")


async def _pending(call: CallbackQuery, session: AsyncSession, cid: int) -> Contribution | None:
    c = await session.get(Contribution, cid)
    if c is None or c.status != PENDING:
        status = texts.STATUS_LABELS.get(c.status, c.status) if c else "محذوفة"
        await call.answer(f"تمت معالجة هذه المساهمة مسبقاً: {status}", show_alert=True)
        return None
    return c


def _review_note(call: CallbackQuery, note: str) -> tuple:
    msg = call.message
    return (msg.chat.id, msg.message_id, msg.html_text or "", note, msg.caption is not None)


@router.callback_query(CtbCB.filter(F.a == "ok"))
async def contrib_approve(call: CallbackQuery, callback_data: CtbCB, session: AsyncSession, bot: Bot) -> None:
    c = await _pending(call, session, callback_data.id)
    if c is None:
        return
    c.status = APPROVED
    c.reviewed_by = call.from_user.id
    c.approved_at = utcnow()
    await session.commit()
    audit.info("admin %s approved contribution %s", call.from_user.id, c.id)
    subject = await session.get(Subject, c.subject_id)
    await call.answer("✅ نُشرت")
    await edit_review_message(
        bot, *_review_note(call, f"✅ <b>نُشرت</b> بواسطة {html.escape(call.from_user.full_name)}")
    )
    await safe_send(
        bot,
        c.user_id,
        f"✅ نُشرت مساهمتك «{html.escape(c.title)}» في مادة {html.escape(subject.title if subject else '')}.\n"
        "شكراً لك، زملاؤك يستفيدون منها الآن 🙏",
    )


@router.callback_query(CtbCB.filter(F.a == "no"))
async def contrib_reject_menu(call: CallbackQuery, callback_data: CtbCB, session: AsyncSession) -> None:
    if await _pending(call, session, callback_data.id) is None:
        return
    cid = callback_data.id
    rows = [[btn(f"❌ {r}", CtbCB(a="rs", id=cid, v=i))] for i, r in enumerate(texts.CONTRIB_REJECT_REASONS)]
    rows.append([btn("❌ رفض بدون سبب", CtbCB(a="rs", id=cid, v=-1))])
    rows.append([btn("🔙 تراجع", CtbCB(a="back", id=cid))])
    await call.message.edit_reply_markup(reply_markup=markup(rows))
    await call.answer()


@router.callback_query(CtbCB.filter(F.a == "back"))
async def contrib_reject_back(call: CallbackQuery, callback_data: CtbCB) -> None:
    await call.message.edit_reply_markup(reply_markup=ctb.review_keyboard(callback_data.id))
    await call.answer()


@router.callback_query(CtbCB.filter(F.a == "rs"))
async def contrib_reject(call: CallbackQuery, callback_data: CtbCB, session: AsyncSession, bot: Bot) -> None:
    c = await _pending(call, session, callback_data.id)
    if c is None:
        return
    reasons = texts.CONTRIB_REJECT_REASONS
    reason = reasons[callback_data.v] if 0 <= callback_data.v < len(reasons) else None
    c.status = REJECTED
    c.reject_reason = reason
    c.reviewed_by = call.from_user.id
    await session.commit()
    audit.info("admin %s rejected contribution %s: %s", call.from_user.id, c.id, reason)
    await call.answer("❌ رُفضت")
    note = f"❌ <b>رُفضت</b> بواسطة {html.escape(call.from_user.full_name)}"
    if reason:
        note += f"\nالسبب: {html.escape(reason)}"
    await edit_review_message(bot, *_review_note(call, note))
    text = f"❌ لم تُقبل مساهمتك «{html.escape(c.title)}»."
    if reason:
        text += f"\n📝 السبب: {html.escape(reason)}"
    await safe_send(bot, c.user_id, text)


@router.callback_query(CtbCB.filter(F.a == "del"))
async def contrib_delete_confirm(call: CallbackQuery, callback_data: CtbCB) -> None:
    await call.message.answer(
        "⚠️ حذف هذه المساهمة نهائياً من البوت؟",
        reply_markup=markup(
            [[btn("🗑 نعم، احذف", CtbCB(a="delyes", id=callback_data.id)), btn("❌ لا", CtbCB(a="delno"))]]
        ),
    )
    await call.answer()


@router.callback_query(CtbCB.filter(F.a == "delno"))
async def contrib_delete_cancel(call: CallbackQuery) -> None:
    await show(call, texts.CANCELLED)


@router.callback_query(CtbCB.filter(F.a == "delyes"))
async def contrib_delete(call: CallbackQuery, callback_data: CtbCB, session: AsyncSession) -> None:
    c = await session.get(Contribution, callback_data.id)
    if c is not None:
        await session.delete(c)
        await session.commit()
        audit.info("admin %s deleted contribution %s", call.from_user.id, callback_data.id)
    await show(call, "✅ حُذفت المساهمة.")


@router.callback_query(AdmCB.filter(F.a == "contribs"))
async def pending_contributions(call: CallbackQuery, session: AsyncSession, bot: Bot, ctx: AppContext) -> None:
    items = list(
        (
            await session.scalars(
                select(Contribution).where(Contribution.status == PENDING).order_by(Contribution.id).limit(10)
            )
        ).all()
    )
    if not items:
        await call.answer("🎉 لا توجد مساهمات معلقة.", show_alert=True)
        return
    await call.answer()
    for c in items:
        await ctb.send_for_review(
            bot, ctx, c, await session.get(Subject, c.subject_id), await session.get(User, c.user_id),
            [call.message.chat.id],
        )
        await asyncio.sleep(0.1)
    total = await ctb.pending_count(session)
    rows = [[btn("⬇️ عرض المزيد", AdmCB(a="contribs"))]] if total > len(items) else []
    rows.append([contributions_toggle_button(ctx), btn("🔙 لوحة الإدارة", AdmCB(a="home"))])
    await call.message.answer(f"📤 عُرضت {len(items)} من {total} مساهمة معلقة.", reply_markup=markup(rows))
