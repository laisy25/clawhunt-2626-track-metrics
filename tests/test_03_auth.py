"""验收 3：会员 token 调用返回 403。

行为层数据只给内部服务与员工。这里固定三条边界：
会员 -> 403（且响应体不含任何指标数值）、无凭证/无效 token -> 401、员工与服务 token -> 200。
"""

from __future__ import annotations

from tests.support import C1, C2, C3, EMPLOYEE_TOKEN, MEMBER_TOKEN, SERVICE_TOKEN


def test_acceptance3_member_token_gets_403_on_single_endpoint(ctx):
    response = ctx.get_company(C1, window=30, token=MEMBER_TOKEN)
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["error"]["code"] == "TRACK_BEHAVIOR_INTERNAL_ONLY"
    assert body["error"]["details"]["role"] == "member"
    # 关键：拒绝时不能把行为数值带出来
    assert "metrics" not in body
    assert "items" not in body


def test_acceptance3_member_token_gets_403_on_batch_endpoint(ctx):
    response = ctx.batch([C1, C2, C3], window=90, token=MEMBER_TOKEN)
    assert response.status_code == 403, response.text
    body = response.json()
    assert body["error"]["code"] == "TRACK_BEHAVIOR_INTERNAL_ONLY"
    assert "items" not in body
    assert "site_percentiles" not in body


def test_acceptance3_member_token_403_carries_no_data_as_of(ctx):
    """拒绝响应也不泄露数据截止日期（那同样是内部口径）。"""
    response = ctx.get_company(C1, window=30, token=MEMBER_TOKEN)
    assert response.status_code == 403
    assert "x-data-as-of" not in {key.lower() for key in response.headers}


def test_acceptance3_service_and_employee_tokens_are_allowed(ctx):
    for token in (SERVICE_TOKEN, EMPLOYEE_TOKEN):
        single = ctx.get_company(C1, window=30, token=token)
        assert single.status_code == 200, single.text
        batch = ctx.batch([C1, C2], window=30, token=token)
        assert batch.status_code == 200, batch.text


def test_acceptance3_missing_credentials_is_401(ctx):
    response = ctx.client.get(f"/api/track/metrics/company/{C1}", headers=ctx.headers())
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TRACK_UNAUTHENTICATED"


def test_acceptance3_unknown_token_is_401(ctx):
    response = ctx.get_company(C1, window=30, token="forged-token")
    assert response.status_code == 401
    assert response.json()["error"]["details"]["reason"] == "unknown_token"


def test_acceptance3_employee_missing_permission_is_403(ctx, monkeypatch):
    """员工身份但权限码不足时同样 403，不会因为「是内部人」就放行。"""
    from app import auth

    original = auth.ROLE_PERMISSIONS["employee"]
    monkeypatch.setitem(auth.ROLE_PERMISSIONS, "employee", frozenset())
    try:
        response = ctx.get_company(C1, window=30, token=EMPLOYEE_TOKEN)
    finally:
        auth.ROLE_PERMISSIONS["employee"] = original
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "TRACK_FORBIDDEN"


def test_acceptance3_header_principal_stub_only_when_enabled(ctx, header_principal_ctx):
    # 默认关闭：只带 X-Principal-Type 不给过
    off = ctx.client.get(
        f"/api/track/metrics/company/{C1}",
        headers={**ctx.headers(), "X-Principal-Type": "employee"},
    )
    assert off.status_code == 401

    # 联调模式打开：员工头可以直接调，会员头仍 403
    employee = header_principal_ctx.client.get(
        f"/api/track/metrics/company/{C1}",
        headers={**header_principal_ctx.headers(), "X-Principal-Type": "employee",
                 "X-Principal-Id": "emp-9527"},
    )
    assert employee.status_code == 200, employee.text

    member = header_principal_ctx.client.get(
        f"/api/track/metrics/company/{C1}",
        headers={**header_principal_ctx.headers(), "X-Principal-Type": "member",
                 "X-Principal-Id": "m-1001"},
    )
    assert member.status_code == 403
