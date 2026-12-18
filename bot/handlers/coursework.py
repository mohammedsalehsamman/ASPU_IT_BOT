"""الوظائف (الدكتور يضعها والطالب يسلّمها) واستبيانات تقييم المقررات المجهولة."""

from __future__ import annotations

import html
import logging
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import texts, views
from bot.callbacks import AsgCB, SubjCB, SvCB, TchCB
from bot.context import AppContext
from bot.db.models import (
    VISIBLE_SUBJECT,
    Assignment,
    Staff,
    Subject,
    Submission,
    Survey,
    User,
    UserSubject,
)
from bot.filters import IsApproved, IsTeacher
from bot.handlers.common import show
from bot.handlers.staff import _own_subject
from bot.keyboards import btn, chunk, markup, short
from bot.services import coursework as cw
from bot.services import exams, official, roles, teaching
from bot.services.ratelimit import bulk_limiter

log = logging.getLogger("audit")

MAX_DESC = 800
MAX_SENT_FILES = 60

teacher_router = Router(name="coursework_teacher")
teacher_router.message.filter(F.chat.type == ChatType.PRIVATE, IsTeacher())
teacher_router.callback_query.filter(IsTeacher())

student_router = Router(name="coursework_student")
student_router.message.filter(F.chat.type == ChatType.PRIVATE, IsApproved())
student_router.callback_query.filter(IsApproved())

manager_router = Router(name="survey_manager")


class Hw(StatesGroup):
    title = State()
    desc = State()
    due = State()
    late = State()


class Submit(StatesGroup):
    file = State()


class Rate(StatesGroup):
    q = State()
    text = State()


WHEN_HINT = "اكتب موعد التسليم بهذا الشكل:\n<code>20/12/2026 23:59</code>"


# ======================== الدكتور: الوظائف ========================


@teacher_router.callback_query(AsgCB.filter(F.a == "hw"))
async def hw_start(
    call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, staff: Staff, state: FSMContext
) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    await call.message.answer(await begin_hw(state, subject))
    await call.answer()


async def begin_hw(state: FSMContext, subject: Subject) -> str:
    await state.set_state(Hw.title)
    await state.update_data(sid=subject.id)
    return f"📝 وظيفة جديدة لمادة <b>{html.escape(subject.title)}</b>\nاكتب <b>عنوان</b> الوظيفة:\n/cancel للإلغاء"


@teacher_router.message(Hw.title, F.text)
async def hw_title(message: Message, state: FSMContext) -> None:
    title = " ".join(message.text.split())
    if title.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(title) > 120:
        await message.answer("⚠️ العنوان طويل (الحد 120 حرفاً).")
        return
    await state.update_data(title=title)
    await state.set_state(Hw.desc)
    await message.answer("✍️ اكتب <b>وصف</b> الوظيفة وما المطلوب (أو <code>-</code> بدون وصف):")


@teacher_router.message(Hw.desc, F.text)
async def hw_desc(message: Message, state: FSMContext) -> None:
    desc = message.text.strip()
    if desc.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(desc) > MAX_DESC:
        await message.answer(f"⚠️ الوصف طويل (الحد {MAX_DESC} حرفاً).")
        return
    await state.update_data(desc="" if desc == "-" else desc)
    await state.set_state(Hw.due)
    await message.answer(f"⏰ {WHEN_HINT}")


@teacher_router.message(Hw.due, F.text)
async def hw_due(message: Message, state: FSMContext, ctx: AppContext) -> None:
    if message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    due = exams.parse_when_text(message.text)
    if due is None:
        await message.answer(f"⚠️ لم أفهم الموعد.\n{WHEN_HINT}")
        return
    if due <= exams.now_local(ctx):
        await message.answer("⚠️ هذا الموعد مضى. اكتب موعداً قادماً.")
        return
    await state.update_data(due=due.isoformat())
    await state.set_state(Hw.late)
    await message.answer(
        "هل تسمح بالتسليم <b>بعد الموعد</b> (يُوسم «متأخر»)؟",
        reply_markup=markup([[btn("✅ نعم", AsgCB(a="late", v=1)), btn("⛔ لا، يُغلق عند الموعد", AsgCB(a="late", v=0))]]),
    )


@teacher_router.message(StateFilter(Hw.title, Hw.desc, Hw.due, Hw.late))
async def hw_text_expected(message: Message) -> None:
    await message.answer("✏️ أرسل نصاً، أو /cancel للإلغاء.")


