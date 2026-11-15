from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, and_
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


# شروط جاهزة للاستعلامات
VISIBLE_FILE = and_(File.removed.is_(False), File.is_hidden.is_(False))
VISIBLE_FOLDER = and_(Folder.removed.is_(False), Folder.is_hidden.is_(False))
VISIBLE_SUBJECT = and_(Subject.removed.is_(False), Subject.is_visible.is_(True))
