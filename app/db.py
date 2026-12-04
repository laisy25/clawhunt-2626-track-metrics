"""数据库装配：生产 PostgreSQL 16，本机测试 sqlite 文件库（同一套 ORM 元数据）。

同一份模型两种方言：UUID 用 SQLAlchemy `Uuid`（PG 落 uuid、SQLite 落 CHAR(32)），
时间列统一 timezone-aware（PG 落 timestamptz）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """所有业务表的公共元数据。"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


def create_engine_from_url(url: str, *, echo: bool = False):
    kwargs: dict[str, object] = {"future": True, "echo": echo, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def build_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
