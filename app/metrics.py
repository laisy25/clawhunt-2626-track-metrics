"""行为指标口径与聚合。

窗口以「数据截至日期」为终点（不是服务器今天）：截至日往前推 window-1 天，闭合区间。
这样同一批数据无论哪天重算，窗口与结果都可复现，也满足「响应头标注数据截至日期」的口径一致性。

三种口径都在这里一处定义，接口与测试共用：
* active_days   窗口内「当天五项计数之和 > 0」的天数；
* resource_actions = 资源浏览 + 资源发布 + 对接请求（本单明确要求三者之和）；
* 分位数        以本会所窗口内全部有数据企业的 resource_actions 为样本，线性插值（与
                PostgreSQL percentile_cont 同义），P50/P90 供归一化。
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import case, func, select

from .models import TrackDailyCompany, TrackIngestWatermark

RESOURCE_HALL_WEIGHT = 0.20
PERCENTILES = (50, 90)


@dataclass(frozen=True)
class Period:
    window: int
    start: date
    end: date

    def as_dict(self) -> dict:
        return {"window": self.window, "start": self.start.isoformat(), "end": self.end.isoformat()}


@dataclass(frozen=True)
class CompanyAgg:
    company_id: uuid.UUID
    active_days: int
    event_checkins: int
    browse: int
    publish: int
    match: int
    faq_asks: int
    resource_actions: int
    last_active_at: datetime | None


def period_for(window: int, data_as_of: date) -> Period:
    return Period(window=window, start=data_as_of - timedelta(days=window - 1), end=data_as_of)


def _coerce_dt(value) -> datetime | None:
    """聚合列经 func.max 后方言可能回字符串/naive datetime，统一成 aware UTC。"""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return None


def resolve_data_as_of(session, org_id: uuid.UUID, site_id: uuid.UUID) -> date | None:
    """采集水印优先；水印缺失时退回日汇总表里的最大 stat_date。都没有则 None。"""
    mark = session.execute(
        select(TrackIngestWatermark.data_as_of).where(
            TrackIngestWatermark.org_id == org_id,
            TrackIngestWatermark.site_id == site_id,
            TrackIngestWatermark.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if mark is not None:
        return mark
    latest = session.execute(
        select(func.max(TrackDailyCompany.stat_date)).where(
            TrackDailyCompany.org_id == org_id,
            TrackDailyCompany.site_id == site_id,
            TrackDailyCompany.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    return latest


# 当天总活动量：用于判定「活跃日」
_ROW_ACTIVITY = (
    TrackDailyCompany.event_checkins
    + TrackDailyCompany.resource_browse
    + TrackDailyCompany.resource_publish
    + TrackDailyCompany.resource_match
    + TrackDailyCompany.faq_asks
)

_RESOURCE_ACTIONS = (
    TrackDailyCompany.resource_browse
    + TrackDailyCompany.resource_publish
    + TrackDailyCompany.resource_match
)


def _base_columns() -> list:
    T = TrackDailyCompany
    return [
        T.company_id.label("company_id"),
        func.coalesce(
            func.sum(case((_ROW_ACTIVITY > 0, 1), else_=0)), 0
        ).label("active_days"),
        func.coalesce(func.sum(T.event_checkins), 0).label("event_checkins"),
        func.coalesce(func.sum(T.resource_browse), 0).label("browse"),
        func.coalesce(func.sum(T.resource_publish), 0).label("publish"),
        func.coalesce(func.sum(T.resource_match), 0).label("match"),
        func.coalesce(func.sum(T.faq_asks), 0).label("faq_asks"),
        func.coalesce(func.sum(_RESOURCE_ACTIONS), 0).label("resource_actions"),
        func.max(case((_ROW_ACTIVITY > 0, T.last_event_at), else_=None)).label("last_active_at"),
    ]


def _aggregate_stmt(
    org_id: uuid.UUID, site_id: uuid.UUID, period: Period, company_ids: list[uuid.UUID] | None
):
    stmt = (
        select(*_base_columns())
        .where(
            TrackDailyCompany.org_id == org_id,
            TrackDailyCompany.site_id == site_id,
            TrackDailyCompany.deleted_at.is_(None),
            TrackDailyCompany.stat_date >= period.start,
            TrackDailyCompany.stat_date <= period.end,
        )
        .group_by(TrackDailyCompany.company_id)
    )
    if company_ids is not None:
        stmt = stmt.where(TrackDailyCompany.company_id.in_(company_ids))
    return stmt


def company_aggregates(
    session,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    period: Period,
    company_ids: list[uuid.UUID] | None = None,
) -> dict[uuid.UUID, CompanyAgg]:
    """按企业聚合；company_ids 为 None 表示全会所（分位数样本用）。"""
    rows = session.execute(_aggregate_stmt(org_id, site_id, period, company_ids)).all()
    result: dict[uuid.UUID, CompanyAgg] = {}
    for row in rows:
        company_id = row.company_id
        if isinstance(company_id, str):
            company_id = uuid.UUID(company_id)
        result[company_id] = CompanyAgg(
            company_id=company_id,
            active_days=int(row.active_days or 0),
            event_checkins=int(row.event_checkins or 0),
            browse=int(row.browse or 0),
            publish=int(row.publish or 0),
            match=int(row.match or 0),
            faq_asks=int(row.faq_asks or 0),
            resource_actions=int(row.resource_actions or 0),
            last_active_at=_coerce_dt(row.last_active_at),
        )
    return result


def percentile_cont(values: list[float], p: float) -> float | None:
    """与 PostgreSQL `percentile_cont(p)` 一致的线性插值分位数（忽略 NULL）。"""
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return None
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * p
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return float(ordered[low])
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _site_percentiles_pg(session, org_id: uuid.UUID, site_id: uuid.UUID, period: Period):
    """PostgreSQL 侧走 percentile_cont，样本在数据库内算完，不在应用层搬运。"""
    subq = (
        select(*_base_columns())
        .where(
            TrackDailyCompany.org_id == org_id,
            TrackDailyCompany.site_id == site_id,
            TrackDailyCompany.deleted_at.is_(None),
            TrackDailyCompany.stat_date >= period.start,
            TrackDailyCompany.stat_date <= period.end,
        )
        .group_by(TrackDailyCompany.company_id)
        .subquery()
    )
    stmt = select(
        func.percentile_cont(0.5).within_group(subq.c.resource_actions),
        func.percentile_cont(0.9).within_group(subq.c.resource_actions),
        func.count(),
    ).select_from(subq)
    p50, p90, sample = session.execute(stmt).one()
    return (None if p50 is None else float(p50), None if p90 is None else float(p90), int(sample or 0))


class PercentileCache:
    """会所分位数的进程内缓存：TTL + 条数上限 + 命中统计。

    键是 `(org, site, window, data_as_of)`：采集水印一推进键就变，不会拿上一批数据的
    P50/P90 去归一化新数据；TTL 只是兜底（比如有人在同一天补历史行）。
    `ttl_seconds <= 0` 表示关缓存，压测冷路径时用。
    """

    def __init__(self, ttl_seconds: float = 60.0, max_entries: int = 256) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._store: OrderedDict[tuple, tuple[float, tuple]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.computes = 0

    @property
    def enabled(self) -> bool:
        return self.ttl_seconds > 0

    def get(self, key: tuple) -> tuple | None:
        if not self.enabled:
            return None
        with self._lock:
            item = self._store.get(key)
            if item is None:
                self.misses += 1
                return None
            expires_at, value = item
            if expires_at < time.monotonic():
                self._store.pop(key, None)
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return value

    def put(self, key: tuple, value: tuple) -> None:
        if not self.enabled:
            return
        with self._lock:
            self.computes += 1
            self._store[key] = (time.monotonic() + self.ttl_seconds, value)
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "ttl_seconds": self.ttl_seconds,
                "max_entries": self.max_entries,
                "entries": len(self._store),
                "hits": self.hits,
                "misses": self.misses,
                "computes": self.computes,
            }


def site_percentiles(
    session,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    period: Period,
    cache: "PercentileCache | None" = None,
) -> tuple[float | None, float | None, int, str]:
    """返回 (p50, p90, 样本企业数, 实现方式)。两种实现结果在测试里逐值对齐。

    分位数要扫全会所窗口内的日汇总，会所规模上千家后这是本条接口最贵的一段；
    因此允许按 `(org, site, window, data_as_of)` 缓存：数据截至日一变键就变，
    不会读到旧口径；缓存只影响耗时，不影响数值。
    """
    key = (str(org_id), str(site_id), period.window, period.end.isoformat())
    if cache is not None:
        hit = cache.get(key)
        if hit is not None:
            return hit

    backend = session.get_bind().dialect.name
    if backend == "postgresql":
        p50, p90, sample = _site_percentiles_pg(session, org_id, site_id, period)
        result = (p50, p90, sample, "percentile_cont")
    else:
        aggs = company_aggregates(session, org_id, site_id, period)
        values = [agg.resource_actions for agg in aggs.values()]
        result = (
            percentile_cont(values, 0.5),
            percentile_cont(values, 0.9),
            len(values),
            "linear_interpolation",
        )
    if cache is not None:
        cache.put(key, result)
    return result


def resource_hall_subitem(agg: CompanyAgg, p50: float | None, p90: float | None) -> dict:
    """健康分「资源大厅行为」分项（权重 20%）所需的原始值与归一化结果。

    归一化用本会所 P90 作为满分线：达到或超过 P90 记 1.0，避免极端企业把分布拉爆；
    本会所 P90 为 0（窗口内无人使用资源大厅）时记 0，不做除零。
    """
    raw = agg.resource_actions
    if p90 is None or p90 <= 0:
        normalized = 0.0
    else:
        normalized = min(1.0, raw / p90)
    return {
        "weight": RESOURCE_HALL_WEIGHT,
        "raw": {
            "resource_actions": raw,
            "browse": agg.browse,
            "publish": agg.publish,
            "match": agg.match,
        },
        "p50": p50,
        "p90": p90,
        "normalized": round(normalized, 6),
        "weighted_points": round(normalized * RESOURCE_HALL_WEIGHT * 100, 4),
    }


def company_payload(
    agg: CompanyAgg,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    period: Period,
    data_as_of: date,
    p50: float | None,
    p90: float | None,
    sample_size: int,
    method: str,
) -> dict:
    return {
        "company_id": str(agg.company_id),
        "org_id": str(org_id),
        "site_id": str(site_id),
        "window": period.window,
        "period": {**period.as_dict(), "data_as_of": data_as_of.isoformat()},
        "metrics": {
            "active_days": agg.active_days,
            "event_checkins": agg.event_checkins,
            "resource_actions": agg.resource_actions,
            "resource_breakdown": {
                "browse": agg.browse,
                "publish": agg.publish,
                "match": agg.match,
            },
            "faq_asks": agg.faq_asks,
            "last_active_at": agg.last_active_at.isoformat() if agg.last_active_at else None,
        },
        "site_percentiles": {
            "metric": "resource_actions",
            "sample_size": sample_size,
            "method": method,
            "p50": p50,
            "p90": p90,
        },
        "health_score": {
            "resource_hall_behavior": resource_hall_subitem(agg, p50, p90),
        },
    }
