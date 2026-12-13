"""الوظائف (إنشاء، تسليم، تذكير) واستبيانات التقييم المجهولة."""

from __future__ import annotations

from datetime import timedelta

import pytest
from aiogram.methods import SendDocument
from sqlalchemy import select

from bot.callbacks import AsgCB, SvCB
from bot.db.models import (
    APPROVED,
    Assignment,
    Subject,
    Submission,
    Survey,
    SurveyAnswer,
    SurveyVoter,
    User,
    UserSubject,
)
from bot.services import coursework as cw
from bot.services import exams, roles
from tests.fakes import build_app, callback_update, document_update, message_update

ADMIN = 1000
S1, S2, S3 = 2001, 2002, 2003
DOCTOR, OTHER_DOC, DEAN = 4000, 4001, 5000
DEAN_GROUP = -100777


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _student(app, uid, name, subject: Subject | None):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=4, status=APPROVED))
        if subject:
            s.add(UserSubject(user_id=uid, subject_id=subject.id))
        await s.commit()


async def _staff(app, uid, role, name, subject: Subject | None = None):
    async with app.sm() as s:
        inv = await roles.create_invite(s, role, name, ADMIN)
        await roles.redeem_invite(s, inv.token, uid, f"u{uid}", name)
        if subject:
            await roles.toggle_subject(s, uid, subject.id)


def texts_to(app, chat_id):
    return app.session.texts_to(chat_id)


