"""迁移可正反跑：`alembic upgrade head` 建表建索引，`downgrade base` 干净回退。

本机用 SQLite 跑迁移链路（Alembic 的 DDL 生成与依赖顺序与 PG 一致），
真 PostgreSQL 上的迁移由 `scripts/init_db.py` 在 evidence/pg-live.txt 里体现。
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[1]


def _config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def test_migration_upgrade_builds_tables_and_indexes(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'migrate.db'}"
    command.upgrade(_config(url), "head")
    engine = create_engine(url, future=True)
    inspector = inspect(engine)

    assert set(inspector.get_table_names()) >= {
        "track_daily_company",
        "track_ingest_watermark",
        "alembic_version",
    }
    daily_indexes = {index["name"] for index in inspector.get_indexes("track_daily_company")}
    assert "uq_track_daily_company_site_company_date" in daily_indexes
    assert "ix_track_daily_company_lookup" in daily_indexes
    assert "ix_track_daily_company_site_date" in daily_indexes
    watermark_indexes = {index["name"] for index in inspector.get_indexes("track_ingest_watermark")}
    assert "uq_track_ingest_watermark_site" in watermark_indexes

    columns = {col["name"] for col in inspector.get_columns("track_daily_company")}
    assert {
        "id", "org_id", "site_id", "company_id", "stat_date", "event_checkins",
        "resource_browse", "resource_publish", "resource_match", "faq_asks",
        "last_event_at", "created_at", "created_by", "updated_at", "deleted_at",
    } <= columns
    engine.dispose()


def test_migration_downgrade_removes_everything(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'rollback.db'}"
    config = _config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    engine = create_engine(url, future=True)
    tables = set(inspect(engine).get_table_names())
    assert "track_daily_company" not in tables
    assert "track_ingest_watermark" not in tables
    engine.dispose()
