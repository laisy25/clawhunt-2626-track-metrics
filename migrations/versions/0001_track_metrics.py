"""track metrics: daily company summary + ingest watermark

Revision ID: 2626a1
Revises:
Create Date: 2026-12-05 03:20:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2626a1"
down_revision = None
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_UUID = sa.Uuid(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "track_daily_company",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("site_id", _UUID, nullable=False),
        sa.Column("company_id", _UUID, nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("event_checkins", sa.Integer(), nullable=False),
        sa.Column("resource_browse", sa.Integer(), nullable=False),
        sa.Column("resource_publish", sa.Integer(), nullable=False),
        sa.Column("resource_match", sa.Integer(), nullable=False),
        sa.Column("faq_asks", sa.Integer(), nullable=False),
        sa.Column("last_event_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.Column("deleted_at", _TS, nullable=True),
        sa.CheckConstraint("event_checkins >= 0", name="ck_track_daily_checkins_nonneg"),
        sa.CheckConstraint("resource_browse >= 0", name="ck_track_daily_browse_nonneg"),
        sa.CheckConstraint("resource_publish >= 0", name="ck_track_daily_publish_nonneg"),
        sa.CheckConstraint("resource_match >= 0", name="ck_track_daily_match_nonneg"),
        sa.CheckConstraint("faq_asks >= 0", name="ck_track_daily_faq_nonneg"),
    )
    op.create_index(
        "uq_track_daily_company_site_company_date",
        "track_daily_company",
        ["site_id", "company_id", "stat_date"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_track_daily_company_lookup",
        "track_daily_company",
        ["site_id", "company_id", "stat_date"],
    )
    op.create_index(
        "ix_track_daily_company_site_date",
        "track_daily_company",
        ["site_id", "stat_date"],
    )

    op.create_table(
        "track_ingest_watermark",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("org_id", _UUID, nullable=False),
        sa.Column("site_id", _UUID, nullable=False),
        sa.Column("data_as_of", sa.Date(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.Column("deleted_at", _TS, nullable=True),
    )
    op.create_index(
        "uq_track_ingest_watermark_site",
        "track_ingest_watermark",
        ["site_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_track_ingest_watermark_site", table_name="track_ingest_watermark")
    op.drop_table("track_ingest_watermark")
    op.drop_index("ix_track_daily_company_site_date", table_name="track_daily_company")
    op.drop_index("ix_track_daily_company_lookup", table_name="track_daily_company")
    op.drop_index("uq_track_daily_company_site_company_date", table_name="track_daily_company")
    op.drop_table("track_daily_company")
