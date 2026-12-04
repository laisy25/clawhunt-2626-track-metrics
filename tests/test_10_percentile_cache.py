"""分位数缓存的正确性与边界。

缓存存在的理由是容量：会所上万家企业时，P50/P90 要扫全会所窗口内的日汇总，
是全接口最贵的一段；缓存键带 `data_as_of`，水印一推进就换键，不会用旧基准归一化新数据。
缓存只影响耗时：开/关两种配置下数值必须一致。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from app.models import TrackDailyCompany, TrackIngestWatermark
from tests.support import C1, C6, ORG, SERVICE_TOKEN, SITE, utc


def _stats(ctx) -> dict:
    return ctx.client.app.state.percentile_cache.stats()


def test_cache_hit_skips_recompute_and_keeps_values(ctx):
    first = ctx.get_company(C1, window=30).json()
    stats_after_first = _stats(ctx)
    assert stats_after_first["computes"] == 1
    assert stats_after_first["entries"] == 1

    second = ctx.get_company(C1, window=30).json()
    stats_after_second = _stats(ctx)
    assert stats_after_second["hits"] == 1
    assert stats_after_second["computes"] == 1
    assert second["site_percentiles"] == first["site_percentiles"]
    assert second["metrics"] == first["metrics"]


def test_cache_key_includes_data_as_of(ctx):
    ctx.get_company(C1, window=30)
    assert _stats(ctx)["entries"] == 1

    with ctx.session_factory() as session:
        mark = session.execute(
            select(TrackIngestWatermark).where(TrackIngestWatermark.site_id == SITE)
        ).scalar_one()
        mark.data_as_of = date(2026, 12, 5)
        session.commit()

    ctx.get_company(C1, window=30)
    stats = _stats(ctx)
    assert stats["computes"] == 2
    assert stats["entries"] == 2  # 两个数据截至日各一份，不串用


def test_cache_disabled_by_zero_ttl(nocache_ctx):
    nocache_ctx.get_company(C1, window=30)
    nocache_ctx.get_company(C1, window=30)
    stats = _stats(nocache_ctx)
    assert stats["enabled"] is False
    assert stats["hits"] == 0
    assert stats["computes"] == 0


def test_cache_on_and_off_give_identical_numbers(ctx, nocache_ctx):
    cached = ctx.get_company(C1, window=90).json()
    fresh = nocache_ctx.get_company(C1, window=90).json()
    assert cached["site_percentiles"] == fresh["site_percentiles"]
    assert cached["health_score"] == fresh["health_score"]


def test_company_metrics_are_never_cached(ctx):
    """只有会所分位数进缓存；企业自己的指标每次都现算，同一天补数立刻可见。"""
    before = ctx.get_company(C1, window=30).json()["metrics"]
    with ctx.session_factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=C6,
                stat_date=date(2026, 12, 4),
                resource_browse=400,
                last_event_at=utc(2026, 12, 4, 20, 0),
                created_by="cache.check",
            )
        )
        session.commit()
    after = ctx.get_company(C6, window=30).json()
    assert after["metrics"]["resource_actions"] == 440
    assert before["resource_actions"] == 12
    # 分位数仍是缓存里那份（TTL 内），所以 C6 的归一化先按旧 P90 算，这里只钉住「指标不缓存」
    assert after["health_score"]["resource_hall_behavior"]["raw"]["resource_actions"] == 440


def test_cache_can_be_cleared(ctx):
    ctx.get_company(C1, window=30)
    assert _stats(ctx)["entries"] == 1
    ctx.client.app.state.percentile_cache.clear()
    assert _stats(ctx)["entries"] == 0
    ctx.get_company(C1, window=30)
    assert _stats(ctx)["computes"] == 2


def test_cache_is_scoped_per_site_and_window(ctx):
    ctx.get_company(C1, window=30)
    ctx.get_company(C1, window=90)
    stats = _stats(ctx)
    assert stats["computes"] == 2
    assert stats["entries"] == 2
    # 换窗口命中各自缓存，不会把 30 天的 P90 拿去当 90 天的
    ctx.get_company(C1, window=90)
    assert _stats(ctx)["hits"] == 1


def test_cache_stats_are_exposed_for_ops(ctx):
    ctx.get_company(C1, window=30, token=SERVICE_TOKEN)
    stats = _stats(ctx)
    assert set(stats) == {
        "enabled", "ttl_seconds", "max_entries", "entries", "hits", "misses", "computes",
    }
    assert stats["max_entries"] >= 1
