"""测试共用常量、夹具数据与调用助手。所有 UUID/数字都是虚构值，不含真实企业或个人信息。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone

from fastapi.testclient import TestClient

from app.models import TrackDailyCompany, TrackIngestWatermark

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_ORG = uuid.UUID("33333333-3333-4333-8333-333333333333")
OTHER_SITE = uuid.UUID("44444444-4444-4444-8444-444444444444")

C1 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")  # 有 30/90 天数据，跨窗口差异
C2 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")  # 单行，含一条软删行
C3 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000003")  # 有全零行（不算活跃）+ 只有 faq
C5 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000005")  # 只在窗口外
C6 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000006")  # 资源大厅重度用户，撑起 P90
C_OTHER = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000004")  # 属于另一个会所

DATA_AS_OF = date(2026, 12, 4)

SERVICE_TOKEN = "svc-internal-2626"
EMPLOYEE_TOKEN = "emp-2626"
MEMBER_TOKEN = "mem-2626"


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


@dataclass
class Ctx:
    client: TestClient
    session_factory: object
    settings: object
    service_token: str = SERVICE_TOKEN
    employee_token: str = EMPLOYEE_TOKEN
    member_token: str = MEMBER_TOKEN
    org_id: uuid.UUID = ORG
    site_id: uuid.UUID = SITE

    def headers(self, token: str | None = None, *, site_id: uuid.UUID | None = None) -> dict[str, str]:
        headers = {"X-Org-Id": str(self.org_id), "X-Site-Id": str(site_id or self.site_id)}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def get_company(self, company_id: uuid.UUID, window: int = 30, token: str | None = None):
        return self.client.get(
            f"/api/track/metrics/company/{company_id}",
            params={"window": window},
            headers=self.headers(token if token is not None else self.service_token),
        )

    def batch(self, company_ids, window: int = 30, token: str | None = None):
        return self.client.post(
            "/api/track/metrics/companies",
            json={"company_ids": [str(c) for c in company_ids], "window": window},
            headers=self.headers(token if token is not None else self.service_token),
        )


def _row(company_id: uuid.UUID, stat_date: date, **kwargs) -> TrackDailyCompany:
    payload = dict(
        org_id=ORG,
        site_id=SITE,
        company_id=company_id,
        stat_date=stat_date,
        created_by="seed.fixture",
    )
    payload.update(kwargs)
    return TrackDailyCompany(**payload)


def seed(session) -> dict[str, date]:
    """固定的虚构数据。字段手算值见 tests/test_01_consistency.py 的期望表。"""
    rows = [
        # C1：30 天窗口内 2 个活跃日；9-20 那行只在 90 天窗口里
        _row(C1, date(2026, 11, 20), event_checkins=2, resource_browse=5,
             resource_publish=1, resource_match=3, faq_asks=1,
             last_event_at=utc(2026, 11, 20, 11, 0)),
        _row(C1, date(2026, 12, 4), event_checkins=1, resource_browse=2,
             resource_match=1, last_event_at=utc(2026, 12, 4, 9, 30)),
        _row(C1, date(2026, 9, 20), resource_browse=1, last_event_at=utc(2026, 9, 20, 8, 0)),
        _row(C1, date(2026, 8, 1), event_checkins=9, resource_browse=9,
             resource_publish=9, resource_match=9, faq_asks=9,
             last_event_at=utc(2026, 8, 1, 12, 0)),  # 两个窗口都排除
        # C2：单行 + 一条软删行（软删行不得计入）
        _row(C2, date(2026, 11, 6), resource_browse=4, resource_match=1,
             last_event_at=utc(2026, 11, 6, 15, 0)),
        _row(C2, date(2026, 11, 7), resource_browse=100, resource_match=100,
             last_event_at=utc(2026, 11, 7, 15, 0),
             deleted_at=utc(2026, 11, 8, 1, 0)),
        # C3：两天全零（不算活跃）+ 一天只有 FAQ
        _row(C3, date(2026, 11, 10)),
        _row(C3, date(2026, 11, 11)),
        _row(C3, date(2026, 11, 12), faq_asks=3, last_event_at=utc(2026, 11, 12, 10, 0)),
        # C5：只有窗口外数据
        _row(C5, date(2026, 8, 1), resource_browse=7, last_event_at=utc(2026, 8, 1, 9, 0)),
        # C6：资源大厅重度用户
        _row(C6, date(2026, 11, 15), resource_browse=25, resource_publish=5,
             resource_match=10, last_event_at=utc(2026, 11, 15, 16, 0)),
        # 另一个会所的企业：本会所接口不得返回
        TrackDailyCompany(
            org_id=OTHER_ORG,
            site_id=OTHER_SITE,
            company_id=C_OTHER,
            stat_date=date(2026, 12, 4),
            event_checkins=0,
            resource_browse=99,
            resource_publish=0,
            resource_match=0,
            faq_asks=0,
            last_event_at=utc(2026, 12, 4, 18, 0),
            created_by="seed.fixture",
        ),
    ]
    session.add_all(rows)
    # 本会所有水印；另一个会所故意不放水印，用来验证「退回表内最大 stat_date」
    session.add(
        TrackIngestWatermark(
            org_id=ORG,
            site_id=SITE,
            data_as_of=DATA_AS_OF,
            created_by="seed.fixture",
        )
    )
    session.commit()
    return {"data_as_of": DATA_AS_OF}


def seed_bench(session, *, companies: int = 240, days: int = 90, as_of: date = DATA_AS_OF) -> list[uuid.UUID]:
    """批量基准数据：240 家企业 × 90 天，一天一行，确定性伪随机计数。

    企业 id 与 `scripts/bench_batch.py` 用同一个生成器（`scripts.demo_data.demo_company_ids`），
    所以进程内基准与 PG 基准跑的是同一批 200 家企业，指纹一致。
    """
    from datetime import timedelta

    from scripts.demo_data import demo_company_ids

    ids = demo_company_ids(companies)
    payload: list[dict] = []
    for idx, company_id in enumerate(ids):
        for offset in range(days):
            stat_date = as_of - timedelta(days=offset)
            seed_value = (idx * 37 + offset * 11) % 23
            payload.append(
                {
                    "id": uuid.uuid4(),
                    "org_id": ORG,
                    "site_id": SITE,
                    "company_id": company_id,
                    "stat_date": stat_date,
                    "event_checkins": seed_value % 3,
                    "resource_browse": seed_value % 7,
                    "resource_publish": seed_value % 4,
                    "resource_match": seed_value % 5,
                    "faq_asks": seed_value % 2,
                    "last_event_at": utc(stat_date.year, stat_date.month, stat_date.day, 12, 0),
                    "created_by": "seed.bench",
                }
            )
    for start in range(0, len(payload), 5000):
        session.execute(TrackDailyCompany.__table__.insert(), payload[start:start + 5000])
    session.add(
        TrackIngestWatermark(org_id=ORG, site_id=SITE, data_as_of=as_of, created_by="seed.bench")
    )
    session.commit()
    return ids
