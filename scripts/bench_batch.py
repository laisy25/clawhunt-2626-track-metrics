"""真 PostgreSQL 16 上的批量基准：200 家企业、窗口 90 天，P95 < 300 ms。

跑法：
    TRACK_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:PORT/track2626 \
        python scripts/bench_batch.py

与 `tests/test_02_batch_benchmark.py`（进程内 SQLite）同口径：同样 240 家 × 90 天，
同样取 200 家的 90 天窗口；差别是这里走真 uvicorn + 真 PostgreSQL，计时含 HTTP 往返。
输出同时写 `evidence/batch-bench.txt`。
"""

from __future__ import annotations

import math
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import build_session_factory  # noqa: E402
from app.main import create_app  # noqa: E402
from scripts.demo_data import (  # noqa: E402
    DEMO_AS_OF,
    DEMO_EMPLOYEE_TOKEN,
    DEMO_MEMBER_TOKEN,
    DEMO_ORG,
    DEMO_SERVICE_TOKEN,
    DEMO_SITE,
    dataset_checksum,
    dataset_manifest,
    reset_schema,
    seed_demo,
)
from scripts.local_server import LocalServer  # noqa: E402

BATCH = 200
COMPANIES = 240
DAYS = 90
ITERATIONS = 40
WARMUP = 5
BUDGET_MS = 300.0


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    low, high = math.floor(pos), math.ceil(pos)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def main() -> int:
    url = os.environ.get("TRACK_DATABASE_URL")
    if not url or not url.startswith("postgresql"):
        print("需要 TRACK_DATABASE_URL=postgresql+psycopg://...", file=sys.stderr)
        return 2

    engine = create_engine(url, future=True)
    with engine.connect() as conn:
        version = conn.execute(text("SHOW server_version")).scalar_one()
    reset_schema(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        ids = seed_demo(session, companies=COMPANIES, days=DAYS, as_of=DEMO_AS_OF)
    if engine.dialect.name == "postgresql":
        # 批量装载后补统计信息，否则规划器可能把日期范围扫成全表（生产由 autovacuum 负责）
        with engine.connect() as conn:
            conn.execute(text("ANALYZE track_daily_company"))
            conn.commit()

    # 数据集自证：200 个 id、选取规则、指纹一起落盘，验收时可逐项核对
    chosen = ids[:BATCH]
    checksum = dataset_checksum(chosen)
    manifest_path = ROOT / "evidence" / "batch-bench-dataset.txt"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        dataset_manifest(ids, batch=BATCH, days=DAYS, as_of=DEMO_AS_OF), encoding="utf-8", newline="\n"
    )

    settings = Settings(
        database_url=url,
        service_tokens=(DEMO_SERVICE_TOKEN,),
        employee_tokens=(DEMO_EMPLOYEE_TOKEN,),
        member_tokens=(DEMO_MEMBER_TOKEN,),
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    headers = {
        "X-Org-Id": str(DEMO_ORG),
        "X-Site-Id": str(DEMO_SITE),
        "Authorization": f"Bearer {DEMO_SERVICE_TOKEN}",
    }
    payload = {"company_ids": [str(c) for c in ids[:BATCH]], "window": 90}

    lines: list[str] = []
    with LocalServer(app) as server, server.client(timeout=60.0) as client:
        # 冷启动一枪：分位数缓存为空（缓存开时最能反映最坏一次）
        began = time.perf_counter()
        cold = client.post("/api/track/metrics/companies", json=payload, headers=headers)
        cold_ms = (time.perf_counter() - began) * 1000
        assert cold.status_code == 200, cold.text

        for _ in range(WARMUP):
            probe = client.post("/api/track/metrics/companies", json=payload, headers=headers)
            assert probe.status_code == 200, probe.text
        samples: list[float] = []
        for _ in range(ITERATIONS):
            started = time.perf_counter()
            response = client.post("/api/track/metrics/companies", json=payload, headers=headers)
            elapsed = (time.perf_counter() - started) * 1000
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["returned"] == BATCH, body["returned"]
            samples.append(elapsed)

    p50, p95, p99 = (percentile(samples, q) for q in (0.5, 0.95, 0.99))
    header = {
        "companies": COMPANIES,
        "requested": BATCH,
        "window": DAYS,
        "iterations": ITERATIONS,
        "warmup": WARMUP,
        "pg": version,
        "as_of": DEMO_AS_OF.isoformat(),
        "p50_ms": round(p50, 1),
        "p95_ms": round(p95, 1),
        "p99_ms": round(p99, 1),
        "max_ms": round(max(samples), 1),
        "mean_ms": round(statistics.fmean(samples), 1),
        "budget_ms": BUDGET_MS,
    }
    lines.append("batch benchmark · PostgreSQL " + version + " · uvicorn over 127.0.0.1")
    lines.append(f"companies={COMPANIES} requested={BATCH} window={DAYS}d iterations={ITERATIONS}")
    lines.append(f"data_as_of={DEMO_AS_OF.isoformat()}")
    lines.append(f"dataset_checksum_sha256={checksum}  (200 ids in evidence/batch-bench-dataset.txt)")
    lines.append(f"selection=按 i 升序取前 {BATCH} 家，企业 id = uuid(int=0x2000_0000_0000_4000_8000_0000_00000000 + i)")
    lines.append("")
    lines.append(
        f"cold_first_request={cold_ms:.1f}ms（分位数缓存为空那一次）  "
        f"warm p50={p50:.1f}ms  p95={p95:.1f}ms  p99={p99:.1f}ms  max={max(samples):.1f}ms"
    )
    lines.append("")
    lines.append(f"mean={statistics.fmean(samples):.1f}ms  min={min(samples):.1f}ms")
    lines.append("")
    lines.append("PASS" if p95 < BUDGET_MS else "FAIL")
    lines.append(f"budget: P95 < {BUDGET_MS:.0f}ms")

    output = "\n".join(lines) + "\n"
    target = ROOT / "evidence" / "batch-bench.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(output, encoding="utf-8", newline="\n")
    print(output)
    engine.dispose()
    return 0 if p95 < BUDGET_MS else 1


if __name__ == "__main__":
    raise SystemExit(main())
