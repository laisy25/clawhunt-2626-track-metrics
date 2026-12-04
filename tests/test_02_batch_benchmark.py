"""验收 2：批量查询 200 家企业 P95 < 300 ms。

基准用 240 家企业 × 90 天的日汇总数据：一次取其中 200 家、窗口 90 天（最宽的扫描）。
计时只含「发请求 -> 拿完整 JSON」这一段，取 40 次采样的 P95，并把 P50/P95/P99 打到测试输出，
再由 `evidence/tests.txt` 留存；真 PostgreSQL 上的同口径基准见 `scripts/bench_batch.py`。
"""

from __future__ import annotations

import math
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Base, build_session_factory, create_engine_from_url
from app.main import create_app
from tests.support import (
    DATA_AS_OF,
    EMPLOYEE_TOKEN,
    MEMBER_TOKEN,
    ORG,
    SERVICE_TOKEN,
    SITE,
    Ctx,
    seed_bench,
)

BATCH_SIZE = 200
ITERATIONS = 40
WARMUP = 5
P95_BUDGET_MS = 300.0


@pytest.fixture(scope="module")
def bench_ctx(tmp_path_factory):
    workdir = tmp_path_factory.mktemp("bench")
    db_url = f"sqlite+pysqlite:///{workdir / 'bench.db'}"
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
    with factory() as session:
        company_ids = seed_bench(session, companies=240, days=90, as_of=DATA_AS_OF)
    return Ctx(
        client=TestClient(app),
        session_factory=factory,
        settings=settings,
    ), company_ids


def _percentile(samples: list[float], p: float) -> float:
    ordered = sorted(samples)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    low, high = math.floor(pos), math.ceil(pos)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def test_acceptance2_batch_200_companies_p95_under_300ms(bench_ctx):
    ctx, company_ids = bench_ctx
    targets = company_ids[:BATCH_SIZE]

    for _ in range(WARMUP):
        warm = ctx.batch(targets, window=90)
        assert warm.status_code == 200, warm.text

    samples: list[float] = []
    for _ in range(ITERATIONS):
        started = time.perf_counter()
        response = ctx.batch(targets, window=90)
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["returned"] == BATCH_SIZE
        samples.append(elapsed_ms)

    p50 = _percentile(samples, 0.50)
    p95 = _percentile(samples, 0.95)
    p99 = _percentile(samples, 0.99)
    print(
        f"\n[batch-bench] companies={BATCH_SIZE} window=90 iterations={ITERATIONS} "
        f"p50={p50:.1f}ms p95={p95:.1f}ms p99={p99:.1f}ms max={max(samples):.1f}ms "
        f"budget={P95_BUDGET_MS:.0f}ms"
    )
    assert p95 < P95_BUDGET_MS, f"P95 {p95:.1f}ms 超出 {P95_BUDGET_MS:.0f}ms 预算"


def test_acceptance2_batch_payload_carries_as_of_and_percentiles(bench_ctx):
    ctx, company_ids = bench_ctx
    response = ctx.batch(company_ids[:BATCH_SIZE], window=90)
    body = response.json()
    assert response.headers["X-Data-As-Of"] == DATA_AS_OF.isoformat()
    assert body["period"]["data_as_of"] == DATA_AS_OF.isoformat()
    assert body["site_percentiles"]["sample_size"] == 240
    assert body["site_percentiles"]["p50"] is not None
    assert body["site_percentiles"]["p90"] >= body["site_percentiles"]["p50"]
    first = body["items"][0]
    assert first["health_score"]["resource_hall_behavior"]["weight"] == 0.2


def test_acceptance2_batch_cap_rejects_201(bench_ctx):
    ctx, company_ids = bench_ctx
    over = company_ids[:201]
    response = ctx.batch(over, window=90)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] in {"TRACK_BATCH_TOO_LARGE", "TRACK_BAD_REQUEST"}


def test_acceptance2_exactly_200_is_allowed(bench_ctx):
    ctx, company_ids = bench_ctx
    response = ctx.batch(company_ids[:200], window=30)
    assert response.status_code == 200, response.text
    assert response.json()["returned"] == 200
