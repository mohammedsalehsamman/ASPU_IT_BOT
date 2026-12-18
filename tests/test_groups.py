"""غروبات المواد والأدوار الرسمية: تحديثات تيليغرام وهمية عبر الـ Dispatcher الحقيقي."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta

import pytest
from aiogram.methods import (
    ApproveChatJoinRequest,
    BanChatMember,
    CreateChatInviteLink,
    DeclineChatJoinRequest,
    EditMessageText,
    PromoteChatMember,
    UnbanChatMember,
)
from aiogram.types import Chat, ChatJoinRequest, Update
from sqlalchemy import select

from bot.callbacks import AdmCB, GrpCB, MyCB, StaffCB, StuCB
from bot.db.base import utcnow
from bot.db.models import (
    APPROVED,
    ROLE_DEAN,
    ROLE_DOCTOR,
    CourseGroup,
    GroupMember,
    Staff,
    StaffInvite,
    Subject,
    SubjectStaff,
    User,
    UserSubject,
)
from bot.services import groups, roles
from tests.fakes import build_app, callback_update, message_update, tg_user

ADMIN = 1000
STUDENT = 2000
OTHER = 3000
DOCTOR = 4000
CHAT = -1001234567890
_ids = itertools.count(50_000)


@pytest.fixture
async def app(tmp_path):
    a = await build_app(str(tmp_path / "bot.db"), ADMIN)
    yield a
    await a.close()


async def _student(app, uid=STUDENT, name="سارة محمد علي"):
    async with app.sm() as s:
        s.add(User(tg_id=uid, full_name=name, university_id=str(uid), year=4, status=APPROVED, username=f"u{uid}"))
        await s.commit()


async def _subject(app, code="RQITC732") -> Subject:
    async with app.sm() as s:
        return await s.scalar(select(Subject).where(Subject.code == code))


async def _group(app, subject: Subject, chat_id=CHAT) -> None:
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=subject.id, chat_id=chat_id, invite_link="https://t.me/+abc"))
        await s.commit()


async def _subscribe(app, uid, subject) -> None:
    async with app.sm() as s:
        s.add(UserSubject(user_id=uid, subject_id=subject.id))
        await s.commit()


def join_request(uid: int, chat_id: int = CHAT) -> Update:
    n = next(_ids)
    return Update(
        update_id=n,
        chat_join_request=ChatJoinRequest(
            chat=Chat(id=chat_id, type="supergroup", title="g"),
            from_user=tg_user(uid),
            user_chat_id=uid,
            date=datetime.now(),
        ),
    )


def calls(app, kind):
    return [c for c in app.session.calls if isinstance(c, kind)]


async def _members(app, chat_id=CHAT) -> set[int]:
    async with app.sm() as s:
        return set((await s.scalars(select(GroupMember.user_id).where(GroupMember.chat_id == chat_id))).all())


class FakeCreator:
    def __init__(self, fail_for: set[str] | None = None) -> None:
        self.created: list[str] = []
        self.fail_for = fail_for or set()
        self._next = itertools.count(-1009000000000, -1)

    async def create_group(self, title: str, about: str, bot_username: str) -> int:
        if any(f in title for f in self.fail_for):
            raise RuntimeError("telegram refused")
        self.created.append(title)
        return next(self._next)


# ---------- الأدوار والدعوات ----------


async def test_invite_is_single_use_and_creates_staff(app):
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد الخطيب", ADMIN)
    await app.feed(message_update(DOCTOR, f"/start staff_{inv.token}"))
    async with app.sm() as s:
        st = await s.get(Staff, DOCTOR)
        assert st.role == ROLE_DOCTOR and st.official_name == "د. أحمد الخطيب"
        assert (await s.get(User, DOCTOR)).status == APPROVED
    # شخص آخر بنفس الرابط: مرفوض
    await app.feed(message_update(OTHER, f"/start staff_{inv.token}"))
    async with app.sm() as s:
        assert await s.get(Staff, OTHER) is None
    assert any("غير صالح" in t for t in app.session.texts_to(OTHER))


async def test_invite_expired_or_unknown_is_rejected(app):
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        row = await s.get(StaffInvite, inv.token)
        row.expires_at = utcnow() - timedelta(minutes=1)
        await s.commit()
    await app.feed(message_update(DOCTOR, f"/start staff_{inv.token}"))
    await app.feed(message_update(DOCTOR, "/start staff_nonsense"))
    async with app.sm() as s:
        assert await s.get(Staff, DOCTOR) is None


async def test_banned_user_cannot_redeem_invite(app):
    async with app.sm() as s:
        s.add(User(tg_id=DOCTOR, full_name="x", university_id="1", status="banned"))
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
    await app.feed(message_update(DOCTOR, f"/start staff_{inv.token}"))
    async with app.sm() as s:
        assert await s.get(Staff, DOCTOR) is None
        assert (await s.get(User, DOCTOR)).status == "banned"


async def test_staff_join_notifies_dean_group(app):
    await app.ctx.settings.set("dean_group_id", -100777)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DEAN, "أ.د. عميد الكلية", ADMIN)
    await app.feed(message_update(DOCTOR, f"/start staff_{inv.token}"))
    assert any("انضمام كادر معتمد" in t for t in app.session.texts_to(-100777))


def test_permissions_by_role():
    assert roles.has_perm(ROLE_DEAN, "announce.approve")
    assert not roles.has_perm(ROLE_DOCTOR, "announce.approve")
    assert roles.has_perm(ROLE_DOCTOR, "material.upload")
    assert not roles.has_perm(None, "material.upload")
    assert roles.has_perm(None, "anything", is_admin=True)


async def test_admin_invite_flow_through_buttons(app):
    await app.feed(callback_update(ADMIN, StaffCB(a="role", v=list(roles.ROLE_LABELS).index(ROLE_DOCTOR))))
    await app.feed(message_update(ADMIN, "د. سامر العلي"))
    assert any("start=staff_" in t for t in app.session.texts_to(ADMIN))
    async with app.sm() as s:
        inv = await s.scalar(select(StaffInvite))
        assert inv.role == ROLE_DOCTOR and inv.official_name == "د. سامر العلي"


# ---------- طلب الانضمام ----------


async def test_subscriber_join_request_is_approved(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    await _subscribe(app, STUDENT, subj)
    await app.feed(join_request(STUDENT))
    assert len(calls(app, ApproveChatJoinRequest)) == 1
    assert not calls(app, DeclineChatJoinRequest)
    assert await _members(app) == {STUDENT}


async def test_non_subscriber_join_request_is_declined_with_reason(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    await app.feed(join_request(STUDENT))
    assert len(calls(app, DeclineChatJoinRequest)) == 1
    assert not calls(app, ApproveChatJoinRequest)
    assert any("موادي" in t for t in app.session.texts_to(STUDENT))
    assert await _members(app) == set()


async def test_unregistered_or_banned_user_is_declined(app):
    subj = await _subject(app)
    await _group(app, subj)
    await app.feed(join_request(OTHER))  # غير مسجّل
    async with app.sm() as s:
        s.add(User(tg_id=STUDENT, full_name="x", university_id="1", status="banned"))
        s.add(UserSubject(user_id=STUDENT, subject_id=subj.id))
        await s.commit()
    await app.feed(join_request(STUDENT))
    assert len(calls(app, DeclineChatJoinRequest)) == 2
    assert not calls(app, ApproveChatJoinRequest)


async def test_join_request_for_unmanaged_chat_is_ignored(app):
    await _student(app)
    await app.feed(join_request(STUDENT, chat_id=-100555))
    assert not calls(app, ApproveChatJoinRequest) and not calls(app, DeclineChatJoinRequest)


async def test_admin_and_assigned_staff_are_always_approved(app):
    subj = await _subject(app)
    other = await _subject(app, "RQF104")
    await _group(app, subj)
    await _group(app, other, chat_id=-1001111)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "Doc")
        await roles.toggle_subject(s, DOCTOR, subj.id)
    await app.feed(join_request(ADMIN))
    await app.feed(join_request(DOCTOR))
    assert len(calls(app, ApproveChatJoinRequest)) == 2
    # الدكتور يُرقّى مشرفاً في غروب مادته فقط
    assert len(calls(app, PromoteChatMember)) == 1
    # لكنه مرفوض في غروب مادة غير معيّنة له
    await app.feed(join_request(DOCTOR, chat_id=-1001111))
    assert len(calls(app, DeclineChatJoinRequest)) == 1


async def test_archived_group_declines_everyone_but_nobody_is_kicked_by_it(app):
    subj = await _subject(app)
    await _student(app)
    await _subscribe(app, STUDENT, subj)
    async with app.sm() as s:
        s.add(CourseGroup(subject_id=subj.id, chat_id=CHAT, status="archived"))
        await s.commit()
    await app.feed(join_request(STUDENT))
    assert len(calls(app, DeclineChatJoinRequest)) == 1


# ---------- الربط مع «موادي» ----------


async def test_removing_subject_kicks_member_with_ban_then_unban(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    await _subscribe(app, STUDENT, subj)
    await app.feed(join_request(STUDENT))
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))  # إزالة
    bans, unbans = calls(app, BanChatMember), calls(app, UnbanChatMember)
    assert [(b.chat_id, b.user_id) for b in bans] == [(CHAT, STUDENT)]
    assert len(unbans) == 1 and unbans[0].only_if_banned is True
    assert await _members(app) == set()
    async with app.sm() as s:
        assert await s.get(UserSubject, (STUDENT, subj.id)) is None
    assert any("خرجت من مجموعتها" in a for a in app.session.alerts())


async def test_removing_subject_does_not_kick_non_member_or_staff(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    await _subscribe(app, STUDENT, subj)  # مشترك لكنه لم ينضم
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))
    assert not calls(app, BanChatMember)


async def test_adding_subject_shows_join_button(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))  # إضافة
    async with app.sm() as s:
        assert await s.get(UserSubject, (STUDENT, subj.id)) is not None
    buttons = [b for m in app.session.calls for kb in [getattr(m, "reply_markup", None)] if kb
               for row in kb.inline_keyboard for b in row]
    assert any(b.url == "https://t.me/+abc" for b in buttons)


async def test_join_button_hidden_when_subject_not_in_my_subjects(app):
    subj = await _subject(app)
    await _student(app)
    await _group(app, subj)
    from bot.callbacks import SubjCB

    await app.feed(callback_update(STUDENT, SubjCB(id=subj.id)))
    buttons = [b for m in app.session.calls for kb in [getattr(m, "reply_markup", None)] if kb
               for row in kb.inline_keyboard for b in row]
    assert not any(b.url for b in buttons)


async def test_ban_and_delete_kick_from_all_groups(app):
    s1, s2 = await _subject(app), await _subject(app, "RQF104")
    await _student(app)
    await _group(app, s1)
    await _group(app, s2, chat_id=-1001111)
    for subj in (s1, s2):
        await _subscribe(app, STUDENT, subj)
    await app.feed(join_request(STUDENT))
    await app.feed(join_request(STUDENT, chat_id=-1001111))
    assert await _members(app) == {STUDENT}
    await app.feed(callback_update(ADMIN, StuCB(a="ban", uid=STUDENT)))
    assert {b.chat_id for b in calls(app, BanChatMember)} == {CHAT, -1001111}
    assert await _members(app) == set() and await _members(app, -1001111) == set()

    # الحذف يطرد أيضاً
    await _student(app, OTHER, "نور حسن علي")
    await _subscribe(app, OTHER, s1)
    await app.feed(join_request(OTHER))
    before = len(calls(app, BanChatMember))
    await app.feed(callback_update(ADMIN, StuCB(a="delyes", uid=OTHER)))
    assert len(calls(app, BanChatMember)) == before + 1


async def test_reconcile_kicks_members_who_lost_the_subject(app):
    subj = await _subject(app)
    await _student(app)
    await _student(app, OTHER, "نور حسن علي")
    await _group(app, subj)
    for uid in (STUDENT, OTHER):
        await _subscribe(app, uid, subj)
        await app.feed(join_request(uid))
    # OTHER فقد المادة بدون أن يمر عبر البوت (مثلاً حذف مباشر)
    async with app.sm() as s:
        await s.delete(await s.get(UserSubject, (OTHER, subj.id)))
        await s.commit()
    kicked = await groups.reconcile(app.bot, app.ctx)
    assert kicked == 1
    assert [b.user_id for b in calls(app, BanChatMember)] == [OTHER]
    assert await _members(app) == {STUDENT}


async def test_member_updates_are_tracked(app):
    from aiogram.types import ChatMemberLeft, ChatMemberMember, ChatMemberUpdated

    subj = await _subject(app)
    await _group(app, subj)
    chat = Chat(id=CHAT, type="supergroup")
    user = tg_user(STUDENT)

    def update(new):
        n = next(_ids)
        return Update(update_id=n, chat_member=ChatMemberUpdated(
            chat=chat, from_user=user, date=datetime.now(),
            old_chat_member=ChatMemberLeft(user=user), new_chat_member=new,
        ))

    await app.feed(update(ChatMemberMember(user=user)))
    assert await _members(app) == {STUDENT}
    await app.feed(update(ChatMemberLeft(user=user)))
    assert await _members(app) == set()


# ---------- تعيين الكادر ----------


async def test_assigning_subject_promotes_in_existing_group_and_unassign_demotes(app):
    subj = await _subject(app)
    await _group(app, subj)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "Doc")
    await app.feed(callback_update(ADMIN, StaffCB(a="tg", id=DOCTOR, v=subj.id)))
    promote = calls(app, PromoteChatMember)
    assert len(promote) == 1 and promote[0].can_delete_messages is True
    async with app.sm() as s:
        assert await s.get(SubjectStaff, (subj.id, DOCTOR)) is not None
    await app.feed(callback_update(ADMIN, StaffCB(a="tg", id=DOCTOR, v=subj.id)))
    promote = calls(app, PromoteChatMember)
    assert len(promote) == 2 and promote[1].can_delete_messages is False


async def test_removing_staff_demotes_and_unassigns(app):
    subj = await _subject(app)
    await _group(app, subj)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "Doc")
        await roles.toggle_subject(s, DOCTOR, subj.id)
    await app.feed(callback_update(ADMIN, StaffCB(a="delyes", id=DOCTOR)))
    async with app.sm() as s:
        assert await s.get(Staff, DOCTOR) is None
        assert await s.get(SubjectStaff, (subj.id, DOCTOR)) is None
    assert calls(app, PromoteChatMember)[-1].can_delete_messages is False


async def test_subject_page_shows_official_staff_name(app):
    from bot import views

    subj = await _subject(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد الخطيب", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "Doc")
        await roles.toggle_subject(s, DOCTOR, subj.id)
        text, _ = await views.subject_view(s, subj.id, user_id=STUDENT)
    assert "د. أحمد الخطيب ✅" in text


# ---------- الإنشاء بالحساب المساعد ----------


async def test_create_group_for_subject_registers_group_and_link(app):
    app.ctx.group_creator = FakeCreator()
    subj = await _subject(app)
    group = await groups.create_group_for_subject(app.bot, app.ctx, subj.id)
    assert group is not None and group.chat_id < 0 and group.created_via == "userbot"
    assert group.invite_link and group.invite_link.startswith("https://t.me/+")
    link_calls = calls(app, CreateChatInviteLink)
    assert len(link_calls) == 1 and link_calls[0].creates_join_request is True
    # مرة ثانية لا تنشئ مجموعة جديدة
    again = await groups.create_group_for_subject(app.bot, app.ctx, subj.id)
    assert again.chat_id == group.chat_id and len(app.ctx.group_creator.created) == 1


async def test_failed_creation_leaves_no_reservation(app):
    app.ctx.group_creator = FakeCreator(fail_for={"RQITC732"})
    subj = await _subject(app)
    assert await groups.create_group_for_subject(app.bot, app.ctx, subj.id) is None
    async with app.sm() as s:
        assert await groups.get_group(s, subj.id) is None
    # بعد زوال العطل يمكن الإنشاء من جديد
    app.ctx.group_creator = FakeCreator()
    assert await groups.create_group_for_subject(app.bot, app.ctx, subj.id) is not None


async def test_provision_missing_creates_only_missing_groups(app):
    creator = FakeCreator(fail_for={"RQF104"})
    app.ctx.group_creator = creator
    s1 = await _subject(app)
    await _group(app, s1)  # موجود مسبقاً
    created = await groups.provision_missing(app.bot, app.ctx, delay=(0, 0))
    async with app.sm() as s:
        total = len((await s.scalars(select(Subject))).all())
        have = len((await s.scalars(select(CourseGroup))).all())
    assert created == len(creator.created)
    assert all("RQITC732" not in t for t in creator.created)
    assert have == 1 + created and created < total  # رياضيات فشلت وبقيت ناقصة


async def test_provision_is_noop_without_userbot(app):
    assert app.ctx.group_creator is None
    assert await groups.provision_missing(app.bot, app.ctx, delay=(0, 0)) == 0


async def test_subscribe_creates_missing_group_in_background(app):
    app.ctx.group_creator = FakeCreator()
    await app.feed(callback_update(ADMIN, GrpCB(a="auto")))
    subj = await _subject(app)
    await _student(app)
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))
    async with app.sm() as s:
        assert await groups.get_group(s, subj.id) is not None


async def test_subscribe_does_not_create_groups_by_default(app):
    app.ctx.group_creator = FakeCreator()
    subj = await _subject(app)
    await _student(app)
    await app.feed(callback_update(STUDENT, MyCB(a="ts", id=subj.id)))
    assert not app.ctx.group_creator.created


async def test_group_preview_and_confirmation(app, monkeypatch):
    app.ctx.group_creator = FakeCreator()
    monkeypatch.setattr(groups.random, "uniform", lambda *_: 0)
    async with app.sm() as s:
        s.add(Subject(drive_id="third", name="مادة إضافية", year=5, code="TEST"))
        await s.commit()
        ids = await groups.missing_subject_ids(s)
        assert len(ids) > 2
        first = await s.get(Subject, ids[0])
        second = await s.get(Subject, ids[1])
    await app.feed(callback_update(ADMIN, GrpCB(a="make")))
    preview = calls(app, EditMessageText)[-1]
    confirm_all = GrpCB.unpack(preview.reply_markup.inline_keyboard[0][0].callback_data)
    await app.feed(callback_update(ADMIN, AdmCB(a="staff")))
    await app.feed(callback_update(ADMIN, confirm_all))
    await app.feed(callback_update(ADMIN, GrpCB(a="pilot")))
    preview = calls(app, EditMessageText)[-1]
    assert first.title in preview.text and second.title in preview.text
    confirm = GrpCB.unpack(preview.reply_markup.inline_keyboard[0][0].callback_data)
    await app.feed(callback_update(ADMIN, confirm_all))
    assert not app.ctx.group_creator.created
    await app.feed(callback_update(ADMIN, confirm))
    await app.feed(callback_update(ADMIN, confirm))
    assert len(app.ctx.group_creator.created) == 2
    assert not app.ctx.provisioning
    async with app.sm() as s:
        assert await groups.missing_subject_ids(s) == ids[2:]


async def test_manual_link_via_buttons(app):
    subj = await _subject(app)
    await app.feed(callback_update(ADMIN, GrpCB(a="ok", id=subj.id, chat=CHAT)))
    async with app.sm() as s:
        group = await groups.get_group(s, subj.id)
        assert group.chat_id == CHAT and group.created_via == "manual" and group.invite_link


async def test_non_admin_cannot_link_group(app):
    subj = await _subject(app)
    await _student(app)
    await app.feed(callback_update(STUDENT, GrpCB(a="ok", id=subj.id, chat=CHAT)))
    async with app.sm() as s:
        assert await groups.get_group(s, subj.id) is None


async def test_non_admin_cannot_open_staff_panel_or_assign(app):
    subj = await _subject(app)
    await _student(app)
    async with app.sm() as s:
        inv = await roles.create_invite(s, ROLE_DOCTOR, "د. أحمد", ADMIN)
        await roles.redeem_invite(s, inv.token, DOCTOR, "doc", "Doc")
    await app.feed(callback_update(STUDENT, StaffCB(a="tg", id=DOCTOR, v=subj.id)))
    async with app.sm() as s:
        assert await s.get(SubjectStaff, (subj.id, DOCTOR)) is None
