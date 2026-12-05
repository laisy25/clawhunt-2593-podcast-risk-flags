"""请求/响应模型。字段与工单口径一致，枚举用 Literal，非法值由 FastAPI 直接给 422。"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RiskSource = Literal["ai", "staff"]
RiskType = Literal["third_party_info", "undisclosed_business_data", "unauthorized_brand", "other"]
RiskStatus = Literal["open", "removed", "authorized", "false_positive"]


class RiskFlagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: RiskSource
    risk_type: RiskType
    start_sec: int = Field(ge=0, description="标红在转写稿中的起始秒")
    end_sec: int = Field(gt=0, description="标红结束秒，必须大于 start_sec")
    transcript_excerpt: str = Field(min_length=1, max_length=2000)
    ai_confidence: float | None = Field(default=None, ge=0, le=1, description="仅 AI 产出填写")

    @field_validator("transcript_excerpt")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("transcript_excerpt 不能是空白")
        return value

    @model_validator(mode="after")
    def _check_ranges(self) -> "RiskFlagIn":
        if self.end_sec <= self.start_sec:
            raise ValueError("end_sec 必须大于 start_sec")
        if self.source == "staff" and self.ai_confidence is not None:
            raise ValueError("员工手动添加的标红不带 ai_confidence")
        return self


class RiskFlagImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flags: list[RiskFlagIn] = Field(min_length=1)


class RiskFlagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID | None
    episode_id: uuid.UUID
    source: str
    risk_type: str
    start_sec: int
    end_sec: int
    transcript_excerpt: str
    ai_confidence: float | None
    status: str
    resolution_note: str | None
    authorization_id: uuid.UUID | None
    resolved_by: uuid.UUID | None
    resolved_at: dt.datetime | None
    created_at: dt.datetime
    created_by: uuid.UUID | None
    updated_at: dt.datetime
    deleted_at: dt.datetime | None

    @field_validator("ai_confidence", mode="before")
    @classmethod
    def _decimal_to_float(cls, value):
        if isinstance(value, Decimal):
            return float(value)
        return value


class RiskFlagImportResponse(BaseModel):
    episode_id: uuid.UUID
    received: int
    inserted: int
    duplicates: int
    items: list[RiskFlagOut]


class RiskFlagPage(BaseModel):
    episode_id: uuid.UUID
    total: int
    limit: int
    offset: int
    items: list[RiskFlagOut]


class RiskFlagPatch(BaseModel):
    """处理一条标红。resolved_by 由网关注入的 X-User-Id 提供，不在正文里信任。"""

    model_config = ConfigDict(extra="forbid")

    status: RiskStatus
    resolution_note: str | None = Field(default=None, max_length=2000)
    authorization_id: uuid.UUID | None = None


class AuthorizationGateOut(BaseModel):
    episode_id: uuid.UUID
    open_count: int
    total_count: int
    passed: bool
    blocking_flag_ids: list[uuid.UUID]
    checked_at: dt.datetime


class HealthOut(BaseModel):
    status: str
    database: str
    app_version: str
