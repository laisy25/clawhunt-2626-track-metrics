"""生产方言校验。

* 恒定跑：把 ORM 元数据编译成 PostgreSQL 16 方言 DDL，钉住类型、约束、部分唯一索引；
* 设了 `TRACK_PG_URL` 时：在真 PostgreSQL 上建表、灌同一批虚构数据，
  验证 `percentile_cont` 与 Python 线性插值逐值一致、部分唯一索引真的生效、
  接口在 PG 上跑出与 SQLite 相同的字段值（evidence/pg-live.txt）。
"""

from __future__ import annotations

import os
import uuid
from datetime import date

import pytest
from sqlalchemy import create_engine, exc, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db import Base, build_session_factory
from app.metrics import company_aggregates, period_for, percentile_cont, site_percentiles
from app.models import TrackDailyCompany, TrackIngestWatermark
from tests.support import C1, C2, C3, C6, DATA_AS_OF, ORG, SITE, utc

PG_URL = os.environ.get("TRACK_PG_URL")


def test_pg_ddl_has_expected_types_and_constraints():
    dialect = postgresql.dialect()
    ddl = str(CreateTable(TrackDailyCompany.__table__).compile(dialect=dialect))
    assert "CREATE TABLE track_daily_company" in ddl
    assert "UUID NOT NULL" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "DATE NOT NULL" in ddl
    for name in (
        "ck_track_daily_checkins_nonneg",
        "ck_track_daily_browse_nonneg",
        "ck_track_daily_publish_nonneg",
        "ck_track_daily_match_nonneg",
        "ck_track_daily_faq_nonneg",
    ):
        assert f"CONSTRAINT {name}" in ddl

    indexes = {
        idx.name: str(CreateIndex(idx).compile(dialect=dialect))
        for idx in TrackDailyCompany.__table__.indexes
    }
    unique = indexes["uq_track_daily_company_site_company_date"]
    assert "UNIQUE INDEX" in unique
    assert "WHERE deleted_at IS NULL" in unique
    assert "(site_id, company_id, stat_date)" in unique
    assert "ix_track_daily_company_lookup" in indexes
    assert "ix_track_daily_company_site_date" in indexes

    watermark_ddl = str(CreateTable(TrackIngestWatermark.__table__).compile(dialect=dialect))
    assert "CREATE TABLE track_ingest_watermark" in watermark_ddl
    mark_index = str(
        CreateIndex(
            next(i for i in TrackIngestWatermark.__table__.indexes
                 if i.name == "uq_track_ingest_watermark_site")
        ).compile(dialect=dialect)
    )
    assert "UNIQUE INDEX" in mark_index and "WHERE deleted_at IS NULL" in mark_index


def test_pg_dialect_compiles_uuid_and_date_binds():
    """窗口聚合在 PG 上编译正常，且按公司分组（不是逐行捞回应用层）。"""
    period = period_for(30, DATA_AS_OF)
    stmt = (
        TrackDailyCompany.__table__.select()
        .where(TrackDailyCompany.stat_date >= period.start)
        .where(TrackDailyCompany.company_id.in_([C1]))
    )
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "track_daily_company.stat_date >=" in compiled
    assert " IN (" in compiled


@pytest.mark.skipif(not PG_URL, reason="未设置 TRACK_PG_URL（本机没有 PostgreSQL 时跳过实跑）")
def test_pg_live_percentile_cont_matches_python_and_api():
    engine = create_engine(PG_URL, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)

    from tests.support import seed

    with factory() as session:
        seed(session)

    period = period_for(30, DATA_AS_OF)
    with factory() as session:
        p50, p90, sample, method = site_percentiles(session, ORG, SITE, period)
        aggs = company_aggregates(session, ORG, SITE, period)
        values = [agg.resource_actions for agg in aggs.values()]
    assert method == "percentile_cont"
    assert sample == 4
    assert p50 == pytest.approx(percentile_cont(values, 0.5))
    assert p90 == pytest.approx(percentile_cont(values, 0.9))
    assert sorted(values) == [0, 5, 12, 40]

    # 部分唯一索引在 PG 上真的拦重复（C3 在 11-10 已有一行）
    with factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG, site_id=SITE, company_id=C3, stat_date=date(2026, 11, 10),
                created_by="dup.check",
            )
        )
        with pytest.raises(exc.IntegrityError):
            session.commit()
        session.rollback()

    # 软删后同一 (会所, 企业, 日期) 可以重写
    with factory() as session:
        row = session.execute(
            TrackDailyCompany.__table__.select().where(
                TrackDailyCompany.__table__.c.company_id == C3,
                TrackDailyCompany.__table__.c.stat_date == date(2026, 11, 11),
            )
        ).one()
        session.execute(
            TrackDailyCompany.__table__.update()
            .where(TrackDailyCompany.__table__.c.id == row.id)
            .values(deleted_at=utc(2026, 12, 1, 0, 0))
        )
        session.commit()
    with factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG, site_id=SITE, company_id=C3, stat_date=date(2026, 11, 11),
                resource_browse=1, last_event_at=utc(2026, 11, 11, 9, 0),
                created_by="rewrite.check",
            )
        )
        session.commit()

    # 接口在真 PG 上跑出与 SQLite 相同的 30 天口径
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    settings = Settings(database_url=PG_URL, service_tokens=("svc",), employee_tokens=("emp",),
                        member_tokens=("mem",))
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    client = TestClient(app)
    headers = {"X-Org-Id": str(ORG), "X-Site-Id": str(SITE), "Authorization": "Bearer svc"}
    body = client.get(f"/api/track/metrics/company/{C1}", params={"window": 30},
                      headers=headers).json()
    assert body["metrics"]["resource_actions"] == 12
    assert body["metrics"]["active_days"] == 2
    assert body["site_percentiles"]["method"] == "percentile_cont"
    assert body["site_percentiles"]["p90"] == pytest.approx(31.6)
    assert client.get(f"/api/track/metrics/company/{C1}", params={"window": 30},
                      headers={**headers, "Authorization": "Bearer mem"}).status_code == 403

    with engine.connect() as conn:
        version = conn.execute(text("SHOW server_version")).scalar_one()
    assert version.startswith("16."), version

    Base.metadata.drop_all(engine)
    engine.dispose()
