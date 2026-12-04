"""FastAPI 入口：两个指标接口 + 健康检查。

* GET  /api/track/metrics/company/{company_id}?window=30|90
* POST /api/track/metrics/companies            （一次最多 200 家）
* GET  /healthz

两个接口都只读日汇总表；响应头 `X-Data-As-Of` 给数据截至日期（= 采集水印 / 表内最大 stat_date）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .auth import Principal, require_metrics_reader, resolve_principal
from .config import Settings
from .db import Base, build_session_factory, create_engine_from_url
from .errors import TrackError
from .metrics import (
    PercentileCache,
    company_aggregates,
    company_payload,
    period_for,
    resolve_data_as_of,
    site_percentiles,
)
from .schemas import BatchMetricsRequest, WINDOW_CHOICES


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session = factory()
    try:
        yield session
    finally:
        session.close()


def _scope(request: Request) -> tuple[uuid.UUID, uuid.UUID]:
    """租户与会所来自网关透传的请求头，不接受客户端自报（IAM 桩）。"""
    raw_org = request.headers.get("x-org-id")
    raw_site = request.headers.get("x-site-id")
    if not raw_org or not raw_site:
        raise TrackError(
            "TRACK_MISSING_SCOPE",
            400,
            "缺少 X-Org-Id / X-Site-Id",
            {"hint": "由网关从登录上下文透传，不接受请求体自报"},
        )
    try:
        return uuid.UUID(raw_org), uuid.UUID(raw_site)
    except ValueError as exc:
        raise TrackError(
            "TRACK_BAD_SCOPE", 400, "X-Org-Id / X-Site-Id 不是合法 UUID", {"error": str(exc)}
        ) from exc


def _check_window(window: int) -> int:
    if window not in WINDOW_CHOICES:
        raise TrackError(
            "TRACK_BAD_WINDOW",
            422,
            "window 只支持 30 / 90",
            {"window": window, "allowed": list(WINDOW_CHOICES)},
        )
    return window


def _as_of_header(response: Response, settings: Settings, data_as_of) -> None:
    if data_as_of is not None:
        response.headers[settings.data_as_of_header] = data_as_of.isoformat()


def create_app(
    settings: Settings | None = None,
    *,
    engine=None,
    session_factory=None,
    create_schema: bool = False,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if engine is None:
        engine = create_engine_from_url(settings.database_url, echo=settings.sql_echo)
    if session_factory is None:
        session_factory = build_session_factory(engine)
    if create_schema:
        Base.metadata.create_all(engine)

    app = FastAPI(title="会员空间平台 · 埋点指标接口", version="1.0.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.percentile_cache = PercentileCache(
        settings.percentile_cache_ttl_seconds, settings.percentile_cache_max_entries
    )

    @app.exception_handler(TrackError)
    async def _track_error(_request: Request, exc: TrackError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # ctx 里可能带 ValueError 之类不可序列化对象，只回定位信息
        errors = [
            {"loc": list(err.get("loc", ())), "msg": err.get("msg"), "type": err.get("type")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "TRACK_BAD_REQUEST",
                    "message": "入参校验未通过",
                    "details": {"errors": errors},
                }
            },
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/track/metrics/company/{company_id}")
    def get_company_metrics(
        company_id: uuid.UUID,
        request: Request,
        response: Response,
        window: int = Query(default=30, description="30 或 90 天窗口"),
        session: Session = Depends(get_session),
        settings: Settings = Depends(get_settings),
    ) -> dict[str, Any]:
        org_id, site_id = _scope(request)
        principal: Principal = resolve_principal(request, settings)
        require_metrics_reader(principal, settings)
        _check_window(window)

        data_as_of = resolve_data_as_of(session, org_id, site_id)
        if data_as_of is None:
            raise TrackError(
                "TRACK_NO_DATA",
                404,
                "该会所尚无日汇总数据",
                {"org_id": str(org_id), "site_id": str(site_id)},
            )
        period = period_for(window, data_as_of)
        aggs = company_aggregates(session, org_id, site_id, period, [company_id])
        agg = aggs.get(company_id)
        if agg is None:
            raise TrackError(
                "TRACK_COMPANY_NO_DATA",
                404,
                "该企业在窗口内无日汇总数据",
                {
                    "company_id": str(company_id),
                    "period": period.as_dict(),
                    "data_as_of": data_as_of.isoformat(),
                },
            )
        p50, p90, sample, method = site_percentiles(
            session, org_id, site_id, period, request.app.state.percentile_cache
        )
        _as_of_header(response, settings, data_as_of)
        return company_payload(
            agg,
            org_id=org_id,
            site_id=site_id,
            period=period,
            data_as_of=data_as_of,
            p50=p50,
            p90=p90,
            sample_size=sample,
            method=method,
        )

    @app.post("/api/track/metrics/companies")
    def get_companies_metrics(
        body: BatchMetricsRequest,
        request: Request,
        response: Response,
        session: Session = Depends(get_session),
        settings: Settings = Depends(get_settings),
    ) -> dict[str, Any]:
        org_id, site_id = _scope(request)
        principal: Principal = resolve_principal(request, settings)
        require_metrics_reader(principal, settings)
        _check_window(body.window)
        if len(body.company_ids) > settings.max_batch_size:
            raise TrackError(
                "TRACK_BATCH_TOO_LARGE",
                422,
                f"一次最多查询 {settings.max_batch_size} 家企业",
                {"requested": len(body.company_ids), "max_batch_size": settings.max_batch_size},
            )

        data_as_of = resolve_data_as_of(session, org_id, site_id)
        if data_as_of is None:
            raise TrackError(
                "TRACK_NO_DATA",
                404,
                "该会所尚无日汇总数据",
                {"org_id": str(org_id), "site_id": str(site_id)},
            )
        period = period_for(body.window, data_as_of)
        # 去重但保序：响应顺序与请求顺序一致，调用方不用再对位
        unique_ids = list(dict.fromkeys(body.company_ids))
        aggs = company_aggregates(session, org_id, site_id, period, unique_ids)
        p50, p90, sample, method = site_percentiles(
            session, org_id, site_id, period, request.app.state.percentile_cache
        )
        items = [
            company_payload(
                aggs[cid],
                org_id=org_id,
                site_id=site_id,
                period=period,
                data_as_of=data_as_of,
                p50=p50,
                p90=p90,
                sample_size=sample,
                method=method,
            )
            for cid in unique_ids
            if cid in aggs
        ]
        missing = [str(cid) for cid in unique_ids if cid not in aggs]
        _as_of_header(response, settings, data_as_of)
        return {
            "window": body.window,
            "period": {**period.as_dict(), "data_as_of": data_as_of.isoformat()},
            "site_percentiles": {
                "metric": "resource_actions",
                "sample_size": sample,
                "method": method,
                "p50": p50,
                "p90": p90,
            },
            "requested": len(body.company_ids),
            "returned": len(items),
            "items": items,
            "missing": missing,
        }

    return app


app = create_app()