@teacher_router.callback_query(AsgCB.filter(F.a == "late"), StateFilter(Hw.late))
async def hw_create(
    call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, staff: Staff, state: FSMContext,
    ctx: AppContext, bot: Bot,
) -> None:
    data = await state.get_data()
    await state.clear()
    subject = await _own_subject(session, staff, data.get("sid", 0))
    if subject is None or "due" not in data:
        await call.answer("انتهت صلاحية هذه الخطوة.", show_alert=True)
        return
    a = Assignment(
        subject_id=subject.id, title=data["title"], description=data.get("desc", ""),
        due_at=datetime.fromisoformat(data["due"]), allow_late=bool(callback_data.v), created_by=staff.tg_id,
    )
    session.add(a)
    await session.commit()
    log.info("staff %s created assignment %s for subject %s", staff.tg_id, a.id, subject.id)
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer(f"✅ نُشرت الوظيفة «{html.escape(a.title)}» وسيصل إشعار للمشتركين، مع تذكير قبل الموعد لمن لم يسلّم.")
    await call.answer()
    ctx.spawn(cw.notify_assignment(bot, ctx, a, subject, staff))


@teacher_router.callback_query(AsgCB.filter(F.a == "late"))
async def hw_late_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة، ابدأ من جديد.", show_alert=True)


@teacher_router.callback_query(AsgCB.filter(F.a == "tl"))
async def submissions_menu(call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, staff: Staff) -> None:
    subject = await _own_subject(session, staff, callback_data.sid)
    if subject is None:
        await call.answer("⚠️ هذه المادة غير معيّنة لك.", show_alert=True)
        return
    await show(call, *await submissions_list_view(session, subject))


async def submissions_list_view(session: AsyncSession, subject: Subject):
    items = (await session.scalars(
        select(Assignment).where(Assignment.subject_id == subject.id).order_by(Assignment.id.desc()).limit(15)
    )).all()
    rows = [[btn(short(a.title, 40), AsgCB(a="sub", id=a.id))] for a in items]
    rows.append([btn(texts.BTN_BACK, TchCB(a="sj", sid=subject.id))])
    title = f"📥 <b>{html.escape(subject.title)}</b>\n"
    return title + ("اختر الوظيفة:" if items else "📭 لا توجد وظائف بعد."), markup(rows)


async def _own_assignment(session: AsyncSession, staff: Staff, assignment_id: int) -> Assignment | None:
    a = await session.get(Assignment, assignment_id)
    if a is None or await _own_subject(session, staff, a.subject_id) is None:
        return None
    return a


@teacher_router.callback_query(AsgCB.filter(F.a == "sub"))
async def submissions_view(call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, staff: Staff) -> None:
    a = await _own_assignment(session, staff, callback_data.id)
    if a is None:
        await call.answer("⚠️ غير متاح.", show_alert=True)
        return
    rows = (await session.execute(
        select(User.full_name, Submission.late).join(Submission, Submission.user_id == User.tg_id)
        .where(Submission.assignment_id == a.id).order_by(Submission.submitted_at)
    )).all()
    subscribers = len(await teaching.subscribers(session, a.subject_id, False))
    lines = [f"📝 <b>{html.escape(a.title)}</b>\n⏰ {cw.due_label(a)}",
             f"📥 سلّم {len(rows)} من {subscribers} مشترك • متأخرون: {sum(1 for _, late in rows if late)}", ""]
    lines += [f"{'⏰' if late else '✅'} {html.escape(name)}" for name, late in rows[:60]]
    kb = markup([
        [btn("📦 أرسل لي الملفات", AsgCB(a="files", id=a.id))] if rows else [],
        [btn(texts.BTN_BACK, AsgCB(a="tl", sid=a.subject_id))],
    ])
    await show(call, "\n".join(lines), kb)


@teacher_router.callback_query(AsgCB.filter(F.a == "files"))
async def submissions_files(
    call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, staff: Staff, bot: Bot
) -> None:
    a = await _own_assignment(session, staff, callback_data.id)
    if a is None:
        await call.answer("⚠️ غير متاح.", show_alert=True)
        return
    rows = (await session.execute(
        select(User.full_name, Submission.tg_file_id, Submission.late)
        .join(Submission, Submission.user_id == User.tg_id)
        .where(Submission.assignment_id == a.id).order_by(Submission.submitted_at).limit(MAX_SENT_FILES)
    )).all()
    await call.answer(f"📦 جارٍ إرسال {len(rows)} ملف")
    for name, file_id, late in rows:
        await bulk_limiter.acquire()
        await bot.send_document(call.from_user.id, file_id, caption=f"{'⏰ متأخر • ' if late else ''}{html.escape(name)}")


