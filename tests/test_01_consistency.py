"""验收 1：接口返回值与日汇总表一致。

这里刻意不走 `app.metrics` 的聚合 SQL：测试用 ORM 把窗口内的原始行取出来，
在 Python 里重新求和，再与接口 JSON 逐字段比对；另外再对几家企业的取值做手算断言。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import TrackDailyCompany
from tests.support import C1, C2, C3, C5, C6, DATA_AS_OF, ORG, SITE, Ctx


def _window_rows(ctx: Ctx, company_id: uuid.UUID, window: int) -> list[TrackDailyCompany]:
    start = DATA_AS_OF - timedelta(days=window - 1)
    with ctx.session_factory() as session:
        rows = session.execute(
            select(TrackDailyCompany).where(
                TrackDailyCompany.org_id == ORG,
                TrackDailyCompany.site_id == SITE,
                TrackDailyCompany.company_id == company_id,
                TrackDailyCompany.stat_date >= start,
                TrackDailyCompany.stat_date <= DATA_AS_OF,
                TrackDailyCompany.deleted_at.is_(None),
            )
        ).scalars().all()
    return list(rows)


def _expected_from_rows(rows: list[TrackDailyCompany]) -> dict:
    active_days = sum(1 for row in rows if row.total_activity > 0)
    last = None
    for row in rows:
        if row.total_activity > 0 and row.last_event_at is not None:
            value = row.last_event_at
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            last = value if last is None or value > last else last
    return {
        "active_days": active_days,
        "event_checkins": sum(row.event_checkins for row in rows),
        "resource_actions": sum(
            row.resource_browse + row.resource_publish + row.resource_match for row in rows
        ),
        "resource_breakdown": {
            "browse": sum(row.resource_browse for row in rows),
            "publish": sum(row.resource_publish for row in rows),
            "match": sum(row.resource_match for row in rows),
        },
        "faq_asks": sum(row.faq_asks for row in rows),
        "last_active_at": last.isoformat() if last else None,
    }


@pytest.mark.parametrize("company_id", [C1, C2, C3, C6])
@pytest.mark.parametrize("window", [30, 90])
def test_acceptance1_api_matches_daily_summary_table(ctx, company_id, window):
    response = ctx.get_company(company_id, window=window)
    assert response.status_code == 200, response.text
    body = response.json()

    rows = _window_rows(ctx, company_id, window)
    expected = _expected_from_rows(rows)
    assert body["metrics"] == expected
    assert body["window"] == window
    assert body["period"]["end"] == DATA_AS_OF.isoformat()
    assert body["period"]["start"] == (DATA_AS_OF - timedelta(days=window - 1)).isoformat()


def test_acceptance1_hand_computed_values_30d(ctx):
    """手算期望：C1 = 2 活跃日 / 12 次资源行为；C3 的全零行不算活跃日。"""
    body = ctx.get_company(C1, window=30).json()
    assert body["metrics"] == {
        "active_days": 2,
        "event_checkins": 3,
        "resource_actions": 12,
        "resource_breakdown": {"browse": 7, "publish": 1, "match": 4},
        "faq_asks": 1,
        "last_active_at": "2026-12-04T09:30:00+00:00",
    }

    c3 = ctx.get_company(C3, window=30).json()
    assert c3["metrics"]["active_days"] == 1  # 11-10 / 11-11 全零，不算活跃
    assert c3["metrics"]["resource_actions"] == 0
    assert c3["metrics"]["faq_asks"] == 3
    assert c3["metrics"]["last_active_at"] == "2026-11-12T10:00:00+00:00"


def test_acceptance1_window_90_includes_older_rows(ctx):
    body = ctx.get_company(C1, window=90).json()
    assert body["metrics"]["active_days"] == 3  # 多出 2026-09-20
    assert body["metrics"]["resource_actions"] == 13
    assert body["metrics"]["resource_breakdown"]["browse"] == 8
    # 2026-08-01 那行在两个窗口之外，不能被算进来
    assert body["metrics"]["event_checkins"] == 3


def test_acceptance1_soft_deleted_rows_are_excluded(ctx):
    """C2 在 11-07 有一条 browse=100 的软删行，接口与直查都只能是 5。"""
    rows = _window_rows(ctx, C2, 30)
    assert all(row.deleted_at is None for row in rows)
    body = ctx.get_company(C2, window=30).json()
    assert body["metrics"]["resource_actions"] == 5
    assert body["metrics"]["resource_breakdown"]["browse"] == 4


def test_acceptance1_company_outside_window_is_404(ctx):
    response = ctx.get_company(C5, window=30)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRACK_COMPANY_NO_DATA"


def test_acceptance1_batch_items_match_single_endpoint(ctx):
    """批量与单查必须同一口径：同一企业两条路径逐字段相同。"""
    window = 30
    single = {
        company_id: ctx.get_company(company_id, window=window).json()
        for company_id in (C1, C2, C3, C6)
    }
    batch = ctx.batch([C1, C2, C3, C6], window=window)
    assert batch.status_code == 200, batch.text
    body = batch.json()
    assert body["returned"] == 4
    assert body["missing"] == []
    by_id = {item["company_id"]: item for item in body["items"]}
    for company_id, expected in single.items():
        assert by_id[str(company_id)] == expected


def test_acceptance1_last_active_at_is_max_event_timestamp(ctx):
    """last_active_at 取窗口内活跃日的最晚事件时间，而不是 stat_date 零点。"""
    body = ctx.get_company(C1, window=30).json()
    top = datetime.fromisoformat(body["metrics"]["last_active_at"])
    assert top == datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc)
    assert body["metrics"]["last_active_at"] != body["period"]["data_as_of"]
    assert isinstance(top, datetime)


def test_acceptance1_inactive_company_has_null_last_event(ctx):
    """只有全零行的企业：活跃 0 天、last_active_at 为空，而不是 404。"""
    from datetime import date as _date

    from app.models import TrackDailyCompany

    company = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000007")
    with ctx.session_factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=company,
                stat_date=_date(2026, 12, 1),
                created_by="seed.fixture",
            )
        )
        session.commit()
    body = ctx.get_company(company, window=30).json()
    assert body["metrics"]["active_days"] == 0
    assert body["metrics"]["last_active_at"] is None
    assert body["metrics"]["resource_actions"] == 0
