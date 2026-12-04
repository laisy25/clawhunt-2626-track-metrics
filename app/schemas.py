"""入参模型。响应体在 README 有完整字段表，接口层直接返回 dict 以免两处口径漂移。

窗口取值统一由路由层用 `_check_window` 判（GET/POST 同一个错误码 `TRACK_BAD_WINDOW`），
模型这边只限制类型与批量条数上限，避免两套校验给出两种错误码。
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

WINDOW_CHOICES = (30, 90)
HARD_BATCH_CAP = 200


class BatchMetricsRequest(BaseModel):
    company_ids: list[uuid.UUID] = Field(min_length=1, max_length=HARD_BATCH_CAP)
    window: int = Field(default=30, description="30 或 90 天窗口")
