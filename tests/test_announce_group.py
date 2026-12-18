"""غروب الإعلانات العامة: الضبط، من يدخله، وما يُنشر فيه (وما لا يُنشر)."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest
from aiogram.methods import (
    ApproveChatJoinRequest,
    BanChatMember,
    CopyMessage,
    CreateChatInviteLink,
    DeclineChatJoinRequest,
    SendMessage,
    SetChatPermissions,
)
from aiogram.types import Chat, ChatJoinRequest, Message, MessageEntity, Update
from sqlalchemy import select

from bot.callbacks import AdmCB, BcCB, StuCB
from bot.db.models import (
    APPROVED,
    BANNED,
    ROLE_DOCTOR,
    SCOPE_FACULTY,
    Announcement,
    CalendarEvent,
    Exam,
    Subject,
    User,
)
from bot.services import academic, exams, feed, official, roles, teaching
from bot.services.exams import now_local
from tests.fakes import build_app, callback_update, message_update, tg_user

ADMIN = 1000
STUDENT, STRANGER, BANNED_ID = 2000, 2001, 2002
DOCTOR = 4000
FEED = -1009999000111
_ids = itertools.count(300_000)


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _configure(app):
    await app.ctx.settings.set("announce_group_id", FEED)
    await app.ctx.settings.set("announce_group_link", "https://t.me/+feed")


async def _people(app):
    async with app.sm() as s:
        s.add(User(tg_id=STUDENT, full_name="سارة محمد علي", university_id="2024001", year=4, status=APPROVED))
        s.add(User(tg_id=BANNED_ID, full_name="محظور", university_id="2024002", year=4, status=BANNED))
        await s.commit()


async def _subject(app) -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == "RQITC732"))


def _group_command(uid: int, chat_id: int, text: str) -> Update:
    n = next(_ids)
    return Update(update_id=n, message=Message(
        message_id=n, date=datetime.now(), chat=Chat(id=chat_id, type="supergroup", title="g"),
        from_user=tg_user(uid), text=text,
        entities=[MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))],
    ))


def _join(uid: int, chat_id: int = FEED) -> Update:
    return Update(update_id=next(_ids), chat_join_request=ChatJoinRequest(
        chat=Chat(id=chat_id, type="supergroup", title="g"), from_user=tg_user(uid), user_chat_id=uid,
        date=datetime.now()))


def _calls(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


def _feed_posts(app) -> list[str]:
    return [c.text for c in _calls(app, SendMessage) if c.chat_id == FEED]


# ---------- الضبط ----------


async def test_admin_sets_group_inside_it(app):
    await app.feed(_group_command(ADMIN, FEED, "/set_announce_group"))
    assert app.ctx.announce_group_id == FEED and app.ctx.announce_group_link
    link = _calls(app, CreateChatInviteLink)[-1]
    assert link.chat_id == FEED and link.creates_join_request is True
    perms = _calls(app, SetChatPermissions)[-1]
    assert perms.chat_id == FEED and perms.permissions.can_send_messages is False
    assert any("تم اعتماد هذا الغروب" in t for t in app.session.texts_to(FEED))


async def test_non_admin_cannot_set_group_and_private_chat_is_refused(app):
    await _people(app)
    await app.feed(_group_command(STUDENT, FEED, "/set_announce_group"))
    assert not app.ctx.announce_group_id
    await app.feed(message_update(ADMIN, "/set_announce_group"))
    assert not app.ctx.announce_group_id and "داخل غروب" in app.session.texts_to(ADMIN)[-1]


async def test_admin_group_cannot_double_as_announce_group(app):
    await app.ctx.settings.set("admin_group_id", FEED)
    await app.feed(_group_command(ADMIN, FEED, "/set_announce_group"))
    assert not app.ctx.announce_group_id


# ---------- الدخول ----------


async def test_only_approved_users_and_staff_can_join(app):
    await _configure(app)
    await _people(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "د. أحمد")
    for uid in (STUDENT, DOCTOR, ADMIN, STRANGER, BANNED_ID):
        await app.feed(_join(uid))
    approved = {c.user_id for c in _calls(app, ApproveChatJoinRequest)}
    declined = {c.user_id for c in _calls(app, DeclineChatJoinRequest)}
    assert approved == {STUDENT, DOCTOR, ADMIN} and declined == {STRANGER, BANNED_ID}
    assert any("المسجلين في البوت" in t for t in app.session.texts_to(STRANGER))


async def test_join_requests_elsewhere_are_not_handled_as_feed(app):
    await _configure(app)
    await _people(app)
    await app.feed(_join(STUDENT, chat_id=-100777))  # غروب لا يديره البوت
    assert not _calls(app, ApproveChatJoinRequest) and not _calls(app, DeclineChatJoinRequest)


async def test_banning_a_student_kicks_them_from_the_feed(app):
    await _configure(app)
    await _people(app)
    await app.feed(callback_update(ADMIN, StuCB(a="ban", uid=STUDENT)))
    assert any(c.chat_id == FEED and c.user_id == STUDENT for c in _calls(app, BanChatMember))


# ---------- ما يُنشر ----------


async def test_official_doctor_calendar_and_exam_announcements_reach_the_feed(app):
    await _configure(app)
    await _people(app)
    subj = await _subject(app)
    async with app.sm() as s:
        ann = Announcement(scope=SCOPE_FACULTY, author_id=ADMIN, text="تعطيل الدوام يوم الخميس")
        s.add(ann)
        await s.flush()
        await official.publish(app.bot, app.ctx, s, ann, ADMIN)
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد الخطيب", ADMIN)
        staff = await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "د. أحمد")
        today = now_local(app.ctx).date()
        s.add(CalendarEvent(title="بدء التسجيل", starts_on=today + timedelta(days=3), created_by=ADMIN))
        s.add(Exam(subject_id=subj.id, starts_at=datetime.combine(today + timedelta(days=5), datetime.min.time())
                   + timedelta(hours=10), place="قاعة 3"))
        await s.commit()
    await app.feed(message_update(ADMIN, "/start"))  # ينتظر مهام الخلفية (نشر الإعلان)
    await teaching.announce(app.bot, app.ctx, subj, staff, "cancel", "محاضرة الأحد ملغاة")
    await academic.announce_calendar(app.bot, app.ctx)
    await exams.announce_schedule(app.bot, app.ctx)
    posts = "\n---\n".join(_feed_posts(app))
    assert "تعطيل الدوام يوم الخميس" in posts
    assert "محاضرة الأحد ملغاة" in posts and subj.title in posts
    assert "بدء التسجيل" in posts
    assert "جدول الامتحانات" in posts and "قاعة 3" in posts
    assert "<b>" in posts and "سارة" not in posts  # لا بيانات شخصية في الغروب


async def test_admin_broadcast_does_not_reach_the_feed(app):
    await _configure(app)
    await _people(app)
    await app.feed(callback_update(ADMIN, BcCB(a="t", v=0)))
    await app.feed(message_update(ADMIN, "إذاعة خاصة بالطلاب"))
    await app.feed(callback_update(ADMIN, BcCB(a="go")))
    assert any(c.chat_id == STUDENT for c in _calls(app, CopyMessage))
    assert not any(c.chat_id == FEED for c in _calls(app, CopyMessage)) and not _feed_posts(app)


async def test_nothing_is_posted_when_not_configured(app):
    subj = await _subject(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        staff = await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "د. أحمد")
    await teaching.announce(app.bot, app.ctx, subj, staff, "ann", "إعلان")
    assert await feed.post(app.bot, app.ctx, "x") is False
    assert not any(c.chat_id == FEED for c in _calls(app, SendMessage))


def test_long_text_is_split_on_paragraphs():
    text = "\n\n".join(f"فقرة {i} " + "س" * 300 for i in range(40))
    parts = feed._chunks(text)
    assert len(parts) > 1 and all(len(p) <= feed.MAX_MESSAGE for p in parts)
    assert "\n\n".join(parts) == text


# ---------- وصول الطلاب للرابط ----------


async def test_join_button_in_account_and_link_sent_to_students_only(app):
    await _configure(app)
    await _people(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "د. أحمد")
    await app.feed(message_update(STUDENT, "👤 حسابي"))
    assert feed.JOIN_BUTTON in app.session.last_markup_labels()
    await app.feed(callback_update(ADMIN, AdmCB(a="feedyes")))
    got = {c.chat_id for c in _calls(app, SendMessage) if c.text and "غروب الإعلانات العامة للكلية" in c.text}
    assert STUDENT in got and BANNED_ID not in got and DOCTOR not in got  # لا المحظور ولا الكادر


async def test_approval_message_includes_join_button(app):
    await _configure(app)
    from bot.services.approval import approve_user

    async with app.sm() as s:
        user = User(tg_id=STRANGER, full_name="طالب جديد", university_id="2024009", year=1, status="pending")
        s.add(user)
        await s.flush()
        await approve_user(app.bot, user, ADMIN, app.ctx)
        await s.commit()
    msgs = [c for c in _calls(app, SendMessage) if c.chat_id == STRANGER]
    assert any(c.reply_markup and feed.JOIN_BUTTON in [b.text for r in c.reply_markup.inline_keyboard for b in r]
               for c in msgs if hasattr(c.reply_markup, "inline_keyboard"))

