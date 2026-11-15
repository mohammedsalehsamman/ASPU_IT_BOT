from aiogram.fsm.state import State, StatesGroup


class AdminStates(StatesGroup):
    reject_reason = State()
    student_search = State()
    student_message = State()
    subject_name = State()
    broadcast_message = State()
    add_admin = State()
    storage_channel = State()
    daily_limit = State()
    roster_upload = State()
    number_input = State()
    exam_upload = State()
    exam_when = State()
    exam_place = State()