# ======================== الطالب: الوظائف ========================


async def _subscribed(session: AsyncSession, user_id: int, subject_id: int) -> bool:
    return await session.get(UserSubject, (user_id, subject_id)) is not None


@student_router.callback_query(AsgCB.filter(F.a == "list"))
async def hw_list(call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, ctx: AppContext, is_admin: bool) -> None:
    subject = await views.subject_accessible(session, callback_data.sid, is_admin)
    if subject is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    now = exams.now_local(ctx)
    items = (await session.scalars(
        select(Assignment).where(Assignment.subject_id == subject.id).order_by(Assignment.due_at.desc()).limit(20)
    )).all()
    icon = {cw.OPEN: "🟢", cw.LATE_OK: "🟡", cw.CLOSED: "🔴"}
    rows = [[btn(f"{icon[cw.state_of(a, now)]} {short(a.title, 36)} • {a.due_at:%d/%m}", AsgCB(a="view", id=a.id))] for a in items]
    rows.append([btn(texts.BTN_BACK, SubjCB(id=subject.id))])
    await show(call, f"📝 <b>وظائف المادة</b>\n📚 {html.escape(subject.title)}" + ("" if items else "\n\n📭 لا وظائف."), markup(rows))


@student_router.callback_query(AsgCB.filter(F.a == "view"))
async def hw_view(call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, ctx: AppContext, is_admin: bool) -> None:
    a = await session.get(Assignment, callback_data.id)
    subject = await views.subject_accessible(session, a.subject_id, is_admin) if a else None
    if a is None or subject is None:
        await call.answer("⚠️ غير متاح.", show_alert=True)
        return
    st = cw.state_of(a, exams.now_local(ctx))
    mine = await session.get(Submission, (a.id, call.from_user.id))
    status = {cw.OPEN: "🟢 التسليم مفتوح", cw.LATE_OK: "🟡 انتهى الموعد (التسليم المتأخر مسموح)", cw.CLOSED: "🔴 أُغلق التسليم"}[st]
    lines = [f"📝 <b>{html.escape(a.title)}</b>", f"📚 {html.escape(subject.title)}", f"⏰ {cw.due_label(a)}", status]
    if a.description:
        lines += ["", html.escape(a.description)]
    lines.append("\n" + ("✅ سلّمت" + (" (متأخر)" if mine.late else "") if mine else "📭 لم تسلّم بعد"))
    rows = []
    if st != cw.CLOSED:
        rows.append([btn("🔁 أعد التسليم" if mine else "📤 سلّم الوظيفة", AsgCB(a="up", id=a.id))])
    rows.append([btn(texts.BTN_BACK, AsgCB(a="list", sid=a.subject_id))])
    await show(call, "\n".join(lines), markup(rows))


