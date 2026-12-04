"""本地演示/基准用的虚构数据生成器（不含任何真实企业或个人信息）。

企业 UUID、行为计数都是确定性伪随机：同一 (companies, days) 每次生成同一批数，
便于复跑对比基准数字。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.db import Base
from app.models import TrackDailyCompany, TrackIngestWatermark

DEMO_ORG = uuid.UUID("10000000-0000-4000-8000-000000000001")
DEMO_SITE = uuid.UUID("10000000-0000-4000-8000-000000000002")
DEMO_AS_OF = date(2026, 12, 4)

DEMO_SERVICE_TOKEN = "demo-internal-service"
DEMO_EMPLOYEE_TOKEN = "demo-employee-001"
DEMO_MEMBER_TOKEN = "demo-member-001"


def reset_schema(engine) -> None:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def demo_company_ids(companies: int = 100) -> list[uuid.UUID]:
    return [uuid.UUID(int=0x2000_0000_0000_4000_8000_0000_00000000 + i) for i in range(companies)]


def seed_demo(session: Session, *, companies: int = 100, days: int = 90, as_of: date = DEMO_AS_OF) -> list[uuid.UUID]:
    ids = demo_company_ids(companies)
    rows: list[dict] = []
    for idx, company_id in enumerate(ids):
        for offset in range(days):
            stat_date = as_of - timedelta(days=offset)
            n = (idx * 31 + offset * 17) % 29
            if (idx + offset) % 11 == 0:
                n = 0  # 留一批「当天无行为」的日子，验证 active_days 不等于有行天数
            rows.append(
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
                    "last_event_at": (
                        None
                        if n == 0
                        else datetime(stat_date.year, stat_date.month, stat_date.day, 12, 30, tzinfo=timezone.utc)
                    ),
                    "created_by": "demo.seeder",
                }
            )
    for start in range(0, len(rows), 5000):
        session.execute(TrackDailyCompany.__table__.insert(), rows[start:start + 5000])
    session.add(
        TrackIngestWatermark(org_id=DEMO_ORG, site_id=DEMO_SITE, data_as_of=as_of, created_by="demo.seeder")
    )
    session.commit()
    return ids
