"""الوظائف (مواعيد التسليم والتذكير) واستبيانات تقييم المقررات المجهولة."""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.callbacks import AsgCB, SvCB
from bot.context import AppContext
from bot.db.base import utcnow
from bot.db.models import (
    Assignment,
    Staff,
    Subject,
    SubjectStaff,
    Submission,
    Survey,
    SurveyAnswer,
    SurveyVoter,
)
from bot.keyboards import btn, markup
from bot.services import exams, official, teaching
from bot.services.notify import safe_send
from bot.services.ratelimit import bulk_limiter

log = logging.getLogger("audit")

# ---------- الوظائف ----------

OPEN, LATE_OK, CLOSED = "open", "late_ok", "closed"


def state_of(a: Assignment, now: datetime) -> str:
    if now <= a.due_at:
        return OPEN
    return LATE_OK if a.allow_late else CLOSED


def due_label(a: Assignment) -> str:
    return f"{exams.day_label(a.due_at)} {a.due_at:%H:%M}"


async def submit_work(
    session: AsyncSession, a: Assignment, user_id: int, file_id: str, file_name: str, now: datetime
) -> bool | None:
    """يحفظ التسليم أو يستبدله. يعيد None إذا أُغلق التسليم، وإلا هل هو متأخر."""
    st = state_of(a, now)
    if st == CLOSED:
        return None
    late = st == LATE_OK
    row = await session.get(Submission, (a.id, user_id))
    if row is None:
        session.add(Submission(assignment_id=a.id, user_id=user_id, tg_file_id=file_id, file_name=file_name,
                               submitted_at=utcnow(), late=late))
    else:
        row.tg_file_id, row.file_name, row.submitted_at, row.late = file_id, file_name, utcnow(), late
    await session.commit()
    return late


async def notify_assignment(bot: Bot, ctx: AppContext, a: Assignment, subject: Subject, staff: Staff) -> int:
    text = (
        f"📝 <b>وظيفة جديدة</b>\n📚 {html.escape(subject.title)}\n📌 {html.escape(a.title)}\n"
        f"⏰ التسليم: {due_label(a)}\n\n👨‍🏫 {html.escape(staff.official_name)} ✅"
    )
    kb = markup([[btn("📝 التفاصيل والتسليم", AsgCB(a="view", id=a.id))]])
    async with ctx.session_maker() as s:
        ids = await teaching.subscribers(s, subject.id, only_notifiable=False, exclude=staff.tg_id)
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text, reply_markup=kb):
            sent += 1
    return sent


async def send_assignment_reminders(bot: Bot, ctx: AppContext) -> int:
    """تذكير بمن لم يسلّم: قبل 24 ساعة، ثم قبل ساعتين من الموعد."""
    now = exams.now_local(ctx)
    sent = 0
    async with ctx.session_maker() as s:
        due = (await s.scalars(
            select(Assignment).where(Assignment.due_at > now, Assignment.due_at <= now + timedelta(hours=24))
        )).all()
        for a in due:
            left = a.due_at - now
            stage = 2 if left <= timedelta(hours=2) else 24
            if (stage == 2 and a.reminded_2) or (stage == 24 and (a.reminded_24 or a.reminded_2)):
                continue
            subject = await s.get(Subject, a.subject_id)
            if subject is None:
                continue
            done = set((await s.scalars(select(Submission.user_id).where(Submission.assignment_id == a.id))).all())
            targets = [u for u in await teaching.subscribers(s, a.subject_id, only_notifiable=False) if u not in done]
            if stage == 2:
                a.reminded_2 = a.reminded_24 = True
            else:
                a.reminded_24 = True
            hours = "ساعتين" if stage == 2 else "24 ساعة"
            text = (f"⏰ <b>تذكير: لم تسلّم بعد</b>\n📚 {html.escape(subject.title)}\n📌 {html.escape(a.title)}\n"
                    f"التسليم خلال أقل من {hours} ({due_label(a)})")
            kb = markup([[btn("📤 سلّم الآن", AsgCB(a="view", id=a.id))]])
            for uid in targets:
                await bulk_limiter.acquire()
                if await safe_send(bot, uid, text, reply_markup=kb):
                    sent += 1
        await s.commit()
    return sent


# ---------- الاستبيانات ----------

QUESTIONS = [
    "وضوح شرح المادة",
    "جودة المحتوى والمراجع",
    "الالتزام بمواعيد المحاضرات",
    "التفاعل مع أسئلة الطلاب",
    "التقييم العام للمادة",
]
TEXT_INDEX = len(QUESTIONS)
MAX_SURVEY_TEXT = 500


