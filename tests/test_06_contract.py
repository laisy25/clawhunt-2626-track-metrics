"""接口契约与边界：窗口取值、租户/会所隔离、批量语义、错误信封。"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from app.models import TrackDailyCompany
from tests.support import (
    C1,
    C2,
    C3,
    C5,
    C6,
    C_OTHER,
    DATA_AS_OF,
    ORG,
    SITE,
    SERVICE_TOKEN,
    Ctx,
    utc,
)


def test_bad_window_values_are_rejected(ctx):
    for window in (0, 1, 31, 91, 365):
        response = ctx.get_company(C1, window=window)
        assert response.status_code == 422, (window, response.text)
        assert response.json()["error"]["code"] == "TRACK_BAD_WINDOW"

    response = ctx.client.post(
        "/api/track/metrics/companies",
        json={"company_ids": [str(C1)], "window": 7},
        headers=ctx.headers(SERVICE_TOKEN),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "TRACK_BAD_WINDOW"


def test_missing_scope_headers_is_400(ctx):
    response = ctx.client.get(
        f"/api/track/metrics/company/{C1}",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TRACK_MISSING_SCOPE"


def test_bad_scope_uuid_is_400(ctx):
    response = ctx.client.get(
        f"/api/track/metrics/company/{C1}",
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Org-Id": "not-a-uuid",
            "X-Site-Id": str(SITE),
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TRACK_BAD_SCOPE"


def test_batch_empty_list_is_422(ctx):
    response = ctx.client.post(
        "/api/track/metrics/companies",
        json={"company_ids": [], "window": 30},
        headers=ctx.headers(SERVICE_TOKEN),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "TRACK_BAD_REQUEST"


def test_batch_over_hard_cap_is_422(ctx):
    ids = [str(uuid.uuid4()) for _ in range(201)]
    response = ctx.client.post(
        "/api/track/metrics/companies",
        json={"company_ids": ids, "window": 30},
        headers=ctx.headers(SERVICE_TOKEN),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] in {"TRACK_BAD_REQUEST", "TRACK_BATCH_TOO_LARGE"}


def test_batch_over_configured_cap_is_422(strict_batch_ctx: Ctx):
    strict = strict_batch_ctx
    ids = [str(uuid.uuid4()) for _ in range(180)]
    response = strict.client.post(
        "/api/track/metrics/companies",
        json={"company_ids": ids, "window": 30},
        headers=strict.headers(SERVICE_TOKEN),
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "TRACK_BATCH_TOO_LARGE"
    assert body["error"]["details"]["max_batch_size"] == 150

    allowed = strict.client.post(
        "/api/track/metrics/companies",
        json={"company_ids": ids[:150], "window": 30},
        headers=strict.headers(SERVICE_TOKEN),
    )
    assert allowed.status_code == 200
    assert allowed.json()["returned"] == 0
    assert len(allowed.json()["missing"]) == 150


def test_batch_keeps_request_order_and_dedupes(ctx):
    order = [C6, C1, C2, C1, C6]
    body = ctx.batch(order, window=30).json()
    assert body["requested"] == 5
    assert body["returned"] == 3
    assert [item["company_id"] for item in body["items"]] == [str(C6), str(C1), str(C2)]
    assert body["missing"] == []


def test_batch_reports_unknown_ids_without_leaking_other_site(ctx):
    unknown = uuid.uuid4()
    body = ctx.batch([C1, C_OTHER, unknown], window=30).json()
    assert body["returned"] == 1
    assert body["items"][0]["company_id"] == str(C1)
    assert body["missing"] == [str(C_OTHER), str(unknown)]
    # 跨会所企业不得出现在 items 里
    assert all(item["company_id"] != str(C_OTHER) for item in body["items"])


def test_batch_with_no_data_company_reports_missing(ctx):
    body = ctx.batch([C1, C5], window=30).json()
    assert body["returned"] == 1
    assert body["missing"] == [str(C5)]
    assert body["items"][0]["company_id"] == str(C1)


def test_get_unknown_company_is_404(ctx):
    response = ctx.get_company(uuid.uuid4(), window=30)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRACK_COMPANY_NO_DATA"


def test_get_other_site_company_is_404_not_403(ctx):
    """租户隔离：别的会所的企业在本会所视角下就是「无数据」，不暴露存在性。"""
    response = ctx.get_company(C_OTHER, window=30)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TRACK_COMPANY_NO_DATA"


def test_soft_deleted_company_rows_are_invisible(ctx):
    company = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000008")
    with ctx.session_factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=company,
                stat_date=date(2026, 12, 2),
                resource_browse=5,
                last_event_at=utc(2026, 12, 2, 10, 0),
                created_by="seed.fixture",
                deleted_at=utc(2026, 12, 3, 0, 0),
            )
        )
        session.commit()
    assert ctx.get_company(company, window=30).status_code == 404
    body = ctx.batch([company], window=30).json()
    assert body["returned"] == 0
    assert body["missing"] == [str(company)]


def test_healthz_is_open(ctx):
    response = ctx.client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_percentiles_survive_single_company_site(ctx, empty_ctx: Ctx):
    """只有一家企业时 P50 = P90 = 它自己的值，归一化为 1.0（不崩、不除零）。"""
    company = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000009")
    with empty_ctx.session_factory() as session:
        session.add(
            TrackDailyCompany(
                org_id=ORG,
                site_id=SITE,
                company_id=company,
                stat_date=DATA_AS_OF,
                resource_browse=7,
                resource_match=3,
                last_event_at=utc(2026, 12, 4, 8, 0),
                created_by="seed.fixture",
            )
        )
        session.commit()
    body = empty_ctx.get_company(company, window=30).json()
    assert body["site_percentiles"]["sample_size"] == 1
    assert body["site_percentiles"]["p50"] == pytest.approx(10.0)
    assert body["site_percentiles"]["p90"] == pytest.approx(10.0)
    assert body["health_score"]["resource_hall_behavior"]["normalized"] == 1.0
