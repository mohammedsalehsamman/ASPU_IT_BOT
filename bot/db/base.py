from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_engine(db_path: str) -> AsyncEngine:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    # WAL يسمح بقراءات متوازية، والكتابات المتكررة مجمّعة في ActivityBuffer،
    # فنكبّر مجمع الاتصالات حتى لا تنتظر القراءات بعضها
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", pool_size=20, max_overflow=30, pool_timeout=30
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - تهيئة
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


def make_session_maker(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    from bot.db import models  # noqa: F401  تسجيل الجداول

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
