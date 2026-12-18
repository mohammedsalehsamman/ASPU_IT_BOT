from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    and_,
)
from sqlalchemy.orm import Mapped, mapped_column

from bot.db.base import Base, utcnow

# حالات الطالب
PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
BANNED = "banned"

# الأقسام
THEORY = "theory"
PRACTICAL = "practical"
EXAMS = "exams"
INFO = "info"
GENERAL = "general"
SECTIONS = (THEORY, PRACTICAL, EXAMS, INFO, GENERAL)


class User(Base):
    __tablename__ = "users"

    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str] = mapped_column(String(128), default="")
    university_id: Mapped[str | None] = mapped_column(String(32), index=True)
    year: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=PENDING, index=True)
    reject_reason: Mapped[str | None] = mapped_column(String(256))
    is_admin: Mapped[bool] = mapped_column(default=False)
    notify_new_files: Mapped[bool] = mapped_column(default=True)
    approved_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    requested_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_active: Mapped[datetime | None] = mapped_column(DateTime, index=True)


class Subject(Base):
    __tablename__ = "subjects"

    id: Mapped[int] = mapped_column(primary_key=True)
    drive_id: Mapped[str] = mapped_column(String(64), unique=True)
    code: Mapped[str] = mapped_column(String(32), default="", index=True)
    name: Mapped[str] = mapped_column(String(256))
    display_name: Mapped[str | None] = mapped_column(String(256))
    search_name: Mapped[str] = mapped_column(String(300), default="")
    year: Mapped[int | None] = mapped_column(Integer, index=True)
    semester: Mapped[int | None] = mapped_column(Integer)
    is_elective: Mapped[bool] = mapped_column(default=False)
    is_visible: Mapped[bool] = mapped_column(default=True)
    # True = عدّل الأدمن السنة/الفصل/الاسم يدوياً فلا تغيّرها المزامنة
    manual: Mapped[bool] = mapped_column(default=False)
    removed: Mapped[bool] = mapped_column(default=False)

    @property
    def title(self) -> str:
        return self.display_name or self.name


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    drive_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(256))
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("folders.id"), index=True)
    section: Mapped[str] = mapped_column(String(16), default=GENERAL)
    # True = غيّر الأدمن القسم يدوياً
    section_locked: Mapped[bool] = mapped_column(default=False)
    is_hidden: Mapped[bool] = mapped_column(default=False)
    removed: Mapped[bool] = mapped_column(default=False)


class File(Base):
    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    drive_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(300))
    search_name: Mapped[str] = mapped_column(String(300), default="", index=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("folders.id"), index=True)
    section: Mapped[str] = mapped_column(String(16), default=GENERAL, index=True)
    mime: Mapped[str] = mapped_column(String(128), default="")
    size: Mapped[int | None] = mapped_column(BigInteger)
    drive_modified: Mapped[str | None] = mapped_column(String(40))
    drive_created: Mapped[str | None] = mapped_column(String(40), index=True)
    tg_file_id: Mapped[str | None] = mapped_column(String(256))
    is_hidden: Mapped[bool] = mapped_column(default=False)
    removed: Mapped[bool] = mapped_column(default=False)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    downloads: Mapped[int] = mapped_column(Integer, default=0)


class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.tg_id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[int] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DownloadLog(Base):
    __tablename__ = "download_logs"
    __table_args__ = (Index("ix_download_user_ts", "user_id", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger)
    # موجب = File.id (محاضرة من Drive)، سالب = -Contribution.id (مساهمة طالب).
    # الاثنان يُحسبان معاً في الحد اليومي، والربط مع File.id يتجاهل السالب تلقائياً.
    file_id: Mapped[int] = mapped_column(Integer, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class UserSubject(Base):
    """«موادي»: المواد التي اختارها الطالب (قد تكون من سنوات مختلفة)."""

    __tablename__ = "user_subjects"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.tg_id", ondelete="CASCADE"), primary_key=True
    )
    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class RosterStudent(Base):
    """قائمة الطلاب الرسمية (من ملف CSV) للقبول التلقائي."""

    __tablename__ = "roster"

    university_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(128), default="")


class Contribution(Base):
    """ملف رفعه طالب (ملخص، حل…) ويظهر للطلاب بعد موافقة الإدارة."""

    __tablename__ = "contributions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.tg_id", ondelete="CASCADE"), index=True
    )
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    file_name: Mapped[str] = mapped_column(String(256), default="")
    tg_file_id: Mapped[str] = mapped_column(String(256))
    mime: Mapped[str] = mapped_column(String(128), default="")
    size: Mapped[int | None] = mapped_column(BigInteger)
    show_name: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(String(16), default=PENDING, index=True)
    reject_reason: Mapped[str | None] = mapped_column(String(256))
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    downloads: Mapped[int] = mapped_column(Integer, default=0)


