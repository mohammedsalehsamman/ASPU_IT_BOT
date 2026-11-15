"""فحص أمني لملفات PDF قبل قبولها كمساهمة.

يرفض أي ملف فيه محتوى «نشط»: JavaScript، تشغيل برامج، ملفات مضمّنة، أكشن تلقائي عند الفتح…
الروابط العادية (/URI) مسموحة وتُعدّ ليراها الأدمن.

يعمل كعملية منفصلة (`python -m bot.utils.pdfscan` يقرأ الملف من stdin ويطبع JSON):
ملف مصمم ليعلّق المكتبة أو يستهلك الذاكرة يقتل العملية الفرعية فقط، لا البوت.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

MAX_PAGES = 1000
MAX_OBJECTS = 300_000
SCAN_TIMEOUT = 20.0
MEMORY_LIMIT = 200 * 1024 * 1024

# مفاتيح ممنوعة أينما ظهرت
BLOCKED_KEYS = frozenset(
    {"/JS", "/JavaScript", "/Launch", "/EmbeddedFile", "/EmbeddedFiles", "/RichMedia", "/XFA", "/AA"}
)
# أنواع أكشن ممنوعة (قيمة /S)
BLOCKED_ACTIONS = frozenset(
    {
        "/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR", "/GoToE",
        "/Rendition", "/Movie", "/Sound", "/RichMediaExecute",
    }
)

# أسباب الرفض
NOT_PDF = "not_pdf"
ENCRYPTED = "encrypted"
CORRUPT = "corrupt"
TOO_MANY_PAGES = "too_many_pages"
ACTIVE_CONTENT = "active_content"
TIMEOUT = "timeout"
ERROR = "error"


@dataclass
class ScanResult:
    ok: bool
    reason: str = ""
    detail: str = ""
    pages: int = 0
    links: int = 0


def _walk(root) -> tuple[str | None, int]:
    """يمر على كل كائن يمكن الوصول إليه من جذر الملف. يعيد (أول عنصر ممنوع، عدد الروابط)."""
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

    links = 0
    seen: set[tuple[int, int]] = set()
    stack = [root]
    visited = 0
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            ref = (obj.idnum, obj.generation)
            if ref in seen:
                continue
            seen.add(ref)
            obj = obj.get_object()
        visited += 1
        if visited > MAX_OBJECTS:
            return "too many objects", links
        if isinstance(obj, DictionaryObject):  # يشمل StreamObject (قاموس الـ stream)
            for key, value in obj.items():
                if key in BLOCKED_KEYS:
                    return key, links
                if key == "/S" and isinstance(value, NameObject):
                    if value in BLOCKED_ACTIONS:
                        return f"/S {value}", links
                    if value == "/URI":
                        links += 1
                stack.append(value)
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)
    return None, links


def scan_pdf(data: bytes) -> ScanResult:
    if b"%PDF-" not in data[:1024]:
        return ScanResult(False, NOT_PDF)
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            return ScanResult(False, ENCRYPTED)
        pages = len(reader.pages)
        if pages > MAX_PAGES:
            return ScanResult(False, TOO_MANY_PAGES, pages=pages)
        blocked, links = _walk(reader.trailer)
    except Exception as e:  # noqa: BLE001 - ملف تالف أو مصمم لكسر المكتبة
        return ScanResult(False, CORRUPT, detail=type(e).__name__)
    if blocked:
        return ScanResult(False, ACTIVE_CONTENT, detail=blocked, pages=pages, links=links)
    return ScanResult(True, pages=pages, links=links)


# ---------- التشغيل المعزول ----------

_ROOT = Path(__file__).resolve().parents[2]
_scan_lock = asyncio.Semaphore(1)  # ملف واحد في كل مرة: السيرفر صغير


def _limit_memory() -> None:  # pragma: no cover - لينكس فقط، داخل العملية الفرعية
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


async def scan_isolated(data: bytes, timeout: float = SCAN_TIMEOUT) -> ScanResult:
    async with _scan_lock:
        started = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "bot.utils.pdfscan",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=_ROOT,
            preexec_fn=_limit_memory if sys.platform != "win32" else None,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(data), timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            log.warning("pdf scan timed out after %.0fs (%s bytes)", timeout, len(data))
            return ScanResult(False, TIMEOUT)
        took = time.monotonic() - started
        try:
            result = ScanResult(**json.loads(out))
        except (ValueError, TypeError):
            log.warning("pdf scan crashed (exit %s, %s bytes)", proc.returncode, len(data))
            return ScanResult(False, ERROR)
        log.info(
            "pdf scan: ok=%s reason=%s detail=%s pages=%s links=%s size=%s took=%.1fs",
            result.ok, result.reason, result.detail, result.pages, result.links, len(data), took,
        )
        return result


def _main() -> None:  # pragma: no cover - يُختبر عبر scan_isolated
    try:
        result = scan_pdf(sys.stdin.buffer.read())
    except MemoryError:
        result = ScanResult(False, ERROR, detail="MemoryError")
    sys.stdout.write(json.dumps(asdict(result)))


if __name__ == "__main__":
    _main()
