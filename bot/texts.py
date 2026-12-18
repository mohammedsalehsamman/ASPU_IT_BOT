"""كل النصوص الظاهرة للمستخدم في مكان واحد لسهولة التعديل."""

from __future__ import annotations

# ---------- أزرار القائمة الرئيسية ----------
BTN_SUBJECTS = "📚 المواد"
BTN_MY = "📌 موادي"
BTN_SEARCH = "🔍 بحث"
BTN_LATEST = "🆕 آخر الإضافات"
BTN_FAVS = "⭐ المفضلة"
BTN_ACCOUNT = "👤 حسابي"
BTN_SUPPORT = "📞 تواصل مع الإدارة"
BTN_EXAMS = "📅 امتحاناتي"
BTN_COMPLAINT = "📮 شكوى / مقترح"
BTN_TIMETABLE = "🗓 برنامجي"
BTN_ADMIN = "🛠 لوحة الإدارة"

# ---------- أزرار الدكتور والمعيد ----------
BTN_T_SUBJECTS = "📚 موادي التدريسية"
BTN_T_UPLOAD = "📤 رفع محتوى"
BTN_T_ANNOUNCE = "📢 إعلان للطلاب"
BTN_T_CANCEL = "⛔ إلغاء/نقل محاضرة"
BTN_T_HW = "📝 وظيفة جديدة"
BTN_T_SUBMISSIONS = "📥 التسليمات"
BTN_T_CONTACT = "⚙️ إعدادات التواصل"
TEACHER_BUTTONS = (
    BTN_T_SUBJECTS, BTN_T_UPLOAD, BTN_T_ANNOUNCE, BTN_T_CANCEL, BTN_T_HW, BTN_T_SUBMISSIONS, BTN_T_CONTACT,
)

# ---------- أزرار العميد ونائبه ورئيس الدائرة ----------
BTN_D_ANNOUNCE = "📌 إعلان رسمي"
BTN_D_COMPLAINTS = "📮 الشكاوى"
BTN_D_STAFF = "👨‍🏫 الكادر"
BTN_D_CALENDAR = "📆 التقويم الأكاديمي"
BTN_D_SURVEYS = "📊 الاستبيانات"
BTN_D_REPORT = "📈 تقرير الآن"
DEAN_BUTTONS = (BTN_D_ANNOUNCE, BTN_D_COMPLAINTS, BTN_D_STAFF, BTN_D_CALENDAR, BTN_D_SURVEYS, BTN_D_REPORT)

BTN_BACK = "🔙 رجوع"
BTN_YEARS = "🗂 كل السنوات"
BTN_CANCEL = "❌ إلغاء"

# ---------- السنوات والفصول والأقسام ----------
YEAR_NAMES = {
    1: "السنة الأولى",
    2: "السنة الثانية",
    3: "السنة الثالثة",
    4: "السنة الرابعة",
    5: "السنة الخامسة",
}
OTHER_YEAR = "📦 مواد أخرى / غير مصنفة"


def year_label(year: int | None) -> str:
    return YEAR_NAMES.get(year or 0, "غير مصنفة")


def semester_label(semester: int | None) -> str:
    if not semester:
        return "بدون فصل محدد"
    part = "الفصل الأول" if semester % 2 == 1 else "الفصل الثاني"
    return f"{part} (ف{semester})"


SECTION_LABELS = {
    "theory": "📖 نظري",
    "practical": "🧪 عملي",
    "exams": "📝 دورات",
    "info": "📄 توصيف المادة",
    "general": "📁 ملفات عامة",
}
SECTION_ORDER = ["theory", "practical", "exams", "info", "general"]

STATUS_LABELS = {
    "pending": "⏳ قيد المراجعة",
    "approved": "✅ مقبول",
    "rejected": "❌ مرفوض",
    "banned": "🚫 محظور",
}

REJECT_REASONS = [
    "الاسم غير مطابق للرقم الجامعي",
    "الرقم الجامعي غير صحيح",
    "ليس من طلاب قسم الهندسة المعلوماتية",
    "الرقم الجامعي مسجّل بحساب آخر",
]

