"""请求上下文：org_id / 操作人。真实部署由网关解析登录态后注入这两个头，
本单不做登录，只做「必须有组织」和「组织间隔离」。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Header

from app.config import get_settings
from app.errors import Unprocessable


@dataclass(frozen=True)
class RequestContext:
    org_id: uuid.UUID
    user_id: uuid.UUID | None


def _parse_uuid(raw: str | None, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError, AttributeError) as exc:
        raise Unprocessable("invalid_uuid", f"{field} 必须是 UUID", field=field) from exc


def get_context(
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> RequestContext:
    org_id = _parse_uuid(x_org_id, "X-Org-Id") if x_org_id else get_settings().default_org_id
    user_id = _parse_uuid(x_user_id, "X-User-Id") if x_user_id else None
    return RequestContext(org_id=org_id, user_id=user_id)
