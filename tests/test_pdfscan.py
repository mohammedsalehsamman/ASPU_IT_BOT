"""الفحص الأمني لملفات PDF: ملفات سليمة تمر، وأي محتوى نشط يُرفض مهما أُخفي."""

from __future__ import annotations

import io
import zlib

import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from bot.utils import pdfscan
from bot.utils.pdfscan import scan_isolated, scan_pdf
from tests.fakes import make_pdf


def _write(w: PdfWriter) -> bytes:
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def build_raw_pdf(action: bytes, in_object_stream: bool = False, page_extra: bytes = b"") -> bytes:
    """يبني PDF يدوياً بجدول مراجع (xref stream) صحيح.

    الكتالوج فيه /OpenAction يشير للكائن 5 (`action`). مع in_object_stream=True يوضع الكائن 5
    داخل object stream مضغوط، فلا يظهر نصه في بايتات الملف الخام إطلاقاً.
    """
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R /OpenAction 5 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] " + page_extra + b">>",
    }
    out = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}

    def add(num: int, body: bytes) -> None:
        offsets[num] = len(out)
        out.extend(b"%d 0 obj\n" % num + body + b"\nendobj\n")

    for num, body in objects.items():
        add(num, body)
    if in_object_stream:
        header = b"5 0 "
        packed = zlib.compress(header + action)
        add(4, b"<< /Type /ObjStm /N 1 /First %d /Filter /FlateDecode /Length %d >>\nstream\n"
            % (len(header), len(packed)) + packed + b"\nendstream")
    else:
        add(4, b"<< >>")
        add(5, action)

    xref_num = 6
    xref_offset = len(out)
    rows = [b"\x00\x00\x00\x00\x00\xff\xff"]
    for num in range(1, 6):
        if num == 5 and in_object_stream:
            rows.append(b"\x02" + (4).to_bytes(4, "big") + (0).to_bytes(2, "big"))
        else:
            rows.append(b"\x01" + offsets[num].to_bytes(4, "big") + (0).to_bytes(2, "big"))
    rows.append(b"\x01" + xref_offset.to_bytes(4, "big") + (0).to_bytes(2, "big"))
    data = b"".join(rows)
    out.extend(
        b"%d 0 obj\n<< /Type /XRef /Size 7 /W [1 4 2] /Root 1 0 R /Length %d >>\nstream\n"
        % (xref_num, len(data)) + data + b"\nendstream\nendobj\n"
    )
    out.extend(b"startxref\n%d\n%%%%EOF\n" % xref_offset)
    return bytes(out)


SAFE_ACTION = b"<< /S /GoTo /D [3 0 R /Fit] >>"
JS_ACTION = b"<< /S /JavaScript /JS (app.alert\\(1\\)) >>"


# ---------- ملفات سليمة ----------


def test_blank_pdf_is_safe():
    r = scan_pdf(make_pdf())
    assert r.ok and r.pages == 1 and r.links == 0


def test_links_are_allowed_and_counted():
    r = scan_pdf(make_pdf(links=("https://a.com", "https://b.com", "https://c.com")))
    assert r.ok and r.links == 3


def test_internal_open_action_is_allowed():
    assert scan_pdf(build_raw_pdf(SAFE_ACTION)).ok
    assert scan_pdf(build_raw_pdf(SAFE_ACTION, in_object_stream=True)).ok


# ---------- محتوى نشط ----------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (make_pdf(js="app.alert(1);"), ("/JavaScript", "/JS")),
        (make_pdf(attachment=True), ("/EmbeddedFiles", "/EmbeddedFile")),
        (build_raw_pdf(JS_ACTION), ("/JavaScript", "/JS")),
        (build_raw_pdf(b"<< /S /Launch /F (cmd.exe) >>"), ("/Launch",)),
        (build_raw_pdf(b"<< /S /SubmitForm /F (https://evil.example) >>"), ("/SubmitForm",)),
        (build_raw_pdf(b"<< /S /GoToR /F (other.pdf) /D [0 /Fit] >>"), ("/GoToR",)),
        (build_raw_pdf(SAFE_ACTION, page_extra=b"/AA << /O 5 0 R >> "), ("/AA",)),
    ],
)
def test_active_content_rejected(data, expected):
    r = scan_pdf(data)
    assert not r.ok and r.reason == pdfscan.ACTIVE_CONTENT
    # أول عنصر ممنوع يُصادَف (المفتاح نفسه أو «/S قيمته») حسب ترتيب المرور
    assert r.detail.removeprefix("/S ") in expected


def test_obfuscated_names_rejected():
    # /J#61vaScript = /JavaScript و /J#53 = /JS بترميز الأسماء في PDF
    data = build_raw_pdf(b"<< /S /J#61vaScript /J#53 (app.alert\\(1\\)) >>")
    assert b"/JavaScript" not in data and b"/JS " not in data
    r = scan_pdf(data)
    assert not r.ok and r.reason == pdfscan.ACTIVE_CONTENT


def test_javascript_hidden_in_compressed_object_stream_rejected():
    data = build_raw_pdf(JS_ACTION, in_object_stream=True)
    assert b"JavaScript" not in data  # لا يظهر بالبايتات الخام: فحص نصي بسيط لن يجده
    r = scan_pdf(data)
    assert not r.ok and r.reason == pdfscan.ACTIVE_CONTENT


def test_javascript_link_annotation_rejected():
    w = PdfWriter()
    w.add_blank_page(100, 100)
    action = DictionaryObject(
        {NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("x")}
    )
    annot = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Link"),
            NameObject("/A"): action,
        }
    )
    w.add_annotation(0, annot)
    assert not scan_pdf(_write(w)).ok


# ---------- ملفات غير صالحة ----------


def test_encrypted_rejected():
    w = PdfWriter()
    w.add_blank_page(100, 100)
    w.encrypt("secret")
    assert scan_pdf(_write(w)).reason == pdfscan.ENCRYPTED


def test_not_pdf_and_corrupt_rejected():
    assert scan_pdf(b"MZ\x90\x00 not a pdf").reason == pdfscan.NOT_PDF
    assert scan_pdf(b"").reason == pdfscan.NOT_PDF
    assert scan_pdf(b"%PDF-1.7\n garbage \x00\xff").reason == pdfscan.CORRUPT


# ---------- العزل ----------


async def test_isolated_scan_matches_in_process():
    safe = await scan_isolated(make_pdf(links=("https://a.com",)))
    assert safe.ok and safe.links == 1 and safe.pages == 1
    bad = await scan_isolated(build_raw_pdf(JS_ACTION, in_object_stream=True))
    assert not bad.ok and bad.reason == pdfscan.ACTIVE_CONTENT


async def test_isolated_scan_timeout_rejects_safely():
    r = await scan_isolated(make_pdf(), timeout=0.001)
    assert not r.ok and r.reason == pdfscan.TIMEOUT
    # ما زال يعمل بعدها
    assert (await scan_isolated(make_pdf())).ok
