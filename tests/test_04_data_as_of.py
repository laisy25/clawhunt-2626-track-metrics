"""验收 4：响应头包含数据截至日期。

口径：`X-Data-As-Of` = 采集水印（该会所日汇总已完整落到的最后一天），
水印缺失时退回表内最大 stat_date；窗口以该日期为终点，所以响应头、period.end、
窗口起点三者必须自洽。单查与批量都要有，且拒绝响应不能带。
"""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy import func, select

from app.models import TrackDailyCompany, TrackIngestWatermark
from tests.support import (
    C1,
    C2,
    C_OTHER,
    DATA_AS_OF,
    ORG,
    OTHER_ORG,
    OTHER_SITE,
    SERVICE_TOKEN,
    SITE,
    Ctx,
)

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def test_acceptance4_header_on_single_company(ctx):
    response = ctx.get_company(C1, window=30)
    assert response.status_code == 200
    header = response.headers["X-Data-As-Of"]
    assert ISO_DATE.match(header), header
    assert header == DATA_AS_OF.isoformat()
    assert response.json()["period"]["data_as_of"] == header
    assert response.json()["period"]["end"] == header


def test_acceptance4_header_on_batch(ctx):
    response = ctx.batch([C1, C2], window=90)
    assert response.status_code == 200
    header = response.headers["X-Data-As-Of"]
    assert ISO_DATE.match(header), header
    assert header == DATA_AS_OF.isoformat()
    assert response.json()["period"]["data_as_of"] == header


def test_acceptance4_header_equals_watermark_row(ctx):
    with ctx.session_factory() as session:
        watermark = session.execute(
            select(TrackIngestWatermark.data_as_of).where(
                TrackIngestWatermark.site_id == SITE,
                TrackIngestWatermark.deleted_at.is_(None),
            )
        ).scalar_one()
    assert watermark == DATA_AS_OF
    response = ctx.get_company(C1, window=30)
    assert response.headers["X-Data-As-Of"] == watermark.isoformat()


def test_acceptance4_fallback_to_max_stat_date_without_watermark(ctx):
    """另一个会所没有水印行：响应头退回表内最大 stat_date，而不是空或服务器今天。"""
    headers = {
        "X-Org-Id": str(OTHER_ORG),
        "X-Site-Id": str(OTHER_SITE),
        "Authorization": f"Bearer {SERVICE_TOKEN}",
    }
    response = ctx.client.get(
        f"/api/track/metrics/company/{C_OTHER}", params={"window": 30}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.headers["X-Data-As-Of"] == DATA_AS_OF.isoformat()
    assert response.json()["period"]["data_as_of"] == DATA_AS_OF.isoformat()


def test_acceptance4_moving_watermark_moves_window(ctx):
    new_as_of = date(2026, 12, 5)
    with ctx.session_factory() as session:
        watermark = session.execute(
            select(TrackIngestWatermark).where(TrackIngestWatermark.site_id == SITE)
        ).scalar_one()
        watermark.data_as_of = new_as_of
        session.commit()

    response = ctx.get_company(C1, window=30)
    body = response.json()
    assert response.headers["X-Data-As-Of"] == new_as_of.isoformat()
    assert body["period"]["data_as_of"] == new_as_of.isoformat()
    assert body["period"]["end"] == new_as_of.isoformat()
    assert body["period"]["start"] == "2026-11-06"
    # 11-06 正好落在新窗口左端，C2 的那行还在窗口里
    c2 = ctx.get_company(C2, window=30).json()
    assert c2["metrics"]["resource_actions"] == 5


def test_acceptance4_rows_beyond_watermark_do_not_leak_into_window(ctx):
    """采集侧补数写进来的「水印之后」的行不参与统计，响应头也不跟着跳。"""
    from tests.support import utc

    with ctx.session_factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=C1,
                stat_date=date(2026, 12, 6),
                event_checkins=50,
                resource_browse=50,
                last_event_at=utc(2026, 12, 6, 1, 0),
                created_by="seed.fixture",
            )
        )
        session.commit()
    response = ctx.get_company(C1, window=30)
    assert response.headers["X-Data-As-Of"] == DATA_AS_OF.isoformat()
    assert response.json()["metrics"]["resource_actions"] == 12


def test_acceptance4_empty_site_is_404_without_header(empty_ctx: Ctx):
    response = empty_ctx.get_company(C1, window=30)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRACK_NO_DATA"
    assert "x-data-as-of" not in {key.lower() for key in response.headers}


def test_acceptance4_header_matches_daily_table_max_for_fresh_site(ctx):
    """防水印漂移：水印日期必须等于表内本会所最大 stat_date（首期采集的硬约束）。"""
    with ctx.session_factory() as session:
        max_date = session.execute(
            select(func.max(TrackDailyCompany.stat_date)).where(
                TrackDailyCompany.site_id == SITE,
                TrackDailyCompany.deleted_at.is_(None),
            )
        ).scalar_one()
        watermark = session.execute(
            select(TrackIngestWatermark.data_as_of).where(TrackIngestWatermark.site_id == SITE)
        ).scalar_one()
    assert max_date == watermark == DATA_AS_OF
    assert ctx.get_company(C1, window=30).headers["X-Data-As-Of"] == max_date.isoformat()
