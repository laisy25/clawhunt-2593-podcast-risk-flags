"""播客标红复核队列的 HTTP 接口。前缀与工单约定一致。"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_session
from app.deps import RequestContext, get_context
from app.schemas import (
    AuthorizationGateOut,
    RiskFlagImportRequest,
    RiskFlagImportResponse,
    RiskFlagOut,
    RiskFlagPage,
    RiskFlagPatch,
)
from app.services import risk_flags as service

router = APIRouter(prefix="/api/admin/podcast", tags=["podcast-risk-flags"])

RiskStatusFilter = Literal["open", "removed", "authorized", "false_positive"]
RiskSourceFilter = Literal["ai", "staff"]
RiskTypeFilter = Literal["third_party_info", "undisclosed_business_data", "unauthorized_brand", "other"]


@router.post("/episodes/{episode_id}/risk-flags", response_model=RiskFlagImportResponse)
def import_risk_flags(
    episode_id: uuid.UUID,
    body: RiskFlagImportRequest,
    ctx: RequestContext = Depends(get_context),
    session: Session = Depends(get_session),
) -> RiskFlagImportResponse:
    """批量导入标红。幂等键 = source + start_sec + risk_type（同一集内）。"""
    result = service.import_flags(
        session,
        org_id=ctx.org_id,
        episode_id=episode_id,
        flags=body.flags,
        actor_id=ctx.user_id,
    )
    return RiskFlagImportResponse(
        episode_id=episode_id,
        received=result.received,
        inserted=result.inserted,
        duplicates=result.duplicates,
        items=[RiskFlagOut.model_validate(item) for item in result.items],
    )


@router.get("/episodes/{episode_id}/risk-flags", response_model=RiskFlagPage)
def list_risk_flags(
    episode_id: uuid.UUID,
    status: RiskStatusFilter | None = Query(default=None),
    source: RiskSourceFilter | None = Query(default=None),
    risk_type: RiskTypeFilter | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: RequestContext = Depends(get_context),
    session: Session = Depends(get_session),
) -> RiskFlagPage:
    items, total = service.list_flags(
        session,
        org_id=ctx.org_id,
        episode_id=episode_id,
        status=status,
        source=source,
        risk_type=risk_type,
        limit=limit,
        offset=offset,
    )
    return RiskFlagPage(
        episode_id=episode_id,
        total=total,
        limit=limit,
        offset=offset,
        items=[RiskFlagOut.model_validate(item) for item in items],
    )


@router.patch("/risk-flags/{flag_id}", response_model=RiskFlagOut)
def patch_risk_flag(
    flag_id: uuid.UUID,
    body: RiskFlagPatch,
    ctx: RequestContext = Depends(get_context),
    session: Session = Depends(get_session),
) -> RiskFlagOut:
    """处理一条标红：authorized 必须挂授权书，false_positive 必须写说明。"""
    flag = service.resolve_flag(
        session,
        org_id=ctx.org_id,
        flag_id=flag_id,
        patch=body,
        actor_id=ctx.user_id,
    )
    return RiskFlagOut.model_validate(flag)


@router.get("/episodes/{episode_id}/authorization-gate", response_model=AuthorizationGateOut)
def authorization_gate(
    episode_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
    session: Session = Depends(get_session),
) -> AuthorizationGateOut:
    """授权闸门：只要还有 open 标红就不通过。响应结构就是别的模块直接读的契约。"""
    gate = service.evaluate_authorization_gate(session, org_id=ctx.org_id, episode_id=episode_id)
    return AuthorizationGateOut(
        episode_id=episode_id,
        open_count=gate.open_count,
        total_count=gate.total_count,
        passed=gate.passed,
        blocking_flag_ids=gate.blocking_flag_ids,
        checked_at=gate.checked_at,
    )
