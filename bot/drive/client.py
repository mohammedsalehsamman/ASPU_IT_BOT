"""عميل Google Drive API v3 يعمل بمفتاح API فقط (للمجلدات المشاركة بالرابط)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import PurePath

import httpx

log = logging.getLogger(__name__)

API_URL = "https://www.googleapis.com/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
# ملفات Google الأصلية تُصدَّر كـ PDF
EXPORTABLE_MIMES = {
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.google-apps.drawing",
}
# حد رفع الملفات لبوتات تيليغرام 50MB، نترك هامشاً
MAX_UPLOAD_BYTES = 49 * 1024 * 1024


class DriveError(Exception):
    pass


class FileTooLarge(DriveError):
    pass


@dataclass(slots=True)
class DriveItem:
    id: str
    name: str
    mime: str
    size: int | None = None
    modified: str | None = None
    created: str | None = None

    @property
    def is_folder(self) -> bool:
        return self.mime == FOLDER_MIME

    @property
    def is_google_native(self) -> bool:
        return self.mime.startswith("application/vnd.google-apps.")

    @property
    def view_url(self) -> str:
        if self.is_folder:
            return f"https://drive.google.com/drive/folders/{self.id}"
        return f"https://drive.google.com/file/d/{self.id}/view"


def drive_view_url(drive_id: str) -> str:
    return f"https://drive.google.com/file/d/{drive_id}/view"


class DriveClient:
    def __init__(self, api_key: str, timeout: float = 90.0) -> None:
        self.api_key = api_key
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=20.0),
            follow_redirects=True,
            headers={"User-Agent": "lectures-bot/1.0"},
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _request(self, url: str, params: dict) -> httpx.Response:
        params = {**params, "key": self.api_key}
        last_error: Exception | None = None
        for attempt in range(5):
            try:
                resp = await self._http.get(url, params=params)
            except httpx.HTTPError as e:
                last_error = e
            else:
                if resp.status_code == 200:
                    return resp
                if resp.status_code in (429, 500, 502, 503, 504) or (
                    resp.status_code == 403 and "rateLimit" in resp.text
                ):
                    last_error = DriveError(f"HTTP {resp.status_code}")
                else:
                    raise DriveError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            await asyncio.sleep(2**attempt)
        raise DriveError(f"فشل الاتصال بـ Google Drive: {last_error}")

    async def list_children(self, folder_id: str) -> list[DriveItem]:
        items: list[DriveItem] = []
        page_token: str | None = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": (
                    "nextPageToken, files(id,name,mimeType,size,modifiedTime,"
                    "createdTime,shortcutDetails(targetId,targetMimeType))"
                ),
                "pageSize": 1000,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            data = (await self._request(API_URL, params)).json()
            for raw in data.get("files", []):
                mime = raw.get("mimeType", "")
                item_id = raw["id"]
                if mime == SHORTCUT_MIME:
                    details = raw.get("shortcutDetails") or {}
                    if not details.get("targetId"):
                        continue
                    item_id = details["targetId"]
                    mime = details.get("targetMimeType", "")
                size = raw.get("size")
                items.append(
                    DriveItem(
                        id=item_id,
                        name=raw.get("name", "").strip(),
                        mime=mime,
                        size=int(size) if size else None,
                        modified=raw.get("modifiedTime"),
                        created=raw.get("createdTime"),
                    )
                )
            page_token = data.get("nextPageToken")
            if not page_token:
                return items

    async def download(self, drive_id: str, mime: str, name: str) -> tuple[bytes, str]:
        """ينزّل الملف ويعيد (المحتوى، اسم الملف)."""
        if mime in EXPORTABLE_MIMES:
            url = f"{API_URL}/{drive_id}/export"
            params = {"mimeType": "application/pdf", "key": self.api_key}
            filename = f"{PurePath(name).stem or name}.pdf"
        else:
            url = f"{API_URL}/{drive_id}"
            params = {"alt": "media", "supportsAllDrives": "true", "key": self.api_key}
            filename = name

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                async with self._http.stream("GET", url, params=params) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread())[:300]
                        if resp.status_code in (429, 500, 502, 503, 504):
                            last_error = DriveError(f"HTTP {resp.status_code}")
                            await asyncio.sleep(2**attempt)
                            continue
                        raise DriveError(f"HTTP {resp.status_code}: {body!r}")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes(256 * 1024):
                        total += len(chunk)
                        if total > MAX_UPLOAD_BYTES:
                            raise FileTooLarge("الملف أكبر من حد تيليغرام")
                        chunks.append(chunk)
                    return b"".join(chunks), filename
            except httpx.HTTPError as e:
                last_error = e
                await asyncio.sleep(2**attempt)
        raise DriveError(f"تعذر تنزيل الملف: {last_error}")
