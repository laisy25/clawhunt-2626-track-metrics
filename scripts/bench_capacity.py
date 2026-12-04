"""容量视角：万级会员企业（1 万 × 90 天 = 90 万行）下批量 200 家的延迟与降级依据。

     TRACK_CAPACITY_URL=postgresql+psycopg://... python scripts/bench_capacity.py

与 `bench_batch.py` 同接口同口径，只是把会所规模从 240 家放大到 1 万家，
用来回答「生产规模下这个接口还扛不扛得住、撑不住时怎么降级」。
输出写 `evidence/capacity-10k.txt`。
"""

from __future__ import annotations

import math
import os
import statistics
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, func, select, text  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import build_session_factory  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import TrackDailyCompany, TrackIngestWatermark  # noqa: E402
from scripts.demo_data import (  # noqa: E402
    DEMO_AS_OF,
    DEMO_MEMBER_TOKEN,
    DEMO_ORG,
    DEMO_SERVICE_TOKEN,
    DEMO_SITE,
    demo_company_ids,
    reset_schema,
)
from scripts.local_server import LocalServer  # noqa: E402

COMPANIES = int(os.environ.get("TRACK_CAPACITY_COMPANIES", "10000"))
DAYS = 90
BATCH = 200
ITERATIONS = 20
WARMUP = 3


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    low, high = math.floor(pos), math.ceil(pos)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def seed(session, ids: list[uuid.UUID]) -> int:
    rows = 0
    chunk: list[dict] = []
    for idx, company_id in enumerate(ids):
        for offset in range(DAYS):
            stat_date = DEMO_AS_OF - timedelta(days=offset)
            n = (idx * 31 + offset * 17) % 29
            chunk.append(
                {
                    "id": uuid.uuid4(),
                    "org_id": DEMO_ORG,
                    "site_id": DEMO_SITE,
                    "company_id": company_id,
                    "stat_date": stat_date,
                    "event_checkins": n % 3,
                    "resource_browse": n % 8,
                    "resource_publish": n % 5,
                    "resource_match": n % 6,
                    "faq_asks": n % 2,
                    "last_event_at": None,
                    "created_by": "capacity.seeder",
                }
            )
            rows += 1
            if len(chunk) >= 5000:
                session.execute(TrackDailyCompany.__table__.insert(), chunk)
                chunk = []
    if chunk:
        session.execute(TrackDailyCompany.__table__.insert(), chunk)
    session.add(
        TrackIngestWatermark(
            org_id=DEMO_ORG, site_id=DEMO_SITE, data_as_of=DEMO_AS_OF, created_by="capacity.seeder"
        )
    )
    session.commit()
    return rows


def main() -> int:
    url = os.environ.get("TRACK_CAPACITY_URL") or os.environ.get("TRACK_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        print("需要 TRACK_CAPACITY_URL=postgresql+psycopg://...", file=sys.stderr)
        return 2

    engine = create_engine(url, future=True)
    with engine.connect() as conn:
        version = conn.execute(text("SHOW server_version")).scalar_one()
    reset_schema(engine)
    factory = build_session_factory(engine)
    ids = demo_company_ids(COMPANIES)
    started = time.perf_counter()
    with factory() as session:
        rows = seed(session, ids)
    if engine.dialect.name == "postgresql":
        # 批量装载后不 ANALYZE，规划器会拿默认选择率把 (site_id, stat_date) 扫成全表；
        # 生产里 autovacuum 会做，这里显式做一次，避免把「统计信息缺失」误读成接口慢。
        with engine.connect() as conn:
            conn.execute(text("ANALYZE track_daily_company"))
            conn.commit()
    seed_seconds = time.perf_counter() - started

    settings = Settings(
        database_url=url,
        service_tokens=(DEMO_SERVICE_TOKEN,),
        member_tokens=(DEMO_MEMBER_TOKEN,),
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    headers = {
        "X-Org-Id": str(DEMO_ORG),
        "X-Site-Id": str(DEMO_SITE),
        "Authorization": f"Bearer {DEMO_SERVICE_TOKEN}",
    }
    payload = {"company_ids": [str(c) for c in ids[:BATCH]], "window": DAYS}

    with LocalServer(app) as server, server.client(timeout=120.0) as client:
        # 冷启动第一枪：分位数缓存为空，最贵的全会所扫描要真跑一遍
        began = time.perf_counter()
        cold = client.post("/api/track/metrics/companies", json=payload, headers=headers)
        cold_ms = (time.perf_counter() - began) * 1000
        assert cold.status_code == 200, cold.text

        for _ in range(WARMUP):
            assert client.post("/api/track/metrics/companies", json=payload, headers=headers).status_code == 200
        batch_samples: list[float] = []
        for _ in range(ITERATIONS):
            began = time.perf_counter()
            response = client.post("/api/track/metrics/companies", json=payload, headers=headers)
            batch_samples.append((time.perf_counter() - began) * 1000)
            assert response.status_code == 200, response.text
        single_samples: list[float] = []
        for _ in range(ITERATIONS):
            began = time.perf_counter()
            response = client.get(
                f"/api/track/metrics/company/{ids[0]}", params={"window": DAYS}, headers=headers
            )
            single_samples.append((time.perf_counter() - began) * 1000)
            assert response.status_code == 200, response.text
        cache_stats = app.state.percentile_cache.stats()

    with engine.connect() as conn:
        size = conn.execute(
            text("SELECT pg_size_pretty(pg_total_relation_size('track_daily_company'))")
        ).scalar_one()
        index_size = conn.execute(
            text("SELECT pg_size_pretty(pg_indexes_size('track_daily_company'))")
        ).scalar_one()
        counted = conn.execute(select(func.count()).select_from(TrackDailyCompany)).scalar_one()

    lines = [
        f"capacity benchmark · PostgreSQL {version} · uvicorn over 127.0.0.1",
        f"companies={COMPANIES} rows={rows} days={DAYS} data_as_of={DEMO_AS_OF.isoformat()}",
        f"table_rows_verified={counted} table_size={size} index_size={index_size}",
        f"seed_seconds={seed_seconds:.1f}",
        "",
        "batch 200 companies / window 90d:",
        f"  cold_first_request={cold_ms:.1f}ms  （分位数缓存为空，全会所扫描真跑一遍）",
        f"  warm p50={percentile(batch_samples, 0.5):.1f}ms  "
        f"p95={percentile(batch_samples, 0.95):.1f}ms  "
        f"p99={percentile(batch_samples, 0.99):.1f}ms  "
        f"max={max(batch_samples):.1f}ms  mean={statistics.fmean(batch_samples):.1f}ms",
        "single company / window 90d:",
        f"  warm p50={percentile(single_samples, 0.5):.1f}ms  "
        f"p95={percentile(single_samples, 0.95):.1f}ms  "
        f"mean={statistics.fmean(single_samples):.1f}ms",
        "",
        f"percentile_cache: {cache_stats}",
        "",
        f"budget_at_200_companies=P95<300ms（冷启动）->  "
        f"{'PASS' if cold_ms < 300 else 'OVER（靠缓存/日物化覆盖）'}",
        f"budget_at_200_companies=P95<300ms（稳态）->  "
        f"{'PASS' if percentile(batch_samples, 0.95) < 300 else 'OVER'}",
    ]
    output = "\n".join(lines) + "\n"
    target = ROOT / "evidence" / "capacity-10k.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(output, encoding="utf-8", newline="\n")
    print(output)
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
