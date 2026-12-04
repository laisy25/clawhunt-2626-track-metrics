"""统一错误信封：{"error": {"code", "message", "details"}}。

接口层只抛 TrackError，由 app.main 注册的处理器转 JSON，避免各路由各写一套格式。
"""

from __future__ import annotations


class TrackError(Exception):
    def __init__(
        self,
        code: str,
        status_code: int,
        message: str,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message
        self.details = details or {}