class Exam(Base):
    """موعد امتحان مادة. starts_at بالتوقيت المحلي (TIMEZONE) بدون منطقة زمنية."""

    __tablename__ = "exams"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    place: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(200), default="")
    reminded: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SupportLink(Base):
    """يربط رسالة وصلت للأدمن بالطالب الذي أرسلها، ليصل رد الأدمن إليه."""

    __tablename__ = "support_links"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger)


# الأدوار الرسمية للكادر
ROLE_DEAN = "dean"
ROLE_VICE_DEAN = "vice_dean"
ROLE_HEAD = "head"  # رئيس الدائرة
ROLE_DOCTOR = "doctor"
ROLE_ASSISTANT = "assistant"
STAFF_ROLES = (ROLE_DEAN, ROLE_VICE_DEAN, ROLE_HEAD, ROLE_DOCTOR, ROLE_ASSISTANT)
# أدوار العمادة: لوحة /dean والإعلانات الرسمية والشكاوى وإدارة الكادر
DEAN_ROLES = (ROLE_DEAN, ROLE_VICE_DEAN, ROLE_HEAD)

# حالة غروب المادة
GROUP_CREATING = "creating"
GROUP_ACTIVE = "active"
GROUP_ARCHIVED = "archived"


class Staff(Base):
    """كادر معتمد رسمياً (عميد، نائب عميد، رئيس دائرة، دكتور، معيد). يُضاف فقط برابط دعوة."""

    __tablename__ = "staff"

    tg_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.tg_id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    role: Mapped[str] = mapped_column(String(16), index=True)
    official_name: Mapped[str] = mapped_column(String(128))
    verified_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StaffInvite(Base):
    """رابط دعوة لمرة واحدة يحمل الدور والاسم الرسمي، وينتهي بعد مدة."""

    __tablename__ = "staff_invites"

    token: Mapped[str] = mapped_column(String(32), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    official_name: Mapped[str] = mapped_column(String(128))
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_by: Mapped[int | None] = mapped_column(BigInteger)


class SubjectStaff(Base):
    """ربط عضو الكادر بالمادة التي يدرّسها."""

    __tablename__ = "subject_staff"

    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff.tg_id", ondelete="CASCADE"), primary_key=True, index=True
    )


class CourseGroup(Base):
    """مجموعة تيليغرام خاصة بمادة، يديرها البوت."""

    __tablename__ = "course_groups"

    subject_id: Mapped[int] = mapped_column(
        ForeignKey("subjects.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    # رابط دعوة بخيار «طلب انضمام»: البوت يوافق تلقائياً على المشتركين بالمادة فقط
    invite_link: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default=GROUP_ACTIVE)
    created_via: Mapped[str] = mapped_column(String(16), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GroupMember(Base):
    """من دخل غروب المادة عبر البوت أو عُرف من تحديثات العضوية."""

    __tablename__ = "group_members"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False, index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# طريقة تواصل الطالب مع الكادر
CONTACT_RELAY = "relay"
CONTACT_DIRECT = "direct"
CONTACT_BOTH = "both"
CONTACT_MODES = (CONTACT_RELAY, CONTACT_DIRECT, CONTACT_BOTH)


class StaffPrefs(Base):
    """إعدادات تواصل عضو الكادر. الغياب يعني الافتراضي: عبر البوت ومفتوح."""

    __tablename__ = "staff_prefs"

    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff.tg_id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    contact_mode: Mapped[str] = mapped_column(String(8), default=CONTACT_RELAY)
    accepting: Mapped[bool] = mapped_column(default=True)


class CourseMaterial(Base):
    """محتوى رفعه الدكتور أو المعيد من البوت مباشرة (يُحفظ على تيليغرام)."""

    __tablename__ = "course_materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    uploader_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(120))
    file_name: Mapped[str] = mapped_column(String(256), default="")
    tg_file_id: Mapped[str] = mapped_column(String(256))
    mime: Mapped[str] = mapped_column(String(128), default="")
    size: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    downloads: Mapped[int] = mapped_column(Integer, default=0)


class RelayLink(Base):
    """يربط رسالة وصلت لطرف (دكتور أو طالب) بالطرف الآخر ليصله الرد، في الاتجاهين."""

    __tablename__ = "relay_links"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # من يصله الرد إذا ردّ صاحب هذه المحادثة على الرسالة
    reply_to_user: Mapped[int] = mapped_column(BigInteger)
    subject_id: Mapped[int] = mapped_column(Integer)
    # True: الرسالة وصلت لطالب (من دكتور) فرده يذهب للدكتور. False: وصلت لدكتور فرده يذهب للطالب
    to_staff: Mapped[bool] = mapped_column(default=False)


# نطاق الإعلان الرسمي
SCOPE_FACULTY = "faculty"
SCOPE_YEAR = "year"
SCOPE_SUBJECT = "subject"
ANN_PENDING = "pending"
ANN_PUBLISHED = "published"
ANN_REJECTED = "rejected"


class Announcement(Base):
    """إعلان رسمي: يُكتب ثم يعتمده العميد (أو نائبه أو رئيس الدائرة) قبل نشره للطلاب."""

    __tablename__ = "announcements"

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(8))
    target: Mapped[int] = mapped_column(Integer, default=0)  # السنة أو رقم المادة
    author_id: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default=ANN_PENDING, index=True)
    approved_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    review_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    review_message_id: Mapped[int | None] = mapped_column(BigInteger)


