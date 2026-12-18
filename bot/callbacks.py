"""تعريف بيانات الأزرار (callback data). كل قيمة يجب أن تبقى أقل من 64 بايت."""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


# ---------- الطالب ----------
class NavCB(CallbackData, prefix="nv"):
    to: str  # years | noop | favs | latest


class YearCB(CallbackData, prefix="yr"):
    year: int  # 0 = غير مصنفة


class SubjCB(CallbackData, prefix="sj"):
    id: int


class SecCB(CallbackData, prefix="sc"):
    sid: int
    sec: str
    p: int = 0


class FoldCB(CallbackData, prefix="fd"):
    id: int
    p: int = 0


class FileCB(CallbackData, prefix="fl"):
    a: str  # g=تحميل، f=مفضلة، h=إخفاء (أدمن)
    id: int


class AllCB(CallbackData, prefix="al"):
    kind: str  # s=قسم، f=مجلد، v=مفضلة
    id: int
    sec: str = ""


class PageCB(CallbackData, prefix="pg"):
    what: str  # favs | latest
    p: int = 0


class AccCB(CallbackData, prefix="ac"):
    a: str


class MyCB(CallbackData, prefix="my"):
    a: str  # list | edit | year | t (تبديل) | ts (تبديل من شاشة المادة)
    id: int = 0
    v: int = 0


class RegCB(CallbackData, prefix="rg"):
    a: str
    v: int = 0


class CtbCB(CallbackData, prefix="ct"):
    """مساهمات الطلاب. a: new|list|get|send|cancel (طالب)، ok|no|rs|back|del|delyes|pending (أدمن)."""

    a: str
    id: int = 0  # رقم المساهمة
    sid: int = 0  # رقم المادة
    v: int = 0
    p: int = 0


class ExamCB(CallbackData, prefix="xm"):
    a: str  # mine | year
    v: int = 0


# ---------- الأدمن ----------
class AdmCB(CallbackData, prefix="ad"):
    a: str


class ReqCB(CallbackData, prefix="rq"):
    a: str  # ok | no | rs | rc | back
    uid: int
    r: int = -1


class StuCB(CallbackData, prefix="st"):
    a: str
    uid: int = 0
    v: int = 0
    p: int = 0


class ASjCB(CallbackData, prefix="as"):
    a: str
    id: int = 0
    v: int = 0


class AFdCB(CallbackData, prefix="af"):
    a: str  # pick | set
    id: int
    v: int = 0


class BcCB(CallbackData, prefix="bc"):
    a: str
    v: int = 0


class SetCB(CallbackData, prefix="se"):
    a: str
    v: int = 0


class AExCB(CallbackData, prefix="ax"):
    """إدارة الامتحانات."""

    a: str
    id: int = 0
    v: int = 0


class StaffCB(CallbackData, prefix="sf"):
    """إدارة الكادر. a: menu|new|role|card|yr|sj|tg|del|delyes|inv"""

    a: str
    id: int = 0  # رقم حساب الكادر
    v: int = 0


class GrpCB(CallbackData, prefix="gr"):
    """غروبات المواد. a: menu|make|link|yr|sj|ok|unlink"""

    a: str
    id: int = 0  # رقم المادة
    v: int = 0  # السنة
    chat: int = 0  # رقم المجموعة (سالب)


class TchCB(CallbackData, prefix="th"):
    """كادر ومواده. طالب: list|get|msg. كادر: home|sj|up|ann|cx|mode|acc|cancel"""

    a: str
    id: int = 0  # رقم الملف أو رقم حساب الكادر حسب العملية
    sid: int = 0  # رقم المادة
    p: int = 0


class OffCB(CallbackData, prefix="of"):
    """الإعلانات الرسمية والشكاوى. a: sc|yr|sj|ok|no|cp"""

    a: str
    id: int = 0
    v: int = 0


class AsgCB(CallbackData, prefix="ag"):
    """الوظائف. كادر: hw|late|tl|sub|files. طالب: list|view|up"""

    a: str
    id: int = 0
    sid: int = 0
    v: int = 0


class SvCB(CallbackData, prefix="sv"):
    """الاستبيانات. a: new|yr|sj|go|r|close|closeyes|list"""

    a: str
    id: int = 0
    v: int = 0


class DeanCB(CallbackData, prefix="dn"):
    """لوحة العمادة. a: home|ann|cmp|c|cr|sv|rep"""

    a: str
    id: int = 0


class CalCB(CallbackData, prefix="ca"):
    """التقويم الأكاديمي. a: home|add|sc|del|delyes|ann|annyes"""

    a: str
    id: int = 0
    v: int = 0


class TtCB(CallbackData, prefix="tt"):
    """البرنامج. طالب: today|week|cal|rem. أدمن: home|up|clr|clryes. دكتور: cx|cxs|cxa"""

    a: str
    id: int = 0
    sid: int = 0
    v: int = 0
