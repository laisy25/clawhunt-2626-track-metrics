"""调用方识别与权限判定（IAM 桩）。

IAM 工单还没落地，本单先把「谁能调」定死：

* `service`（内部服务）与 `employee`（员工）可读行为指标；
* `member`（会员 token）一律 403——行为层数据只服务内部；
* 无 token / token 不识别 -> 401。

token -> 角色的映射来自环境变量（`TRACK_SERVICE_TOKENS` 等），不在代码里写死。
IAM 就绪后只需要换掉 `resolve_principal`，见 README「对接点」。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from .config import Settings
from .errors import TrackError

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "service": frozenset({"track.metrics.read"}),
    "employee": frozenset({"track.metrics.read"}),
    "member": frozenset(),  # 会员身份不持有任何行为层权限
}
INTERNAL_ROLES = frozenset({"service", "employee"})


@dataclass(frozen=True)
class Principal:
    role: str
    subject: str

    @property
    def is_internal(self) -> bool:
        return self.role in INTERNAL_ROLES

    def has_permission(self, code: str) -> bool:
        return code in ROLE_PERMISSIONS.get(self.role, frozenset())


def _bearer(request: Request) -> str | None:
    raw = request.headers.get("authorization") or ""
    if not raw.lower().startswith("bearer "):
        return None
    token = raw[7:].strip()
    return token or None


def resolve_principal(request: Request, settings: Settings) -> Principal:
    token = _bearer(request)
    if token:
        role = settings.role_for_token(token)
        if role is None:
            raise TrackError(
                "TRACK_UNAUTHENTICATED", 401, "调用方 token 无效", {"reason": "unknown_token"}
            )
        return Principal(role=role, subject=f"token:{token[:6]}")

    # 仅限本地/联调：IAM 未接入时用请求头直报身份，生产默认关闭
    if settings.allow_header_principal:
        declared = (request.headers.get("x-principal-type") or "").strip().lower()
        if declared in ROLE_PERMISSIONS:
            subject = (request.headers.get("x-principal-id") or "anonymous").strip() or "anonymous"
            return Principal(role=declared, subject=subject)

    raise TrackError(
        "TRACK_UNAUTHENTICATED",
        401,
        "缺少调用方身份",
        {"reason": "missing_credentials", "expected": "Authorization: Bearer <token>"},
    )


def require_metrics_reader(principal: Principal, settings: Settings) -> None:
    """会员 token 走这里拿 403；员工缺权限码同样 403。"""
    if not principal.is_internal:
        raise TrackError(
            "TRACK_BEHAVIOR_INTERNAL_ONLY",
            403,
            "行为层指标仅内部服务与员工可调用",
            {"role": principal.role, "required_roles": sorted(INTERNAL_ROLES)},
        )
    if not principal.has_permission(settings.required_permission):
        raise TrackError(
            "TRACK_FORBIDDEN",
            403,
            "缺少权限码",
            {"required_permission": settings.required_permission, "role": principal.role},
        )