class Complaint(Base):
    """شكوى أو مقترح من طالب، تصل للعمادة باسمه. anonymous بقي للشكاوى القديمة فقط (قبل إلغاء الخيار)."""

    __tablename__ = "complaints"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    anonymous: Mapped[bool] = mapped_column(default=False)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)
    reply: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    review_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    review_message_id: Mapped[int | None] = mapped_column(BigInteger)


class Assignment(Base):
    """وظيفة يضعها الدكتور لمادته. due_at بالتوقيت المحلي (TIMEZONE) بدون منطقة زمنية."""

    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    allow_late: Mapped[bool] = mapped_column(default=False)
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reminded_24: Mapped[bool] = mapped_column(default=False)
    reminded_2: Mapped[bool] = mapped_column(default=False)


class Submission(Base):
    """تسليم طالب لوظيفة. تسليم واحد لكل طالب، وإعادة التسليم تستبدله."""

    __tablename__ = "submissions"

    assignment_id: Mapped[int] = mapped_column(
        ForeignKey("assignments.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.tg_id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    tg_file_id: Mapped[str] = mapped_column(String(256))
    file_name: Mapped[str] = mapped_column(String(256), default="")
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    late: Mapped[bool] = mapped_column(default=False)


class Survey(Base):
    """استبيان تقييم مقرر مجهول. الأسئلة ثابتة في الكود (survey.QUESTIONS)."""

    __tablename__ = "surveys"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(8), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)


class SurveyVoter(Base):
    """من شارك في الاستبيان (بصمة HMAC لمنع التكرار). لا رابط بينها وبين الإجابات."""

    __tablename__ = "survey_voters"

    survey_id: Mapped[int] = mapped_column(ForeignKey("surveys.id", ondelete="CASCADE"), primary_key=True)
    voter_hash: Mapped[str] = mapped_column(String(64), primary_key=True)


class SurveyAnswer(Base):
    __tablename__ = "survey_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    survey_id: Mapped[int] = mapped_column(ForeignKey("surveys.id", ondelete="CASCADE"), index=True)
    question: Mapped[int] = mapped_column(Integer)  # فهرس السؤال، والأخير نص حر
    rating: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str | None] = mapped_column(Text)


class GroupWarn(Base):
    """تحذيرات عضو في غروب مادة. عند بلوغ الحد يُكتم ويصفّر العداد."""

    __tablename__ = "group_warns"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)



# ---------- التقويم الأكاديمي ----------


class CalendarEvent(Base):
    """موعد رسمي في التقويم الأكاديمي (تسجيل، امتحانات، عطلة…). year=None = كل الكلية."""

    __tablename__ = "calendar_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    starts_on: Mapped[date] = mapped_column(Date, index=True)
    ends_on: Mapped[date | None] = mapped_column(Date)
    year: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reminded_7: Mapped[bool] = mapped_column(default=False)
    reminded_1: Mapped[bool] = mapped_column(default=False)


# ---------- البرنامج الأسبوعي ----------

SLOT_CANCELLED = "cancelled"
SLOT_MOVED = "moved"


class LectureSlot(Base):
    """محاضرة أسبوعية ثابتة. weekday: الاثنين = 0 (مثل datetime.weekday). الأوقات «HH:MM» بالتوقيت المحلي."""

    __tablename__ = "lecture_slots"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    weekday: Mapped[int] = mapped_column(Integer, index=True)
    start: Mapped[str] = mapped_column(String(5))
    end: Mapped[str] = mapped_column(String(5), default="")
    room: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(16), default="")  # نظري / عملي
    section: Mapped[str] = mapped_column(String(32), default="")  # الفئة
    lecturer: Mapped[str] = mapped_column(String(128), default="")


class SlotChange(Base):
    """تغيير لمحاضرة بتاريخ محدد فقط (إلغاء أو نقل) دون مس البرنامج الدائم."""

    __tablename__ = "slot_changes"

    slot_id: Mapped[int] = mapped_column(
        ForeignKey("lecture_slots.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    on_date: Mapped[date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(10))
    new_start: Mapped[str] = mapped_column(String(5), default="")
    new_room: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TimetableOptIn(Base):
    """طالب اشترك بالتذكير الصباحي بمحاضرات اليوم."""

    __tablename__ = "timetable_optin"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


# شروط جاهزة للاستعلامات
VISIBLE_FILE = and_(File.removed.is_(False), File.is_hidden.is_(False))
VISIBLE_FOLDER = and_(Folder.removed.is_(False), Folder.is_hidden.is_(False))
VISIBLE_SUBJECT = and_(Subject.removed.is_(False), Subject.is_visible.is_(True))
