"""حماية الغروبات، أوامر المشرفين، صلاحيات الدكتور والمعيد، أرشفة الفصل، والوضع الليلي."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest
from aiogram.methods import (
    ApproveChatJoinRequest,
    BanChatMember,
    DeclineChatJoinRequest,
    DeleteMessage,
    PromoteChatMember,
    RestrictChatMember,
    SetChatPermissions,
    UnbanChatMember,
)
from aiogram.types import (
    Chat,
    ChatJoinRequest,
    Message,
    MessageEntity,
    MessageOriginUser,
    Update,
)
from sqlalchemy import select

from bot.callbacks import GrpCB, StaffCB
from bot.db.models import (
    APPROVED,
    CourseGroup,
    GroupMember,
    GroupWarn,
    Subject,
    User,
    UserSubject,
)
from bot.services import groups, moderation, roles
from tests.fakes import build_app, callback_update, message_update, tg_user

ADMIN = 1000
STUDENT, STUDENT2 = 2000, 2001
DOCTOR, ASSISTANT = 4000, 4100
GROUP = -1001234567890
OTHER_GROUP = -1005555
_ids = itertools.count(120_000)


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _setup(app):
    subj = await _subject(app)
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=subj.id, chat_id=GROUP, invite_link="https://t.me/+x"))
        for uid in (STUDENT, STUDENT2):
            s.add(User(tg_id=uid, full_name=f"طالب {uid}", university_id=str(uid), year=4, status=APPROVED))
            s.add(UserSubject(user_id=uid, subject_id=subj.id))
        for uid, role in ((DOCTOR, "doctor"), (ASSISTANT, "assistant")):
            inv = await roles.create_invite(s, role, f"اسم {role}", ADMIN)
            await roles.redeem_invite(s, inv.token, uid, f"u{uid}", role)
            await roles.toggle_subject(s, uid, subj.id)
        await s.commit()
    return subj


def group_update(uid, text, *, chat_id=GROUP, command=False, reply_to=None, forward=False, entities=None) -> Update:
    n = next(_ids)
    chat = Chat(id=chat_id, type="supergroup")
    ents = list(entities or [])
    if command:
        ents.append(MessageEntity(type="bot_command", offset=0, length=len(text.split()[0])))
    kwargs = {}
    if reply_to:
        kwargs["reply_to_message"] = Message(
            message_id=next(_ids), date=datetime.now(), chat=chat, from_user=tg_user(reply_to), text="x"
        )
    if forward:
        kwargs["forward_origin"] = MessageOriginUser(date=datetime.now(), sender_user=tg_user(9))
    return Update(update_id=n, message=Message(
        message_id=n, date=datetime.now(), chat=chat, from_user=tg_user(uid), text=text,
        entities=ents or None, **kwargs,
    ))


def link_text(uid, chat_id=GROUP):
    text = "شاهدوا هذا https://spam.example/x"
    return group_update(uid, text, chat_id=chat_id,
                        entities=[MessageEntity(type="url", offset=text.index("https"), length=len("https://spam.example/x"))])


def calls(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


def texts_to(app, chat_id):
    return app.session.texts_to(chat_id)


# ---------- منع الروابط والتحذيرات ----------


async def test_link_is_deleted_warned_and_third_strike_mutes(app):
    await _setup(app)
    await app.feed(link_text(STUDENT))
    assert len(calls(app, DeleteMessage)) == 1 and not calls(app, RestrictChatMember)
    assert any("(1/3)" in t and "الروابط" in t for t in texts_to(app, GROUP))
    await app.feed(link_text(STUDENT))
    await app.feed(link_text(STUDENT))
    mutes = calls(app, RestrictChatMember)
    assert len(mutes) == 1 and mutes[0].user_id == STUDENT and mutes[0].permissions.can_send_messages is False
    assert mutes[0].until_date == timedelta(hours=24)
    assert any("كُتم" in t for t in texts_to(app, GROUP))
    async with app.sm() as s:
        assert (await s.get(GroupWarn, (GROUP, STUDENT))).count == 0  # صُفّر بعد الكتم


async def test_warnings_are_per_user(app):
    await _setup(app)
    await app.feed(link_text(STUDENT))
    await app.feed(link_text(STUDENT2))
    async with app.sm() as s:
        assert (await s.get(GroupWarn, (GROUP, STUDENT))).count == 1
        assert (await s.get(GroupWarn, (GROUP, STUDENT2))).count == 1


async def test_staff_rep_and_admin_are_exempt(app):
    await _setup(app)
    for uid in (DOCTOR, ASSISTANT, ADMIN):
        await app.feed(link_text(uid))
    assert not calls(app, DeleteMessage)
    async with app.sm() as s:
        assert (await s.scalars(select(GroupWarn))).first() is None


async def test_unmanaged_group_is_ignored(app):
    await _setup(app)
    await app.feed(link_text(STUDENT, chat_id=OTHER_GROUP))
    assert not calls(app, DeleteMessage)


async def test_plain_messages_are_untouched(app):
    await _setup(app)
    await app.feed(group_update(STUDENT, "متى موعد المحاضرة القادمة؟"))
    assert not calls(app, DeleteMessage) and not texts_to(app, GROUP)


async def test_anti_link_can_be_switched_off(app):
    await _setup(app)
    await app.ctx.settings.set("group_anti_link", False)
    await app.feed(link_text(STUDENT))
    assert not calls(app, DeleteMessage)


async def test_forward_blocked_only_when_enabled(app):
    await _setup(app)
    await app.feed(group_update(STUDENT, "منقول", forward=True))
    assert not calls(app, DeleteMessage)
    await app.ctx.settings.set("group_anti_forward", True)
    await app.feed(group_update(STUDENT, "منقول", forward=True))
    assert len(calls(app, DeleteMessage)) == 1


async def test_banned_words_match_normalized_whole_words_only(app):
    await _setup(app)
    await app.ctx.settings.set("group_banned_words", "إعلان، سبام")
    await app.feed(group_update(STUDENT, "اعلان مهم للجميع"))  # همزة مختلفة
    assert len(calls(app, DeleteMessage)) == 1
    await app.feed(group_update(STUDENT, "الإعلانات الرسمية في البوت"))  # كلمة أخرى تحوي الجذر
    await app.feed(group_update(STUDENT, "كلام عادي"))
    assert len(calls(app, DeleteMessage)) == 1


# ---------- أوامر المشرفين ----------


async def test_staff_warn_mute_unmute_kick_by_reply(app):
    await _setup(app)
    async with app.sm() as s:
        await groups.record_member(s, GROUP, STUDENT)
        await s.commit()
    await app.feed(group_update(DOCTOR, "/warn", command=True, reply_to=STUDENT))
    assert any("(1/3)" in t for t in texts_to(app, GROUP))
    await app.feed(group_update(ASSISTANT, "/mute 2", command=True, reply_to=STUDENT))
    mute = calls(app, RestrictChatMember)[-1]
    assert mute.user_id == STUDENT and mute.until_date == timedelta(hours=2)
    await app.feed(group_update(DOCTOR, "/unmute", command=True, reply_to=STUDENT))
    assert calls(app, RestrictChatMember)[-1].permissions.can_send_messages is True
    await app.feed(group_update(DOCTOR, "/kick", command=True, reply_to=STUDENT))
    assert [(b.chat_id, b.user_id) for b in calls(app, BanChatMember)] == [(GROUP, STUDENT)]
    assert calls(app, UnbanChatMember)[-1].only_if_banned is True
    async with app.sm() as s:
        assert await s.get(GroupMember, (GROUP, STUDENT)) is None


async def test_students_cannot_use_moderation_commands(app):
    await _setup(app)
    for cmd in ("/warn", "/mute", "/unmute", "/kick"):
        await app.feed(group_update(STUDENT2, cmd, command=True, reply_to=STUDENT))
    assert not calls(app, RestrictChatMember) and not calls(app, BanChatMember)
    async with app.sm() as s:
        assert await s.scalar(select(GroupWarn)) is None


async def test_cannot_moderate_staff_or_admins(app):
    await _setup(app)
    await app.feed(group_update(ASSISTANT, "/kick", command=True, reply_to=DOCTOR))
    await app.feed(group_update(DOCTOR, "/mute", command=True, reply_to=ADMIN))
    assert not calls(app, BanChatMember) and not calls(app, RestrictChatMember)
    assert any("المشرفين" in t for t in texts_to(app, GROUP))


async def test_moderation_command_without_reply_explains(app):
    await _setup(app)
    await app.feed(group_update(DOCTOR, "/warn", command=True))
    assert any("بالرد" in t for t in texts_to(app, GROUP))


async def test_moderator_of_another_subject_has_no_power_here(app):
    await _setup(app)
    other = await _subject(app, "RQF104")
    async with app.sm() as s:
        inv = await roles.create_invite(s, "doctor", "د. سامر", ADMIN)
        await roles.redeem_invite(s, inv.token, 4200, "x", "x")
        await roles.toggle_subject(s, 4200, other.id)
    await app.feed(group_update(4200, "/kick", command=True, reply_to=STUDENT))
    assert not calls(app, BanChatMember)


# ---------- الدكتور والمعيد مشرفان ----------


async def test_assistant_and_doctor_both_get_full_group_admin_rights(app):
    subj = await _setup(app)
    async with app.sm() as s:  # أعد التعيين عبر الأزرار ليُرقّى
        for uid in (DOCTOR, ASSISTANT):
            await roles.toggle_subject(s, uid, subj.id)
    await app.feed(callback_update(ADMIN, StaffCB(a="tg", id=ASSISTANT, v=subj.id)))
    await app.feed(callback_update(ADMIN, StaffCB(a="tg", id=DOCTOR, v=subj.id)))
    asst_call, doc_call = calls(app, PromoteChatMember)
    assert asst_call.user_id == ASSISTANT and doc_call.user_id == DOCTOR
    for c in (asst_call, doc_call):
        assert c.can_delete_messages and c.can_restrict_members and c.can_pin_messages and c.can_invite_users


async def test_assistant_join_request_is_approved_and_promoted(app):
    await _setup(app)
    n = next(_ids)
    await app.feed(Update(update_id=n, chat_join_request=ChatJoinRequest(
        chat=Chat(id=GROUP, type="supergroup", title="g"), from_user=tg_user(ASSISTANT), user_chat_id=ASSISTANT,
        date=datetime.now())))
    assert len(calls(app, ApproveChatJoinRequest)) == 1
    promote = calls(app, PromoteChatMember)[0]
    assert promote.user_id == ASSISTANT and promote.can_delete_messages and promote.can_pin_messages


# ---------- الأرشفة ----------


async def test_archive_closes_groups_and_blocks_new_members_then_restore(app):
    await _setup(app)
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=(await _subject(app, "RQF104")).id, chat_id=-1006666, status="creating"))
        await s.commit()
    await app.feed(callback_update(ADMIN, GrpCB(a="archyes")))
    perms = calls(app, SetChatPermissions)
    assert [p.chat_id for p in perms] == [GROUP] and perms[0].permissions.can_send_messages is False
    async with app.sm() as s:
        assert (await groups.group_by_chat(s, GROUP)).status == "archived"
        assert (await groups.group_by_chat(s, -1006666)).status == "creating"  # الحجز لم يُمس
    assert any("أُرشفت" in t for t in texts_to(app, GROUP))
    # طلب انضمام بعد الأرشفة مرفوض
    n = next(_ids)
    await app.feed(Update(update_id=n, chat_join_request=ChatJoinRequest(
        chat=Chat(id=GROUP, type="supergroup", title="g"), from_user=tg_user(STUDENT), user_chat_id=STUDENT, date=datetime.now())))
    assert len(calls(app, DeclineChatJoinRequest)) == 1
    # الاستعادة
    await app.feed(callback_update(ADMIN, GrpCB(a="restore")))
    assert calls(app, SetChatPermissions)[-1].permissions.can_send_messages is True
    async with app.sm() as s:
        assert (await groups.group_by_chat(s, GROUP)).status == "active"


async def test_non_admin_cannot_archive_or_change_protection(app):
    await _setup(app)
    await app.feed(callback_update(STUDENT, GrpCB(a="archyes")))
    await app.feed(callback_update(STUDENT, GrpCB(a="tg", v=1)))
    assert not calls(app, SetChatPermissions)
    assert app.ctx.settings.get_bool("group_anti_link") is True


# ---------- الوضع الليلي ----------


async def test_night_mode_only_acts_when_enabled(app):
    await _setup(app)
    assert await moderation.night_close(app.bot, app.ctx) == 0
    assert not calls(app, SetChatPermissions)
    await app.ctx.settings.set("group_night_mode", True)
    assert await moderation.night_close(app.bot, app.ctx) == 1
    assert calls(app, SetChatPermissions)[-1].permissions.can_send_messages is False
    assert await moderation.night_open(app.bot, app.ctx) == 1
    assert calls(app, SetChatPermissions)[-1].permissions.can_send_messages is True


async def test_turning_night_mode_off_reopens_groups_immediately(app):
    await _setup(app)
    await app.ctx.settings.set("group_night_mode", True)
    await app.feed(callback_update(ADMIN, GrpCB(a="tg", v=3)))  # إيقاف
    assert app.ctx.settings.get_bool("group_night_mode") is False
    assert calls(app, SetChatPermissions)[-1].permissions.can_send_messages is True


async def test_night_mode_skips_archived_groups(app):
    subj = await _setup(app)
    async with app.sm() as s:
        (await groups.group_by_chat(s, GROUP)).status = "archived"
        await s.commit()
    await app.ctx.settings.set("group_night_mode", True)
    assert await moderation.night_close(app.bot, app.ctx) == 0
    assert subj.id


# ---------- الإعدادات ----------


async def test_admin_toggles_and_banned_words_via_ui(app):
    await app.feed(callback_update(ADMIN, GrpCB(a="tg", v=1)))
    assert app.ctx.settings.get_bool("group_anti_link") is False
    await app.feed(callback_update(ADMIN, GrpCB(a="tg", v=2)))
    assert app.ctx.settings.get_bool("group_anti_forward") is True
    await app.feed(callback_update(ADMIN, GrpCB(a="words")))
    await app.feed(message_update(ADMIN, "كلمة١، كلمة٢\nكلمة٣"))
    assert len(moderation.banned_words(app.ctx)) == 3
    await app.feed(callback_update(ADMIN, GrpCB(a="words")))
    await app.feed(message_update(ADMIN, "-"))
    assert moderation.banned_words(app.ctx) == []


def test_text_link_entity_is_detected():
    from types import SimpleNamespace

    msg = Message(message_id=1, date=datetime.now(), chat=Chat(id=1, type="supergroup"), text="اضغط هنا",
                  entities=[MessageEntity(type="text_link", offset=0, length=4, url="https://x.example")])
    ctx = SimpleNamespace(settings=SimpleNamespace(
        get_bool=lambda k: k == "group_anti_link", get=lambda k: ""))
    assert moderation.detect_violation(msg, ctx) == "الروابط الخارجية ممنوعة"
