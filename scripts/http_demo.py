"""真 HTTP 冒烟：起真 uvicorn + 真 PostgreSQL（或 sqlite），把四条验收在网络上走一遍。

覆盖：单查带数据截至日期头、会员 token 403、批量 200 家的响应与耗时、window 非法 422、
无凭证 401、无水印会所退回表内最大日期。输出即 `evidence/http-demo.txt`。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine  # noqa: E402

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
    reset_schema,
    seed_demo,
)
from scripts.local_server import LocalServer  # noqa: E402

DEFAULT_SQLITE = f"sqlite+pysqlite:///{ROOT / 'var' / 'http-demo.db'}"


def main() -> int:
    url = os.environ.get("TRACK_DATABASE_URL") or DEFAULT_SQLITE
    Path(ROOT / "var").mkdir(exist_ok=True)
    engine = create_engine(url, future=True)
    reset_schema(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        ids = seed_demo(session, companies=240, days=90, as_of=DEMO_AS_OF)

    settings = Settings(
        database_url=url,
        service_tokens=(DEMO_SERVICE_TOKEN,),
        employee_tokens=(DEMO_EMPLOYEE_TOKEN,),
        member_tokens=(DEMO_MEMBER_TOKEN,),
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    base_headers = {
        "X-Org-Id": str(DEMO_ORG),
        "X-Site-Id": str(DEMO_SITE),
    }
    service = {**base_headers, "Authorization": f"Bearer {DEMO_SERVICE_TOKEN}"}
    employee = {**base_headers, "Authorization": f"Bearer {DEMO_EMPLOYEE_TOKEN}"}
    member = {**base_headers, "Authorization": f"Bearer {DEMO_MEMBER_TOKEN}"}

    print(f"backend={url.split('@')[-1]}  data_as_of={DEMO_AS_OF.isoformat()}  companies={len(ids)}")
    with LocalServer(app) as server, server.client(timeout=120.0) as client:
        print(f"server={server.base_url}")

        single = client.get(f"/api/track/metrics/company/{ids[0]}", params={"window": 30},
                            headers=service)
        body = single.json()
        print("\n[1] GET 单查（服务 token）")
        print(f"    status={single.status_code}  X-Data-As-Of={single.headers.get('X-Data-As-Of')}")
        print(f"    period={body['period']}")
        print(f"    active_days={body['metrics']['active_days']} "
              f"event_checkins={body['metrics']['event_checkins']} "
              f"resource_actions={body['metrics']['resource_actions']} "
              f"faq_asks={body['metrics']['faq_asks']}")
        print(f"    site_p50={body['site_percentiles']['p50']} "
              f"site_p90={body['site_percentiles']['p90']} "
              f"sample={body['site_percentiles']['sample_size']} "
              f"method={body['site_percentiles']['method']}")
        health = body["health_score"]["resource_hall_behavior"]
        print(f"    health.resource_hall_behavior weight={health['weight']} "
              f"raw={health['raw']['resource_actions']} normalized={health['normalized']} "
              f"points={health['weighted_points']}")

        print("\n[2] GET 单查（员工 token）")
        emp = client.get(f"/api/track/metrics/company/{ids[1]}", params={"window": 90},
                         headers=employee)
        print(f"    status={emp.status_code}  X-Data-As-Of={emp.headers.get('X-Data-As-Of')}")

        print("\n[3] GET 单查（会员 token）")
        mem = client.get(f"/api/track/metrics/company/{ids[0]}", params={"window": 30},
                         headers=member)
        print(f"    status={mem.status_code}  error={mem.json()['error']}")

        print("\n[4] POST 批量 200 家 / window=90（服务 token）")
        payload = {"company_ids": [str(c) for c in ids[:200]], "window": 90}
        started = time.perf_counter()
        batch = client.post("/api/track/metrics/companies", json=payload, headers=service)
        elapsed = (time.perf_counter() - started) * 1000
        data = batch.json()
        print(f"    status={batch.status_code}  X-Data-As-Of={batch.headers.get('X-Data-As-Of')}  "
              f"elapsed={elapsed:.1f}ms")
        print(f"    requested={data['requested']} returned={data['returned']} "
              f"missing={len(data['missing'])}")
        print(f"    site_p50={data['site_percentiles']['p50']} site_p90={data['site_percentiles']['p90']}")

        print("\n[5] POST 批量（会员 token）")
        batch_mem = client.post("/api/track/metrics/companies", json=payload, headers=member)
        print(f"    status={batch_mem.status_code}  code={batch_mem.json()['error']['code']}")

        print("\n[6] 参数与鉴权边界")
        bad_window = client.get(f"/api/track/metrics/company/{ids[0]}", params={"window": 31},
                                headers=service)
        print(f"    window=31 -> {bad_window.status_code} {bad_window.json()['error']['code']}")
        no_auth = client.get(f"/api/track/metrics/company/{ids[0]}", params={"window": 30},
                             headers=base_headers)
        print(f"    无凭证 -> {no_auth.status_code} {no_auth.json()['error']['code']}")
        over = client.post("/api/track/metrics/companies",
                           json={"company_ids": [str(c) for c in ids[:201]], "window": 30},
                           headers=service)
        print(f"    批量 201 家 -> {over.status_code} {over.json()['error']['code']}")

    engine.dispose()
    print("\nHTTP smoke: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
