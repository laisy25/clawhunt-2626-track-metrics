"""埋点日汇总表与水印表。

口径：一行 = 一个会所里一家会员企业在某一天的行为汇总，由采集侧按天写入。
行为层数据只服务内部统计，不落个人明细，本单不存任何个人信息。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, new_id, utcnow


class TrackDailyCompany(Base):
    """会员空间平台 · 日汇总行为指标（一家企业一天一行）。"""

    __tablename__ = "track_daily_company"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)

    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    event_checkins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resource_browse: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resource_publish: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resource_match: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    faq_asks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False, default="track.collector")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("event_checkins >= 0", name="ck_track_daily_checkins_nonneg"),
        CheckConstraint("resource_browse >= 0", name="ck_track_daily_browse_nonneg"),
        CheckConstraint("resource_publish >= 0", name="ck_track_daily_publish_nonneg"),
        CheckConstraint("resource_match >= 0", name="ck_track_daily_match_nonneg"),
        CheckConstraint("faq_asks >= 0", name="ck_track_daily_faq_nonneg"),
        # 软删后同一 (会所, 企业, 日期) 允许重新写入，所以唯一约束只覆盖未删行
        Index(
            "uq_track_daily_company_site_company_date",
            "site_id",
            "company_id",
            "stat_date",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index("ix_track_daily_company_lookup", "site_id", "company_id", "stat_date"),
        Index("ix_track_daily_company_site_date", "site_id", "stat_date"),
    )

    @property
    def total_activity(self) -> int:
        return (
            self.event_checkins
            + self.resource_browse
            + self.resource_publish
            + self.resource_match
            + self.faq_asks
        )


class TrackIngestWatermark(Base):
    """采集水印：记录该会所日汇总已完整落到哪一天（= 数据截至日期）。"""

    __tablename__ = "track_ingest_watermark"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    data_as_of: Mapped[date] = mapped_column(Date, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False, default="track.collector")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_track_ingest_watermark_site",
            "site_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )
