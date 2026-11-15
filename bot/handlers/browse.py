"""تصفح المواد وتحميل الملفات (للطلاب المقبولين فقط)."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import AllCB, FileCB, FoldCB, NavCB, PageCB, SecCB, SubjCB, YearCB
from bot.context import AppContext
from bot.db.models import Favorite, File, User
from bot.filters import IsApproved
from bot.handlers.common import show
from bot.keyboards import file_actions

router = Router(name="browse")
router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
router.callback_query.filter(IsApproved())


@router.callback_query(NavCB.filter(F.to == "noop"))
async def noop(call: CallbackQuery) -> None:
    await call.answer()


@router.message(F.text == texts.BTN_SUBJECTS)
async def subjects_menu(message: Message, session: AsyncSession, db_user: User | None) -> None:
    if db_user and db_user.year in texts.YEAR_NAMES:
        text, kb = await views.year_view(session, db_user.year)
    else:
        text, kb = await views.years_view(session)
    await message.answer(text, reply_markup=kb)


@router.callback_query(NavCB.filter(F.to == "years"))
async def nav_years(call: CallbackQuery, session: AsyncSession) -> None:
    await show(call, *await views.years_view(session))


@router.callback_query(YearCB.filter())
async def nav_year(call: CallbackQuery, callback_data: YearCB, session: AsyncSession) -> None:
    await show(call, *await views.year_view(session, callback_data.year))


@router.callback_query(SubjCB.filter())
async def nav_subject(
    call: CallbackQuery, callback_data: SubjCB, session: AsyncSession, is_admin: bool, ctx: AppContext
) -> None:
    await show(
        call,
        *await views.subject_view(
            session, callback_data.id, user_id=call.from_user.id, is_admin=is_admin,
            can_contribute=ctx.settings.get_bool("contributions_open"),
        ),
    )


@router.callback_query(SecCB.filter())
async def nav_section(call: CallbackQuery, callback_data: SecCB, session: AsyncSession, is_admin: bool) -> None:
    await show(
        call,
        *await views.section_view(session, callback_data.sid, callback_data.sec, callback_data.p, is_admin=is_admin),
    )


@router.callback_query(FoldCB.filter())
async def nav_folder(call: CallbackQuery, callback_data: FoldCB, session: AsyncSession, is_admin: bool) -> None:
    await show(call, *await views.folder_view(session, callback_data.id, callback_data.p, is_admin=is_admin))


@router.callback_query(PageCB.filter(F.what == "favs"))
async def page_favs(call: CallbackQuery, callback_data: PageCB, session: AsyncSession) -> None:
    await show(call, *await views.favorites_view(session, call.from_user.id, callback_data.p))


@router.callback_query(PageCB.filter(F.what == "latest"))
async def page_latest(call: CallbackQuery, callback_data: PageCB, session: AsyncSession) -> None:
    await show(call, *await views.latest_view(session, callback_data.p))


# ---------- الملفات ----------


@router.callback_query(FileCB.filter(F.a == "g"))
async def get_file(
    call: CallbackQuery, callback_data: FileCB, ctx: AppContext, bot: Bot, is_admin: bool
) -> None:
    await call.answer("⏳ جارٍ الإرسال…")
    await ctx.delivery.send(
        bot, call.from_user.id, callback_data.id, user_id=call.from_user.id, is_admin=is_admin
    )


@router.callback_query(FileCB.filter(F.a == "f"))
async def toggle_fav(
    call: CallbackQuery, callback_data: FileCB, session: AsyncSession, is_admin: bool
) -> None:
    f = await session.get(File, callback_data.id)
    if (
        f is None
        or f.removed
        or (f.is_hidden and not is_admin)
        or await views.subject_accessible(session, f.subject_id, is_admin) is None
    ):
        await call.answer(texts.FILE_UNAVAILABLE, show_alert=True)
        return
    fav = await session.get(Favorite, (call.from_user.id, f.id))
    if fav:
        await session.delete(fav)
        is_fav = False
        await call.answer("💔 أُزيل من المفضلة")
    else:
        session.add(Favorite(user_id=call.from_user.id, file_id=f.id))
        is_fav = True
        await call.answer("⭐ أُضيف للمفضلة")
    await session.commit()
    try:
        await call.message.edit_reply_markup(reply_markup=file_actions(f.id, is_fav, is_admin, f.is_hidden))
    except Exception:  # noqa: BLE001 - الرسالة قديمة أو غير قابلة للتعديل
        pass


@router.callback_query(FileCB.filter(F.a == "h"))
async def toggle_hidden(
    call: CallbackQuery, callback_data: FileCB, session: AsyncSession, is_admin: bool
) -> None:
    if not is_admin:
        await call.answer()
        return
    f = await session.get(File, callback_data.id)
    if f is None:
        await call.answer(texts.FILE_UNAVAILABLE, show_alert=True)
        return
    f.is_hidden = not f.is_hidden
    await session.commit()
    is_fav = bool(await session.get(Favorite, (call.from_user.id, f.id)))
    await call.answer("🙈 أصبح مخفياً عن الطلاب" if f.is_hidden else "👁 أصبح ظاهراً للطلاب", show_alert=True)
    try:
        await call.message.edit_reply_markup(reply_markup=file_actions(f.id, is_fav, True, f.is_hidden))
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(AllCB.filter())
async def send_all(
    call: CallbackQuery,
    callback_data: AllCB,
    session: AsyncSession,
    ctx: AppContext,
    bot: Bot,
    is_admin: bool,
) -> None:
    ids = await views.files_for_send_all(session, callback_data, call.from_user.id, is_admin)
    if not ids:
        await call.answer("لا توجد ملفات.", show_alert=True)
        return
    user_id = call.from_user.id
    if not ctx.delivery.start_batch(user_id):
        await call.answer(texts.SEND_ALL_BUSY, show_alert=True)
        return
    await call.answer(f"📥 جارٍ إرسال {len(ids)} ملف…")

    async def job() -> None:
        try:
            sent = await ctx.delivery.send_many(bot, user_id, ids, user_id=user_id, is_admin=is_admin)
            await bot.send_message(user_id, f"✅ تم إرسال {sent} من {len(ids)} ملف.")
        finally:
            ctx.delivery.end_batch(user_id)

    ctx.spawn(job())
