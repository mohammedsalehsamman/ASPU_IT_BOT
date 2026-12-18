from aiogram import Router

from bot.filters import IsAdmin
from bot.handlers.admin import (
    broadcast,
    contributions,
    exams,
    panel,
    protection,
    requests,
    settings,
    staff,
    students,
    subjects,
    timetable,
)


def build_admin_router() -> Router:
    router = Router(name="admin")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())
    router.include_routers(
        requests.router,
        contributions.router,
        exams.router,
        students.router,
        subjects.router,
        broadcast.router,
        settings.router,
        staff.router,
        protection.router,
        timetable.router,
        panel.router,  # الأخير: يحوي رد الدعم والأوامر العامة
    )
    return router