def calls(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


async def _make_assignment(app, subj, hours=48, allow_late=False, title="الوظيفة الأولى") -> Assignment:
    async with app.sm() as s:
        a = Assignment(subject_id=subj.id, title=title, description="حل التمارين", created_by=DOCTOR,
                       due_at=exams.now_local(app.ctx) + timedelta(hours=hours), allow_late=allow_late)
        s.add(a)
        await s.commit()
        return a


async def _setup(app):
    subj = await _subject(app)
    await _staff(app, DOCTOR, "doctor", "د. أحمد الخطيب", subj)
    await _student(app, S1, "سارة محمد علي", subj)
    await _student(app, S2, "نور حسن علي", subj)
    await _student(app, S3, "غير مشترك", None)
    return subj


# ---------- إنشاء الوظيفة ----------


async def test_teacher_creates_assignment_and_subscribers_are_notified(app):
    subj = await _setup(app)
    await app.feed(callback_update(DOCTOR, AsgCB(a="hw", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "مشروع قواعد المعطيات"))
    await app.feed(message_update(DOCTOR, "صمّم مخطط ER وسلّمه PDF"))
    await app.feed(message_update(DOCTOR, "31/12/2099 23:59"))
    await app.feed(callback_update(DOCTOR, AsgCB(a="late", v=1)))
    async with app.sm() as s:
        a = await s.scalar(select(Assignment))
        assert a.title == "مشروع قواعد المعطيات" and a.allow_late is True and a.created_by == DOCTOR
        assert a.due_at.year == 2099 and a.description.startswith("صمّم")
    for uid in (S1, S2):
        assert any("وظيفة جديدة" in t and "مشروع قواعد المعطيات" in t for t in texts_to(app, uid))
    assert not texts_to(app, S3)


async def test_assignment_rejects_past_and_garbled_deadlines(app):
    subj = await _setup(app)
    await app.feed(callback_update(DOCTOR, AsgCB(a="hw", sid=subj.id)))
    await app.feed(message_update(DOCTOR, "عنوان"))
    await app.feed(message_update(DOCTOR, "-"))
    await app.feed(message_update(DOCTOR, "غداً"))
    await app.feed(message_update(DOCTOR, "01/01/2020 10:00"))
    assert any("لم أفهم" in t for t in texts_to(app, DOCTOR)) and any("مضى" in t for t in texts_to(app, DOCTOR))
    async with app.sm() as s:
        assert await s.scalar(select(Assignment)) is None


async def test_forged_hw_for_unassigned_subject_denied(app):
    subj = await _setup(app)
    other = await _subject(app, "RQF104")
    await app.feed(callback_update(DOCTOR, AsgCB(a="hw", sid=other.id)))
    await app.feed(message_update(DOCTOR, "عنوان"))
    assert not any("وظيفة جديدة" in t for t in texts_to(app, DOCTOR))
    assert subj.id != other.id


async def test_student_cannot_create_assignment(app):
    subj = await _setup(app)
    await app.feed(callback_update(S1, AsgCB(a="hw", sid=subj.id)))
    await app.feed(message_update(S1, "عنوان"))
    async with app.sm() as s:
        assert await s.scalar(select(Assignment)) is None


def test_assignment_state_machine():
    from datetime import datetime

    from bot.db.models import Assignment as A

    now = datetime(2030, 1, 1, 12, 0)
    open_a = A(due_at=now + timedelta(hours=1), allow_late=False)
    late_a = A(due_at=now - timedelta(hours=1), allow_late=True)
    closed = A(due_at=now - timedelta(hours=1), allow_late=False)
    assert cw.state_of(open_a, now) == cw.OPEN
    assert cw.state_of(late_a, now) == cw.LATE_OK
    assert cw.state_of(closed, now) == cw.CLOSED


# ---------- التسليم ----------


async def test_student_submits_and_resubmission_replaces(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj)
    await app.feed(callback_update(S1, AsgCB(a="view", id=a.id)))
    assert any("سلّم الوظيفة" in b for b in app.session.last_markup_labels())
    await app.feed(callback_update(S1, AsgCB(a="up", id=a.id)))
    await app.feed(document_update(S1, "hw1.pdf", file_id="FIRST"))
    await app.feed(callback_update(S1, AsgCB(a="up", id=a.id)))
    await app.feed(document_update(S1, "hw1-v2.pdf", file_id="SECOND"))
    async with app.sm() as s:
        rows = (await s.scalars(select(Submission))).all()
        assert len(rows) == 1 and rows[0].tg_file_id == "SECOND" and rows[0].late is False


async def test_late_submission_is_flagged_and_closed_is_rejected(app):
    subj = await _setup(app)
    late = await _make_assignment(app, subj, hours=-2, allow_late=True, title="متأخرة مسموحة")
    closed = await _make_assignment(app, subj, hours=-2, allow_late=False, title="مغلقة")
    await app.feed(callback_update(S1, AsgCB(a="up", id=late.id)))
    await app.feed(document_update(S1, "x.pdf", file_id="L"))
    await app.feed(callback_update(S1, AsgCB(a="up", id=closed.id)))
    await app.feed(document_update(S1, "y.pdf", file_id="C"))
    async with app.sm() as s:
        rows = (await s.scalars(select(Submission))).all()
        assert [(r.assignment_id, r.late) for r in rows] == [(late.id, True)]
    assert any("أُغلق" in a for a in app.session.alerts())


async def test_deadline_passing_mid_upload_closes_submission(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj)
    await app.feed(callback_update(S1, AsgCB(a="up", id=a.id)))
    async with app.sm() as s:
        row = await s.get(Assignment, a.id)
        row.due_at = exams.now_local(app.ctx) - timedelta(minutes=1)
        await s.commit()
    await app.feed(document_update(S1, "x.pdf", file_id="F"))
    async with app.sm() as s:
        assert await s.scalar(select(Submission)) is None
    assert any("أُغلق التسليم" in t for t in texts_to(app, S1))


async def test_non_subscriber_cannot_submit(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj)
    await app.feed(callback_update(S3, AsgCB(a="up", id=a.id)))
    await app.feed(document_update(S3, "x.pdf", file_id="F"))
    async with app.sm() as s:
        assert await s.scalar(select(Submission)) is None
    assert any("موادي" in a for a in app.session.alerts())


async def test_executable_submission_rejected(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj)
    await app.feed(callback_update(S1, AsgCB(a="up", id=a.id)))
    await app.feed(document_update(S1, "virus.exe", file_id="F"))
    async with app.sm() as s:
        assert await s.scalar(select(Submission)) is None


# ---------- الدكتور يرى التسليمات ----------


async def test_teacher_sees_submissions_and_receives_files(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj, hours=-1, allow_late=True)
    async with app.sm() as s:
        s.add(Submission(assignment_id=a.id, user_id=S1, tg_file_id="F1", file_name="a.pdf", late=False))
        s.add(Submission(assignment_id=a.id, user_id=S2, tg_file_id="F2", file_name="b.pdf", late=True))
        await s.commit()
    await app.feed(callback_update(DOCTOR, AsgCB(a="sub", id=a.id)))
    shown = texts_to(app, DOCTOR)[-1]
    assert "سلّم 2 من 2" in shown and "متأخرون: 1" in shown
    assert "✅ سارة محمد علي" in shown and "⏰ نور حسن علي" in shown
    await app.feed(callback_update(DOCTOR, AsgCB(a="files", id=a.id)))
    docs = calls(app, SendDocument)
    assert [(d.chat_id, d.document) for d in docs] == [(DOCTOR, "F1"), (DOCTOR, "F2")]
    assert "متأخر" in docs[1].caption


async def test_other_teacher_cannot_see_submissions_of_unassigned_subject(app):
    subj = await _setup(app)
    await _staff(app, OTHER_DOC, "doctor", "د. سامر", await _subject(app, "RQF104"))
    a = await _make_assignment(app, subj)
    async with app.sm() as s:
        s.add(Submission(assignment_id=a.id, user_id=S1, tg_file_id="F1"))
        await s.commit()
    await app.feed(callback_update(OTHER_DOC, AsgCB(a="sub", id=a.id)))
    await app.feed(callback_update(OTHER_DOC, AsgCB(a="files", id=a.id)))
    assert not calls(app, SendDocument)
    assert not any("سارة" in t for t in texts_to(app, OTHER_DOC))


# ---------- التذكير ----------


async def test_reminders_go_to_non_submitters_once_per_stage(app):
    subj = await _setup(app)
    a = await _make_assignment(app, subj, hours=20)
    async with app.sm() as s:
        s.add(Submission(assignment_id=a.id, user_id=S1, tg_file_id="F"))  # سلّم
        await s.commit()
    assert await cw.send_assignment_reminders(app.bot, app.ctx) == 1
    assert any("24 ساعة" in t for t in texts_to(app, S2))
    assert not any("تذكير" in t for t in texts_to(app, S1)) and not texts_to(app, S3)
    assert await cw.send_assignment_reminders(app.bot, app.ctx) == 0  # لا تكرار
    # يقترب الموعد: تذكير ثانٍ قبل ساعتين
    async with app.sm() as s:
        (await s.get(Assignment, a.id)).due_at = exams.now_local(app.ctx) + timedelta(minutes=90)
        await s.commit()
    assert await cw.send_assignment_reminders(app.bot, app.ctx) == 1
    assert any("ساعتين" in t for t in texts_to(app, S2))
    assert await cw.send_assignment_reminders(app.bot, app.ctx) == 0


async def test_no_reminder_for_far_or_past_deadlines(app):
    subj = await _setup(app)
    await _make_assignment(app, subj, hours=100, title="بعيدة")
    await _make_assignment(app, subj, hours=-5, title="منتهية")
    assert await cw.send_assignment_reminders(app.bot, app.ctx) == 0


# ======================== الاستبيانات ========================


async def _survey(app, subj) -> Survey:
    async with app.sm() as s:
        sv = Survey(subject_id=subj.id, created_by=ADMIN)
        s.add(sv)
        await s.commit()
        return sv


async def _answer(app, uid, survey_id, ratings, comment="-"):
    await app.feed(callback_update(uid, SvCB(a="go", id=survey_id)))
    for r in ratings:
        await app.feed(callback_update(uid, SvCB(a="r", id=survey_id, v=r)))
    await app.feed(message_update(uid, comment))


async def test_admin_creates_survey_via_buttons_and_subscribers_get_it(app):
    subj = await _setup(app)
    await app.feed(callback_update(ADMIN, SvCB(a="sj", id=subj.id)))
    async with app.sm() as s:
        sv = await s.scalar(select(Survey))
        assert sv.subject_id == subj.id and sv.status == "open"
    for uid in (S1, S2):
        assert any("استبيان تقييم المقرر" in t for t in texts_to(app, uid))
    assert not texts_to(app, S3)
    # لا استبيان ثانٍ مفتوح لنفس المادة
    await app.feed(callback_update(ADMIN, SvCB(a="sj", id=subj.id)))
    async with app.sm() as s:
        assert len((await s.scalars(select(Survey))).all()) == 1


async def test_doctor_and_student_cannot_create_survey(app):
    subj = await _setup(app)
    for uid in (DOCTOR, S1):
        await app.feed(callback_update(uid, SvCB(a="sj", id=subj.id)))
    async with app.sm() as s:
        assert await s.scalar(select(Survey)) is None


async def test_dean_can_create_survey(app):
    subj = await _setup(app)
    await _staff(app, DEAN, "dean", "أ.د. عميد")
    await app.feed(callback_update(DEAN, SvCB(a="sj", id=subj.id)))
    async with app.sm() as s:
        assert await s.scalar(select(Survey)) is not None


async def test_vote_is_stored_without_identity_and_cannot_repeat(app):
    subj = await _setup(app)
    sv = await _survey(app, subj)
    await _answer(app, S1, sv.id, [5, 4, 3, 2, 1], comment="شرح ممتاز")
    async with app.sm() as s:
        answers = (await s.scalars(select(SurveyAnswer))).all()
        assert sorted((a.question, a.rating) for a in answers if a.rating) == [(0, 5), (1, 4), (2, 3), (3, 2), (4, 1)]
        assert [a.text for a in answers if a.text] == ["شرح ممتاز"]
        voter = await s.scalar(select(SurveyVoter))
        assert str(S1) not in voter.voter_hash and len(voter.voter_hash) == 64
        # لا عمود في الإجابات يشير للطالب
        assert not any("user" in c.name for c in SurveyAnswer.__table__.columns)
    await app.feed(callback_update(S1, SvCB(a="go", id=sv.id)))
    assert any("شاركت" in a for a in app.session.alerts())
    async with app.sm() as s:
        assert len((await s.scalars(select(SurveyVoter))).all()) == 1


async def test_non_subscriber_cannot_vote(app):
    subj = await _setup(app)
    sv = await _survey(app, subj)
    await _answer(app, S3, sv.id, [5, 5, 5, 5, 5])
    async with app.sm() as s:
        assert await s.scalar(select(SurveyVoter)) is None


async def test_stale_or_forged_rating_buttons_do_nothing(app):
    subj = await _setup(app)
    sv = await _survey(app, subj)
    await app.feed(callback_update(S1, SvCB(a="r", id=sv.id, v=5)))  # بلا بدء
    await app.feed(callback_update(S1, SvCB(a="go", id=sv.id)))
    await app.feed(callback_update(S1, SvCB(a="r", id=sv.id, v=9)))  # قيمة خارج المدى
    await app.feed(callback_update(S1, SvCB(a="r", id=sv.id + 99, v=3)))  # استبيان آخر
    async with app.sm() as s:
        assert await s.scalar(select(SurveyAnswer)) is None


def test_voter_hash_depends_on_secret_and_is_stable():
    h = cw.voter_hash("secret", 1, 42)
    assert h == cw.voter_hash("secret", 1, 42)
    assert h != cw.voter_hash("other", 1, 42) and h != cw.voter_hash("secret", 2, 42) and h != cw.voter_hash("secret", 1, 43)


async def test_close_publishes_results_to_deanery_and_doctor_only_after_close(app):
    await app.ctx.settings.set("dean_group_id", DEAN_GROUP)
    subj = await _setup(app)
    sv = await _survey(app, subj)
    await _answer(app, S1, sv.id, [5, 5, 4, 4, 5], comment="<b>رائع</b>")
    await _answer(app, S2, sv.id, [3, 3, 4, 4, 3])
    assert not any("نتائج استبيان" in t for t in texts_to(app, DOCTOR))  # لا نتائج قبل الإغلاق
    await app.feed(callback_update(ADMIN, SvCB(a="closeyes", id=sv.id)))
    for chat in (DEAN_GROUP, DOCTOR):
        got = [t for t in texts_to(app, chat) if "نتائج استبيان" in t]
        assert len(got) == 1
        assert "المشاركون: 2" in got[0] and "<b>4.00</b>" in got[0]  # متوسط السؤال الأول (5+3)/2
        assert "&lt;b&gt;رائع&lt;/b&gt;" in got[0] and "غير ممثلة" in got[0]
        assert "سارة" not in got[0] and "نور" not in got[0]
    async with app.sm() as s:
        assert (await s.get(Survey, sv.id)).status == "closed"
    # بعد الإغلاق لا تُقبل إجابات جديدة
    await _student(app, 2004, "طالب متأخر", subj)
    await _answer(app, 2004, sv.id, [1, 1, 1, 1, 1])
    async with app.sm() as s:
        assert len((await s.scalars(select(SurveyVoter))).all()) == 2


async def test_other_doctor_does_not_receive_results(app):
    subj = await _setup(app)
    await _staff(app, OTHER_DOC, "doctor", "د. سامر", await _subject(app, "RQF104"))
    sv = await _survey(app, subj)
    await _answer(app, S1, sv.id, [5, 5, 5, 5, 5])
    await app.feed(callback_update(ADMIN, SvCB(a="closeyes", id=sv.id)))
    assert not any("نتائج استبيان" in t for t in texts_to(app, OTHER_DOC))


async def test_only_managers_can_close_survey(app):
    subj = await _setup(app)
    sv = await _survey(app, subj)
    for uid in (DOCTOR, S1):
        await app.feed(callback_update(uid, SvCB(a="closeyes", id=sv.id)))
    async with app.sm() as s:
        assert (await s.get(Survey, sv.id)).status == "open"
