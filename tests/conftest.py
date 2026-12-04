"""测试夹具：每个用例一个独立 SQLite 文件库 + 独立 app，不连 Docker、不连云账号。

生产方言（PostgreSQL 16）另由 `tests/test_07_pg_dialect.py` 覆盖：元数据编译校验恒定跑，
设了 `TRACK_PG_URL` 时再在真 PostgreSQL 上跑一遍同口径对照（evidence/pg-live.txt）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import Base, build_session_factory, create_engine_from_url  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.support import (  # noqa: E402
    EMPLOYEE_TOKEN,
    MEMBER_TOKEN,
    ORG,
    SERVICE_TOKEN,
    SITE,
    Ctx,
    seed,
)


def _make_ctx(
    tmp_path,
    *,
    tag: str = "default",
    allow_header_principal: bool = False,
    max_batch_size: int = 200,
    cache_ttl: float = 60.0,
) -> Ctx:
    db_url = f"sqlite+pysqlite:///{tmp_path / f'track-metrics-{tag}.db'}"
    engine = create_engine_from_url(db_url)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    settings = Settings(
        database_url=db_url,
        service_tokens=(SERVICE_TOKEN,),
        employee_tokens=(EMPLOYEE_TOKEN,),
        member_tokens=(MEMBER_TOKEN,),
        allow_header_principal=allow_header_principal,
        max_batch_size=max_batch_size,
        percentile_cache_ttl_seconds=cache_ttl,
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    with factory() as session:
        seed(session)
    client = TestClient(app)
    return Ctx(client=client, session_factory=factory, settings=settings)


@pytest.fixture()
def ctx(tmp_path):
    return _make_ctx(tmp_path, tag="default")


@pytest.fixture()
def strict_batch_ctx(tmp_path):
    """把批次上限压到 150，用来验证「超过配置上限」也走 422 而不是静默截断。"""
    return _make_ctx(tmp_path, tag="strict", max_batch_size=150)


@pytest.fixture()
def header_principal_ctx(tmp_path):
    """联调模式：IAM 未接入时允许请求头直报身份（生产默认关闭）。"""
    return _make_ctx(tmp_path, tag="header", allow_header_principal=True)


@pytest.fixture()
def nocache_ctx(tmp_path):
    """关掉分位数缓存的应用：用来证明缓存只影响耗时、不影响数值。"""
    return _make_ctx(tmp_path, tag="nocache", cache_ttl=0)


@pytest.fixture()
def empty_ctx(tmp_path):
    """完全空的库：验证无水印、无数据时的 404 与错误码。"""
    db_url = f"sqlite+pysqlite:///{tmp_path / 'track-metrics-empty.db'}"
    engine = create_engine_from_url(db_url)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    settings = Settings(
        database_url=db_url,
        service_tokens=(SERVICE_TOKEN,),
        employee_tokens=(EMPLOYEE_TOKEN,),
        member_tokens=(MEMBER_TOKEN,),
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    return Ctx(
        client=TestClient(app),
        session_factory=factory,
        settings=settings,
        org_id=ORG,
        site_id=SITE,
    )
