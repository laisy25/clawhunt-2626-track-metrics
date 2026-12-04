"""分位数与健康分「资源大厅行为」分项（权重 20%）。

分位数样本 = 本会所窗口内全部有数据企业的 resource_actions（不是本次请求的子集），
归一化 = min(1, 原始值 / 本会所 P90)；P90 为 0 时记 0，不做除零。
"""

from __future__ import annotations

from datetime import date

import pytest

from app.metrics import percentile_cont
from tests.support import C1, C2, C3, C6, DATA_AS_OF, ORG, SITE, SERVICE_TOKEN, utc

P50_30D = 8.5
P90_30D = 31.6
P50_90D = 9.0
P90_90D = 31.9


def test_percentile_cont_matches_postgres_semantics():
    assert percentile_cont([], 0.5) is None
    assert percentile_cont([None, None], 0.9) is None
    assert percentile_cont([7], 0.9) == 7.0
    assert percentile_cont([0, 5, 12, 40], 0.5) == 8.5          # 两个中间值的平均
    assert percentile_cont([0, 5, 12, 40], 0.9) == pytest.approx(31.6)
    assert percentile_cont([0, 5, 12, 40], 0.0) == 0.0
    assert percentile_cont([0, 5, 12, 40], 1.0) == 40.0
    assert percentile_cont([3, 1, 2], 0.5) == 2.0               # 先排序再插值
    assert percentile_cont([1, 2, 3, 4, 5], 0.9) == pytest.approx(4.6)


def test_site_percentiles_for_30d_window(ctx):
    body = ctx.get_company(C1, window=30).json()
    percentiles = body["site_percentiles"]
    assert percentiles["metric"] == "resource_actions"
    assert percentiles["sample_size"] == 4
    assert percentiles["method"] == "linear_interpolation"
    assert percentiles["p50"] == pytest.approx(P50_30D)
    assert percentiles["p90"] == pytest.approx(P90_30D)


def test_site_percentiles_for_90d_window(ctx):
    percentiles = ctx.get_company(C1, window=90).json()["site_percentiles"]
    assert percentiles["sample_size"] == 4
    assert percentiles["p50"] == pytest.approx(P50_90D)
    assert percentiles["p90"] == pytest.approx(P90_90D)


def test_percentiles_are_site_scope_not_request_subset(ctx):
    """单查 C1 时分位数仍按全会所 4 家算，不会退化成「就这一家」。"""
    single = ctx.get_company(C1, window=30).json()
    batch = ctx.batch([C1], window=30).json()
    assert single["site_percentiles"] == batch["site_percentiles"]
    assert single["site_percentiles"]["sample_size"] == 4


def test_health_subitem_raw_values_and_weight(ctx):
    item = ctx.get_company(C1, window=30).json()["health_score"]["resource_hall_behavior"]
    assert item["weight"] == 0.2
    assert item["raw"] == {"resource_actions": 12, "browse": 7, "publish": 1, "match": 4}
    assert item["p50"] == pytest.approx(P50_30D)
    assert item["p90"] == pytest.approx(P90_30D)
    expected_normalized = 12 / P90_30D
    assert item["normalized"] == pytest.approx(expected_normalized, rel=1e-6)
    assert item["weighted_points"] == pytest.approx(expected_normalized * 20, rel=1e-5)


def test_health_subitem_clamps_above_p90(ctx):
    """超过 P90 的家按 1.0 记满，分项得分不超过 20 分。"""
    item = ctx.get_company(C6, window=30).json()["health_score"]["resource_hall_behavior"]
    assert item["raw"]["resource_actions"] == 40
    assert item["normalized"] == 1.0
    assert item["weighted_points"] == 20.0


def test_health_subitem_zero_distribution_does_not_divide_by_zero(ctx):
    """整个会所窗口内资源大厅零行为：P90 = 0、归一化 0，接口仍 200。"""
    company = C3  # C3 的 resource_actions 为 0，但要整站都为 0 才触发
    with ctx.session_factory() as session:
        from sqlalchemy import delete

        from app.models import TrackDailyCompany

        session.execute(
            delete(TrackDailyCompany).where(
                TrackDailyCompany.site_id == SITE,
                TrackDailyCompany.company_id.in_([C1, C2, C6]),
            )
        )
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=C3,
                stat_date=date(2026, 12, 4),
                faq_asks=2,
                last_event_at=utc(2026, 12, 4, 9, 0),
                created_by="seed.fixture",
            )
        )
        session.commit()
    body = ctx.get_company(company, window=30).json()
    assert body["site_percentiles"]["p50"] == 0.0
    assert body["site_percentiles"]["p90"] == 0.0
    item = body["health_score"]["resource_hall_behavior"]
    assert item["normalized"] == 0.0
    assert item["weighted_points"] == 0.0


def test_percentiles_use_resource_actions_not_other_counters(ctx):
    """样本取 resource_actions 一列：C3 只有 faq 不参与拉高分位数。"""
    percentiles = ctx.get_company(C3, window=30).json()["site_percentiles"]
    assert percentiles["sample_size"] == 4
    values = [12, 5, 0, 40]  # C1/C2/C3/C6 的 resource_actions
    assert percentiles["p50"] == pytest.approx(percentile_cont(values, 0.5))
    assert percentiles["p90"] == pytest.approx(percentile_cont(values, 0.9))
    assert percentiles["p90"] <= max(values)


def test_service_token_sees_same_health_payload(ctx):
    body = ctx.get_company(C1, window=30, token=SERVICE_TOKEN).json()
    assert set(body["health_score"]["resource_hall_behavior"]) == {
        "weight", "raw", "p50", "p90", "normalized", "weighted_points",
    }
    assert body["period"]["data_as_of"] == DATA_AS_OF.isoformat()
    assert body["org_id"] == str(ORG)