@student_router.callback_query(AsgCB.filter(F.a == "up"))
async def hw_upload_start(
    call: CallbackQuery, callback_data: AsgCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    a = await session.get(Assignment, callback_data.id)
    if a is None or cw.state_of(a, exams.now_local(ctx)) == cw.CLOSED:
        await call.answer("🔴 أُغلق التسليم.", show_alert=True)
        return
    if not await _subscribed(session, call.from_user.id, a.subject_id):
        await call.answer("📌 أضف المادة إلى «موادي» أولاً لتتمكن من التسليم.", show_alert=True)
        return
    await state.set_state(Submit.file)
    await state.update_data(aid=a.id)
    await call.message.answer(f"📤 أرسل ملف حلّك لوظيفة «{html.escape(a.title)}» كمستند (File).\n/cancel للإلغاء")
    await call.answer()


@student_router.message(Submit.file, F.document)
async def hw_upload(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext
) -> None:
    doc = message.document
    if teaching.is_blocked_file(doc.file_name):
        await message.answer("🚫 هذا النوع من الملفات غير مسموح. أرسل PDF أو مستنداً أو ضغطاً (zip).")
        return
    data = await state.get_data()
    await state.clear()
    a = await session.get(Assignment, data.get("aid", 0))
    if a is None or not await _subscribed(session, message.from_user.id, a.subject_id):
        await message.answer("⚠️ تعذر التسليم.")
        return
    late = await cw.submit_work(session, a, message.from_user.id, doc.file_id, doc.file_name or "", exams.now_local(ctx))
    if late is None:
        await message.answer("🔴 أُغلق التسليم قبل وصول ملفك.")
        return
    await message.answer("✅ وصل تسليمك" + (" (سيُوسم «متأخر»)" if late else "") + ". يمكنك إعادة التسليم قبل الإغلاق.")


@student_router.message(Submit.file)
async def hw_upload_expected(message: Message, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    await message.answer("📎 أرسل الملف كمستند (File)، أو /cancel للإلغاء.")


# ======================== الاستبيانات ========================


async def _can_manage(ctx: AppContext, session: AsyncSession, user_id: int) -> bool:
    user = await session.get(User, user_id)
    return roles.has_perm(await official.role_of(session, user_id), "survey.manage", is_admin=ctx.is_admin(user_id, user))


def survey_menu_view():
    return "📊 <b>استبيانات تقييم المقررات</b>", markup(
        [[btn("➕ استبيان جديد لمادة", SvCB(a="new"))], [btn("📋 المفتوحة / الإغلاق", SvCB(a="list"))]]
    )


@manager_router.message(Command("survey"), F.chat.type == ChatType.PRIVATE)
async def cmd_survey(message: Message, session: AsyncSession, ctx: AppContext, state: FSMContext) -> None:
    await state.clear()
    if not await _can_manage(ctx, session, message.from_user.id):
        await message.answer("⛔ هذا الأمر للعمادة ورؤساء الأقسام والإدارة فقط.")
        return
    text, kb = survey_menu_view()
    await message.answer(text, reply_markup=kb)


@manager_router.callback_query(SvCB.filter(F.a == "new"))
async def survey_year(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    buttons = [btn(name, SvCB(a="yr", v=y)) for y, name in texts.YEAR_NAMES.items()]
    await show(call, "🎓 اختر سنة المادة:", markup(chunk(buttons, 2)))


@manager_router.callback_query(SvCB.filter(F.a == "yr"))
async def survey_subjects(call: CallbackQuery, callback_data: SvCB, session: AsyncSession, ctx: AppContext) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    subjects = (await session.scalars(
        select(Subject).where(VISIBLE_SUBJECT, Subject.year == callback_data.v).order_by(Subject.semester, Subject.code)
    )).all()
    await show(call, "📚 اختر المادة:", markup([[btn(short(s.title), SvCB(a="sj", id=s.id))] for s in subjects]))


@manager_router.callback_query(SvCB.filter(F.a == "sj"))
async def survey_create(
    call: CallbackQuery, callback_data: SvCB, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    subject = await session.get(Subject, callback_data.id)
    if subject is None:
        await call.answer(texts.SUBJECT_UNAVAILABLE, show_alert=True)
        return
    open_one = await session.scalar(select(Survey.id).where(Survey.subject_id == subject.id, Survey.status == "open"))
    if open_one:
        await call.answer("📊 يوجد استبيان مفتوح لهذه المادة، أغلقه أولاً.", show_alert=True)
        return
    survey = Survey(subject_id=subject.id, created_by=call.from_user.id)
    session.add(survey)
    await session.commit()
    log.info("%s created survey %s for subject %s", call.from_user.id, survey.id, subject.id)
    await show(call, f"✅ أُنشئ الاستبيان #{survey.id} لمادة {html.escape(subject.title)} وبدأ إرساله للمشتركين.\nأغلقه من /survey لنشر النتائج.")
    ctx.spawn(cw.send_survey(bot, ctx, survey, subject))


@manager_router.callback_query(SvCB.filter(F.a == "list"))
async def survey_list(call: CallbackQuery, session: AsyncSession, ctx: AppContext) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    rows = (await session.execute(
        select(Survey.id, Subject.name).join(Subject, Subject.id == Survey.subject_id).where(Survey.status == "open")
    )).all()
    buttons = [[btn(f"🔒 إغلاق: {short(name, 34)}", SvCB(a="close", id=sid))] for sid, name in rows]
    await show(call, "📋 الاستبيانات المفتوحة:" if rows else "📭 لا استبيانات مفتوحة.", markup(buttons))


@manager_router.callback_query(SvCB.filter(F.a == "close"))
async def survey_close_confirm(call: CallbackQuery, callback_data: SvCB, session: AsyncSession, ctx: AppContext) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    await show(call, "⚠️ إغلاق الاستبيان ونشر النتائج للعمادة والدكتور؟ لا يمكن التراجع.",
               markup([[btn("🔒 نعم أغلق", SvCB(a="closeyes", id=callback_data.id)), btn("❌ لا", SvCB(a="list"))]]))


@manager_router.callback_query(SvCB.filter(F.a == "closeyes"))
async def survey_close(
    call: CallbackQuery, callback_data: SvCB, session: AsyncSession, ctx: AppContext, bot: Bot
) -> None:
    if not await _can_manage(ctx, session, call.from_user.id):
        await call.answer("⛔ غير مصرح.", show_alert=True)
        return
    survey = await session.get(Survey, callback_data.id)
    if survey is None or survey.status != "open":
        await call.answer("أُغلق مسبقاً.", show_alert=True)
        return
    await show(call, await cw.close_survey(bot, ctx, session, survey))


# ---------- الطالب يجيب ----------


def _question_kb(survey_id: int):
    return markup([[btn(str(i), SvCB(a="r", id=survey_id, v=i)) for i in range(1, 6)]])


def _question_text(index: int) -> str:
    return f"📊 <b>السؤال {index + 1} من {len(cw.QUESTIONS)}</b>\n{cw.QUESTIONS[index]}\n\n1 = ضعيف جداً … 5 = ممتاز"


@student_router.callback_query(SvCB.filter(F.a == "go"))
async def survey_start(
    call: CallbackQuery, callback_data: SvCB, session: AsyncSession, ctx: AppContext, state: FSMContext
) -> None:
    survey = await session.get(Survey, callback_data.id)
    if survey is None or survey.status != "open":
        await call.answer("🔒 هذا الاستبيان مغلق.", show_alert=True)
        return
    if not await _subscribed(session, call.from_user.id, survey.subject_id):
        await call.answer("📌 الاستبيان لمشتركي المادة فقط.", show_alert=True)
        return
    if await cw.has_voted(session, ctx.config.bot_token, survey.id, call.from_user.id):
        await call.answer("✅ شاركت في هذا الاستبيان مسبقاً، شكراً لك.", show_alert=True)
        return
    await state.set_state(Rate.q)
    await state.update_data(survey=survey.id, ratings=[])
    await call.message.answer(_question_text(0), reply_markup=_question_kb(survey.id))
    await call.answer()


@student_router.callback_query(SvCB.filter(F.a == "r"), StateFilter(Rate.q))
async def survey_rate(call: CallbackQuery, callback_data: SvCB, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("survey") != callback_data.id or not 1 <= callback_data.v <= 5:
        await call.answer("انتهت صلاحية هذه الخطوة.", show_alert=True)
        return
    ratings = [*data["ratings"], callback_data.v]
    await state.update_data(ratings=ratings)
    await call.answer()
    if len(ratings) < len(cw.QUESTIONS):
        await call.message.edit_text(_question_text(len(ratings)), reply_markup=_question_kb(callback_data.id))
        return
    await state.set_state(Rate.text)
    await call.message.edit_text("💬 أي ملاحظة إضافية؟ اكتبها (مجهولة)، أو أرسل <code>-</code> للتخطي.")


@student_router.callback_query(SvCB.filter(F.a == "r"))
async def survey_rate_stale(call: CallbackQuery) -> None:
    await call.answer("انتهت صلاحية هذه الخطوة.", show_alert=True)


@student_router.message(Rate.text, F.text)
async def survey_finish(
    message: Message, state: FSMContext, session: AsyncSession, ctx: AppContext
) -> None:
    text = message.text.strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer(texts.CANCELLED)
        return
    if len(text) > cw.MAX_SURVEY_TEXT:
        await message.answer(f"⚠️ الملاحظة طويلة (الحد {cw.MAX_SURVEY_TEXT} حرفاً).")
        return
    data = await state.get_data()
    await state.clear()
    survey = await session.get(Survey, data.get("survey", 0))
    if survey is None or not await _subscribed(session, message.from_user.id, survey.subject_id):
        await message.answer("⚠️ تعذر حفظ الإجابات.")
        return
    ok = await cw.submit_survey(
        session, ctx.config.bot_token, survey, message.from_user.id, data["ratings"], None if text == "-" else text
    )
    await message.answer("✅ شكراً لمشاركتك! إجاباتك مجهولة." if ok else "⚠️ لم تُحفظ إجاباتك (أُغلق الاستبيان أو شاركت مسبقاً).")


@student_router.message(Rate.text)
async def survey_text_expected(message: Message) -> None:
    await message.answer("✏️ اكتب نصاً أو <code>-</code> للتخطي، أو /cancel للإلغاء.")
