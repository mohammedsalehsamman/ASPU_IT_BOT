"""الأدوار الرسمية للكادر: الصلاحيات، روابط الدعوة لمرة واحدة، وتعيين المواد."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.base import utcnow
from bot.db.models import (
    APPROVED,
    BANNED,
    DEAN_ROLES,
    ROLE_ASSISTANT,
    ROLE_DEAN,
    ROLE_DOCTOR,
    ROLE_HEAD,
    ROLE_VICE_DEAN,
    STAFF_ROLES,
    Staff,
    StaffInvite,
    SubjectStaff,
    User,
)

log = logging.getLogger("audit")

INVITE_TTL_HOURS = 72

ROLE_LABELS = {
    ROLE_DEAN: "🏛 عميد الكلية",
    ROLE_VICE_DEAN: "🏛 نائب العميد",
    ROLE_HEAD: "🎖 رئيس الدائرة",
    ROLE_DOCTOR: "🎓 دكتور",
    ROLE_ASSISTANT: "🧑‍🏫 معيد / مشرف عملي",
}


def role_label(role: str | None) -> str:
    """تسمية الدور، وتسمية عامة لأي دور قديم لم يعد مستخدماً."""
    return ROLE_LABELS.get(role or "", "👤 كادر")


_DEAN_PERMS = frozenset({"staff.manage", "announce.write", "announce.approve", "reports.view", "survey.manage"})
_TEACHER_PERMS = frozenset({"material.upload", "subject.announce", "assignment.manage", "student.contact"})

# الصلاحيات الممنوحة لكل دور. الأدمن (فريق البوت) يملك كل شيء ولا يظهر هنا.
# العميد ونائبه ورئيس الدائرة بنفس الصلاحيات. أي دور غير موجود هنا بلا صلاحيات.
PERMS: dict[str, frozenset[str]] = {
    **{role: _DEAN_PERMS for role in DEAN_ROLES},
    ROLE_DOCTOR: _TEACHER_PERMS,
    ROLE_ASSISTANT: _TEACHER_PERMS,
}

# الأدوار التي تُرقّى مشرفة داخل غروب المادة المعيّنة لها
GROUP_ADMIN_ROLES = frozenset({ROLE_DOCTOR, ROLE_ASSISTANT})


# ما تستطيع أدوار العمادة دعوته وإدارته. أدوار العمادة نفسها يديرها الأدمن فقط.
MANAGER_ROLES = (ROLE_DOCTOR, ROLE_ASSISTANT)


def can_manage_role(target_role: str, *, is_admin: bool) -> bool:
    return is_admin or target_role in MANAGER_ROLES


def has_perm(role: str | None, perm: str, *, is_admin: bool = False) -> bool:
    if is_admin:
        return True
    return role is not None and perm in PERMS.get(role, frozenset())


async def get_staff(session: AsyncSession, user_id: int) -> Staff | None:
    return await session.get(Staff, user_id)


async def staff_subject_ids(session: AsyncSession, user_id: int) -> set[int]:
    rows = await session.scalars(select(SubjectStaff.subject_id).where(SubjectStaff.staff_id == user_id))
    return set(rows.all())


async def is_subject_staff(session: AsyncSession, user_id: int, subject_id: int) -> bool:
    return await session.get(SubjectStaff, (subject_id, user_id)) is not None


# ---------- الدعوات ----------


async def create_invite(session: AsyncSession, role: str, official_name: str, created_by: int) -> StaffInvite:
    if role not in STAFF_ROLES:
        raise ValueError(f"unknown role {role!r}")
    invite = StaffInvite(
        token=secrets.token_urlsafe(16),
        role=role,
        official_name=" ".join(official_name.split())[:128],
        created_by=created_by,
        expires_at=utcnow() + timedelta(hours=INVITE_TTL_HOURS),
    )
    session.add(invite)
    await session.commit()
    log.info("admin %s created %s invite for %r", created_by, role, invite.official_name)
    return invite


def invite_link(bot_username: str, token: str) -> str:
    return f"https://t.me/{bot_username}?start=staff_{token}"


class InviteError(Exception):
    """الرابط غير صالح، منتهي، أو مستخدم."""


async def redeem_invite(
    session: AsyncSession, token: str, tg_id: int, username: str | None, full_name: str
) -> Staff:
    """يربط حساب الشخص بالدور. لا يُستخدم الرابط إلا مرة واحدة."""
    invite = await session.get(StaffInvite, token)
    if invite is None or invite.used_by is not None or invite.expires_at < utcnow():
        raise InviteError("هذا الرابط غير صالح أو انتهت صلاحيته. اطلب رابطاً جديداً من الإدارة.")
    user = await session.get(User, tg_id)
    if user is not None and user.status == BANNED:
        raise InviteError("حسابك محظور من استخدام البوت.")
    if user is None:
        user = User(tg_id=tg_id, university_id="staff", year=None)
        session.add(user)
    user.username = username
    user.full_name = user.full_name or full_name
    user.status = APPROVED
    staff = await session.get(Staff, tg_id)
    if staff is None:
        staff = Staff(tg_id=tg_id, role=invite.role, official_name=invite.official_name,
                      verified_by=invite.created_by)
        session.add(staff)
    else:
        staff.role = invite.role
        staff.official_name = invite.official_name
        staff.verified_by = invite.created_by
    invite.used_by = tg_id
    await session.commit()
    log.info("staff %s (%s) joined as %s via invite by %s", tg_id, invite.official_name, invite.role,
             invite.created_by)
    return staff


# ---------- تعيين المواد ----------


async def toggle_subject(session: AsyncSession, staff_id: int, subject_id: int) -> bool:
    """يعيّن المادة للكادر أو يلغي التعيين. يعيد True إذا أصبحت معيّنة."""
    row = await session.get(SubjectStaff, (subject_id, staff_id))
    if row:
        await session.delete(row)
        await session.commit()
        return False
    session.add(SubjectStaff(subject_id=subject_id, staff_id=staff_id))
    await session.commit()
    return True


async def remove_staff(session: AsyncSession, staff_id: int) -> list[int]:
    """يحذف الكادر ويعيد أرقام المواد التي كان معيّناً لها (لسحب الإشراف من غروباتها)."""
    subjects = sorted(await staff_subject_ids(session, staff_id))
    await session.execute(delete(SubjectStaff).where(SubjectStaff.staff_id == staff_id))
    await session.execute(delete(Staff).where(Staff.tg_id == staff_id))
    await session.commit()
    return subjects
