"""قراءة ملفات CSV القادمة من Excel (عربي أو إنكليزي، بأي فاصل)."""

from __future__ import annotations

import csv
import io


def decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_table(data: bytes) -> list[list[str]]:
    """يعيد الأسطر غير الفارغة كقوائم خلايا منظفة من الفراغات."""
    text = decode_bytes(data)
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]
    return [row for row in rows if any(row)]
