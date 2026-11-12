import pytest

from bot.drive.classify import (
    classify_section,
    classify_subject,
    guess_semester,
    natural_key,
    split_subject_name,
    year_from_semester,
)
from bot.utils.arabic import is_arabic_name, normalize, to_ascii_digits


@pytest.mark.parametrize(
    "name,expected",
    [
        ("RQITC732-قواعد معطيات 2", ("RQITC732", "قواعد معطيات 2")),
        ("RQF106- مدخل إلى البرمجة", ("RQF106", "مدخل إلى البرمجة")),
        ("RQFE1-مدخل إلى الخوارزميات", ("RQFE1", "مدخل إلى الخوارزميات")),
        ("RQITC626-تقانات الإنترنت& برمجة الوب", ("RQITC626", "تقانات الإنترنت& برمجة الوب")),
        ("مشروع التخرج", ("", "مشروع التخرج")),
    ],
)
def test_split_subject_name(name, expected):
    assert split_subject_name(name) == expected


@pytest.mark.parametrize(
    "code,semester",
    [
        ("RQITC732", 7),
        ("RQF104", 1),
        ("RQITC316", 3),
        ("RQITC940", 9),
        ("RQITE049", 10),
        ("RQU103", 1),
        ("RQFE1", None),
        ("", None),
    ],
)
def test_guess_semester(code, semester):
    assert guess_semester(code) == semester


def test_year_from_semester():
    assert [year_from_semester(s) for s in range(1, 11)] == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
    assert year_from_semester(None) is None


@pytest.mark.parametrize(
    "folder,section",
    [
        ("المحتوى العلمي للقسم النظري", "theory"),
        ("المحتوى العلمي للعملي", "practical"),
        ("توصيف المادة", "info"),
        ("سلم تصحيح دورة الفصل الثاني للعام الدراسي 2024-2025", "exams"),
        ("سلم تصحيح دورة الفصل الصيفي لعام 2024-2025", "exams"),
        ("دورات عملي", "exams"),
        ("أسئلة السنوات السابقة", "exams"),
        ("ملفات متنوعة", "general"),
    ],
)
def test_classify_section(folder, section):
    assert classify_section(folder) == section


def test_classify_subject_map_overrides_guess():
    smap = {"RQITC732": {"year": 3, "semester": 6, "name": "DB2"}}
    info = classify_subject("RQITC732", "قواعد معطيات 2", smap)
    assert info == {"year": 3, "semester": 6, "is_elective": False, "display_name": "DB2"}
    info = classify_subject("RQITE946", "برمجة تفرعية", {})
    assert info["year"] == 5 and info["semester"] == 9 and info["is_elective"]
    info = classify_subject("", "مشروع التخرج", {"مشروع التخرج": {"year": 5, "semester": 10}})
    assert info["year"] == 5


def test_natural_sort():
    names = ["10_ Joins Algorithms.pdf", "2_SQL.pdf", "1_Introduction.pdf", "111_1_Oracle_DBMS.pdf"]
    assert sorted(names, key=natural_key) == [
        "1_Introduction.pdf",
        "2_SQL.pdf",
        "10_ Joins Algorithms.pdf",
        "111_1_Oracle_DBMS.pdf",
    ]


def test_normalize_arabic():
    assert normalize("قواعد مُعطيات") == normalize("قواعد معطيات")
    assert normalize("أمن الشبكات") == normalize("امن الشبكات")
    assert normalize("مكتبة") == "مكتبه"
    assert normalize("Query_Planning") == "query planning"
    assert to_ascii_digits("٢٠٢٤١٢") == "202412"


def test_arabic_name():
    assert is_arabic_name("محمد أحمد الخطيب")
    assert not is_arabic_name("محمد أحمد")
    assert not is_arabic_name("Mohammad Ahmad Khatib")
    assert not is_arabic_name("محمد 123 الخطيب")