def voter_hash(secret: str, survey_id: int, user_id: int) -> str:
    """بصمة لا تُعكس بدون سرّ البوت. تمنع التصويت مرتين ولا تربط الإجابات بالطالب."""
    return hmac.new(secret.encode(), f"survey:{survey_id}:{user_id}".encode(), hashlib.sha256).hexdigest()


async def has_voted(session: AsyncSession, secret: str, survey_id: int, user_id: int) -> bool:
    return await session.get(SurveyVoter, (survey_id, voter_hash(secret, survey_id, user_id))) is not None


async def submit_survey(
    session: AsyncSession, secret: str, survey: Survey, user_id: int, ratings: list[int], text: str | None
) -> bool:
    """يحفظ الإجابات. يعيد False إذا شارك مسبقاً أو أُغلق الاستبيان."""
    if survey.status != "open" or len(ratings) != len(QUESTIONS) or not all(1 <= r <= 5 for r in ratings):
        return False
    session.add(SurveyVoter(survey_id=survey.id, voter_hash=voter_hash(secret, survey.id, user_id)))
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return False
    for i, r in enumerate(ratings):
        session.add(SurveyAnswer(survey_id=survey.id, question=i, rating=r))
    if text:
        session.add(SurveyAnswer(survey_id=survey.id, question=TEXT_INDEX, text=text[:MAX_SURVEY_TEXT]))
    await session.commit()
    return True


async def send_survey(bot: Bot, ctx: AppContext, survey: Survey, subject: Subject) -> int:
    text = (
        f"📊 <b>استبيان تقييم المقرر</b>\n📚 {html.escape(subject.title)}\n\n"
        "مجهول بالكامل ويستغرق دقيقة. رأيك يساعد في تحسين المادة 🙏"
    )
    kb = markup([[btn("📝 ابدأ الاستبيان", SvCB(a="go", id=survey.id))]])
    async with ctx.session_maker() as s:
        ids = await teaching.subscribers(s, subject.id, only_notifiable=False)
    sent = 0
    for uid in ids:
        await bulk_limiter.acquire()
        if await safe_send(bot, uid, text, reply_markup=kb):
            sent += 1
    return sent


async def build_results(session: AsyncSession, survey: Survey, subject: Subject) -> str:
    voters = await session.scalar(select(func.count()).select_from(SurveyVoter).where(SurveyVoter.survey_id == survey.id)) or 0
    lines = [f"📊 <b>نتائج استبيان</b> #{survey.id}\n📚 {html.escape(subject.title)}\n👥 المشاركون: {voters}\n"]
    avgs = dict((await session.execute(
        select(SurveyAnswer.question, func.avg(SurveyAnswer.rating))
        .where(SurveyAnswer.survey_id == survey.id, SurveyAnswer.rating.is_not(None))
        .group_by(SurveyAnswer.question)
    )).all())
    for i, q in enumerate(QUESTIONS):
        avg = avgs.get(i)
        lines.append(f"• {q}: <b>{avg:.2f}</b> / 5" if avg is not None else f"• {q}: —")
    comments = (await session.scalars(
        select(SurveyAnswer.text).where(SurveyAnswer.survey_id == survey.id, SurveyAnswer.question == TEXT_INDEX)
        .order_by(SurveyAnswer.id)
    )).all()
    if comments:
        lines.append("\n💬 <b>ملاحظات الطلاب</b> (مجهولة)")
        lines += [f"— {html.escape(c)}" for c in comments[:15]]
    if voters < 5:
        lines.append("\n⚠️ عدد المشاركين قليل، فالنتائج غير ممثلة بدقة.")
    return "\n".join(lines)


async def close_survey(bot: Bot, ctx: AppContext, session: AsyncSession, survey: Survey) -> str:
    """يغلق الاستبيان ويرسل النتائج للعمادة ولدكتور المادة (بعد الإغلاق فقط)."""
    survey.status = "closed"
    survey.closed_at = utcnow()
    await session.commit()
    subject = await session.get(Subject, survey.subject_id)
    text = await build_results(session, survey, subject)
    targets = set(official.review_targets(ctx))
    staff_ids = (await session.scalars(
        select(SubjectStaff.staff_id).join(Staff, Staff.tg_id == SubjectStaff.staff_id)
        .where(SubjectStaff.subject_id == survey.subject_id, Staff.role.in_(teaching.TEACHING_ROLES))
    )).all()
    for chat_id in list(targets) + list(staff_ids):
        await safe_send(bot, chat_id, text)
    log.info("survey %s closed (%s)", survey.id, subject.title if subject else "?")
    return text
