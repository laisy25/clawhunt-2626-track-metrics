"""运行配置：全部来自环境变量，不在代码里落任何密钥。

真实部署由部署平台注入 `TRACK_DATABASE_URL` 与三类调用方 token 列表；
测试用 `Settings(...)` 直接构造，避免读宿主环境。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _csv(raw: str | None) -> tuple[str, ...]:
    """逗号分隔 -> 去空去重元组。"""
    if not raw:
        return ()
    items = [part.strip() for part in raw.split(",")]
    return tuple(dict.fromkeys(item for item in items if item))


def _as_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """一个进程一套配置，构造后不可变。"""

    database_url: str = "sqlite+pysqlite:///:memory:"
    service_tokens: tuple[str, ...] = field(default_factory=tuple)
    employee_tokens: tuple[str, ...] = field(default_factory=tuple)
    member_tokens: tuple[str, ...] = field(default_factory=tuple)
    required_permission: str = "track.metrics.read"
    allow_header_principal: bool = False
    max_batch_size: int = 200
    allowed_windows: tuple[int, ...] = (30, 90)
    data_as_of_header: str = "X-Data-As-Of"
    percentile_cache_ttl_seconds: float = 60.0
    percentile_cache_max_entries: int = 256
    sql_echo: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ.get("TRACK_DATABASE_URL", "sqlite+pysqlite:///:memory:"),
            service_tokens=_csv(os.environ.get("TRACK_SERVICE_TOKENS")),
            employee_tokens=_csv(os.environ.get("TRACK_EMPLOYEE_TOKENS")),
            member_tokens=_csv(os.environ.get("TRACK_MEMBER_TOKENS")),
            required_permission=os.environ.get("TRACK_REQUIRED_PERMISSION", "track.metrics.read"),
            allow_header_principal=_as_bool(os.environ.get("TRACK_ALLOW_HEADER_PRINCIPAL")),
            max_batch_size=int(os.environ.get("TRACK_MAX_BATCH_SIZE", "200")),
            percentile_cache_ttl_seconds=float(
                os.environ.get("TRACK_PERCENTILE_CACHE_TTL", "60")
            ),
            percentile_cache_max_entries=int(
                os.environ.get("TRACK_PERCENTILE_CACHE_MAX_ENTRIES", "256")
            ),
            sql_echo=_as_bool(os.environ.get("TRACK_SQL_ECHO")),
        )

    def role_for_token(self, token: str) -> str | None:
        """token -> 调用方角色；未知 token 返回 None（由接口层回 401）。"""
        if token in self.service_tokens:
            return "service"
        if token in self.employee_tokens:
            return "employee"
        if token in self.member_tokens:
            return "member"
        return None