CONTRIB_REJECT_REASONS = [
    "الملف مكرر أو موجود مسبقاً",
    "الملف غير واضح أو ناقص",
    "الملف لا يخص هذه المادة",
    "محتوى غير مناسب",
]

# أيام الأسبوع بترتيب الأسبوع السوري (تبدأ بالسبت)
WEEKDAYS = ("sat", "sun", "mon", "tue", "wed", "thu", "fri")
WEEKDAY_NAMES = {
    "sat": "السبت", "sun": "الأحد", "mon": "الاثنين", "tue": "الثلاثاء",
    "wed": "الأربعاء", "thu": "الخميس", "fri": "الجمعة",
}
# datetime.weekday(): الاثنين = 0
WEEKDAY_BY_INDEX = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# ---------- رسائل عامة ----------
WELCOME = (
    "👋 أهلاً بك في بوت محاضرات <b>الهندسة المعلوماتية</b>\n\n"
    "📚 هنا تجد محاضرات كل المواد مرتبة حسب السنة: نظري، عملي، ودورات.\n\n"
    "🔒 البوت خاص بطلاب قسم المعلوماتية فقط، لذلك يجب تقديم طلب انتساب "
    "يتضمن اسمك الثلاثي ورقمك الجامعي وسنتك الدراسية، وستتم مراجعته من الإدارة."
)
REGISTRATION_CLOSED = "🔒 التسجيل مغلق حالياً. حاول لاحقاً أو تواصل مع الإدارة."
PENDING = "⏳ طلبك قيد المراجعة، ستصلك رسالة فور قبوله."
BANNED = "🚫 حسابك محظور من استخدام البوت."
NOT_REGISTERED = "🔒 يجب التسجيل أولاً. أرسل /start لتقديم طلب انتساب."
MAINTENANCE = "🛠 البوت تحت الصيانة حالياً، نعود قريباً."
FILE_UNAVAILABLE = "⚠️ هذا الملف لم يعد متاحاً."
DOWNLOAD_FAILED = "⚠️ تعذر تحميل الملف من Drive حالياً، حاول بعد قليل أو افتحه من الرابط:"
TOO_LARGE = "📦 الملف كبير على تيليغرام (أكثر من 50MB)، يمكنك فتحه من Drive:"
EMPTY_FILE = "📭 هذا الملف فارغ على Drive (حجمه 0)، أبلغنا الإدارة. يمكنك فتحه من هنا:"
SEARCH_PROMPT = "🔍 اكتب اسم المادة أو المحاضرة التي تبحث عنها:"
SEARCH_SHORT = "✏️ اكتب حرفين على الأقل للبحث."
NO_RESULTS = "😕 لا توجد نتائج مطابقة. جرّب كلمة أخرى."
CANCELLED = "تم الإلغاء ✅"
TOO_LONG = "⚠️ الرسالة طويلة جداً."
DAILY_LIMIT = (
    "⏳ وصلت للحد اليومي للتحميل ({limit} ملف خلال 24 ساعة).\n"
    "يتجدد الحد تلقائياً، وإذا كنت بحاجة لأكثر تواصل مع الإدارة."
)
SEND_ALL_BUSY = "⏳ ما زال الإرسال السابق يعمل، انتظر حتى ينتهي."
SUPPORT_COOLDOWN = "⏳ أرسلت رسالة قبل قليل، انتظر دقيقة قبل إرسال رسالة جديدة."
REAPPLY_WAIT = "⏳ يمكنك إعادة التقديم بعد {minutes} دقيقة."
SUBJECT_UNAVAILABLE = "⚠️ هذه المادة غير متاحة."


def approved_message(name: str) -> str:
    return (
        f"🎉 تم قبول طلبك يا <b>{name}</b>!\n\n"
        "يمكنك الآن تصفح المحاضرات من القائمة بالأسفل 👇"
    )


def rejected_message(reason: str | None) -> str:
    text = "❌ نعتذر، تم رفض طلب الانتساب."
    if reason:
        text += f"\n📝 السبب: {reason}"
    text += "\n\nيمكنك تصحيح البيانات وإعادة التقديم عبر /start"
    return text
