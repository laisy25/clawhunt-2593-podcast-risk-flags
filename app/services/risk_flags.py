"""风险标红的核心业务：批量导入（幂等）、列表、逐条处理、授权闸门。"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import Conflict, NotFound, Unprocessable
from app.models import ContentRiskFlag, PodcastAuthorization, PodcastEpisode
from app.schemas import RiskFlagIn, RiskFlagPatch

UTC = dt.timezone.utc


def utcnow() -> dt.datetime:
    return dt.datetime.now(tz=UTC)


@dataclass(frozen=True)
class ImportResult:
    received: int
    inserted: int
    duplicates: int
    items: list[ContentRiskFlag]


@dataclass(frozen=True)
class AuthorizationGate:
    open_count: int
    total_count: int
    blocking_flag_ids: list[uuid.UUID]
    passed: bool
    checked_at: dt.datetime


def get_episode(session: Session, org_id: uuid.UUID, episode_id: uuid.UUID) -> PodcastEpisode:
    """节目不存在、已软删除、或属于别的组织，一律 404，不泄露其它组织是否存在该 id。"""
    episode = session.execute(
        select(PodcastEpisode).where(
            PodcastEpisode.id == episode_id,
            PodcastEpisode.org_id == org_id,
            PodcastEpisode.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if episode is None:
        raise NotFound("episode_not_found", "节目不存在或不属于当前组织", field="episode_id")
    return episode


def _dedupe_payload(flags: list[RiskFlagIn]) -> tuple[list[RiskFlagIn], int]:
    """同一请求里重复的幂等键只保留第一条，其余计入 duplicates。"""
    seen: set[tuple[str, int, str]] = set()
    kept: list[RiskFlagIn] = []
    for flag in flags:
        key = (flag.source, flag.start_sec, flag.risk_type)
        if key in seen:
            continue
        seen.add(key)
        kept.append(flag)
    return kept, len(flags) - len(kept)


def import_flags(
    session: Session,
    *,
    org_id: uuid.UUID,
    episode_id: uuid.UUID,
    flags: list[RiskFlagIn],
    actor_id: uuid.UUID | None,
    now: dt.datetime | None = None,
) -> ImportResult:
    """批量导入标红。幂等键 = 来源 + 起止点里的起点 + 风险类型（同一集内）。

    只做插入，冲突就跳过：已处理过的标红不会被重复导入改回 open，也不会覆盖员工结论。
    AI 草稿只进这张复核队列表，本函数不碰节目的发布状态。
    """
    settings = get_settings()
    if len(flags) > settings.max_batch_size:
        raise Unprocessable(
            "batch_too_large",
            f"单次最多导入 {settings.max_batch_size} 条，当前 {len(flags)} 条",
            field="flags",
        )

    episode = get_episode(session, org_id, episode_id)
    kept, inline_dupes = _dedupe_payload(flags)
    moment = now or utcnow()

    inserted_ids: set[uuid.UUID] = set()
    if kept:
        rows = [
            {
                "id": uuid.uuid4(),
                "org_id": episode.org_id,
                "site_id": episode.site_id,
                "episode_id": episode.id,
                "source": flag.source,
                "risk_type": flag.risk_type,
                "start_sec": flag.start_sec,
                "end_sec": flag.end_sec,
                "transcript_excerpt": flag.transcript_excerpt,
                "ai_confidence": Decimal(str(flag.ai_confidence)) if flag.ai_confidence is not None else None,
                "status": "open",
                "created_at": moment,
                "updated_at": moment,
                "created_by": actor_id,
            }
            for flag in kept
        ]
        # 并发下同一批被两个人同时导入，由部分唯一索引兜底，后到的插入被跳过
        inserted_ids = set(
            session.execute(
                pg_insert(ContentRiskFlag).values(rows).on_conflict_do_nothing().returning(ContentRiskFlag.id)
            ).scalars()
        )

    keys = [(episode.id, flag.source, flag.start_sec, flag.risk_type) for flag in kept]
    items: list[ContentRiskFlag] = []
    if keys:
        items = list(
            session.execute(
                select(ContentRiskFlag)
                .where(
                    tuple_(
                        ContentRiskFlag.episode_id,
                        ContentRiskFlag.source,
                        ContentRiskFlag.start_sec,
                        ContentRiskFlag.risk_type,
                    ).in_(keys),
                    ContentRiskFlag.org_id == episode.org_id,
                )
                .order_by(ContentRiskFlag.start_sec, ContentRiskFlag.risk_type, ContentRiskFlag.source)
            ).scalars()
        )
    session.commit()

    inserted = len(inserted_ids)
    duplicates = len(flags) - inserted
    return ImportResult(received=len(flags), inserted=inserted, duplicates=duplicates, items=items)


def list_flags(
    session: Session,
    *,
    org_id: uuid.UUID,
    episode_id: uuid.UUID,
    status: str | None = None,
    source: str | None = None,
    risk_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[ContentRiskFlag], int]:
    get_episode(session, org_id, episode_id)
    conditions = [
        ContentRiskFlag.episode_id == episode_id,
        ContentRiskFlag.org_id == org_id,
        ContentRiskFlag.deleted_at.is_(None),
    ]
    if status:
        conditions.append(ContentRiskFlag.status == status)
    if source:
        conditions.append(ContentRiskFlag.source == source)
    if risk_type:
        conditions.append(ContentRiskFlag.risk_type == risk_type)

    total = session.execute(select(func.count()).select_from(ContentRiskFlag).where(*conditions)).scalar_one()
    items = list(
        session.execute(
            select(ContentRiskFlag)
            .where(*conditions)
            .order_by(ContentRiskFlag.start_sec, ContentRiskFlag.risk_type, ContentRiskFlag.source)
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return items, int(total)


def _validate_authorization(
    session: Session,
    *,
    org_id: uuid.UUID,
    episode_id: uuid.UUID,
    authorization_id: uuid.UUID,
    moment: dt.datetime,
) -> PodcastAuthorization:
    authorization = session.execute(
        select(PodcastAuthorization).where(
            PodcastAuthorization.id == authorization_id,
            PodcastAuthorization.org_id == org_id,
            PodcastAuthorization.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if authorization is None:
        raise Unprocessable("authorization_not_found", "授权书不存在或不属于当前组织", field="authorization_id")
    if authorization.episode_id != episode_id:
        raise Unprocessable("authorization_episode_mismatch", "授权书不属于该节目", field="authorization_id")
    if authorization.status != "active":
        raise Unprocessable(
            "authorization_not_active", f"授权书状态为 {authorization.status}，不能用于处理标红", field="authorization_id"
        )
    if authorization.valid_until is not None and authorization.valid_until <= moment:
        raise Unprocessable("authorization_expired", "授权书已过有效期", field="authorization_id")
    return authorization


def resolve_flag(
    session: Session,
    *,
    org_id: uuid.UUID,
    flag_id: uuid.UUID,
    patch: RiskFlagPatch,
    actor_id: uuid.UUID | None,
    now: dt.datetime | None = None,
) -> ContentRiskFlag:
    """逐条处理：open → removed / authorized / false_positive，也允许改判（回到 open 再处理）。

    - authorized 必须挂一份有效授权书，否则 422（数据库 CHECK 是第二道兜底）
    - false_positive 必须写说明，否则 422
    - 同一状态重复提交是幂等的，不会刷新 resolved_at
    """
    moment = now or utcnow()
    flag = session.execute(
        select(ContentRiskFlag)
        .where(
            ContentRiskFlag.id == flag_id,
            ContentRiskFlag.org_id == org_id,
            ContentRiskFlag.deleted_at.is_(None),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if flag is None:
        raise NotFound("risk_flag_not_found", "标红不存在或不属于当前组织", field="flag_id")

    target = patch.status
    note = patch.resolution_note.strip() if patch.resolution_note else None

    if target == flag.status and (patch.authorization_id in (None, flag.authorization_id)) and (
        note in (None, flag.resolution_note)
    ):
        return flag  # 幂等：重复点同一个按钮不改时间、不改结论

    if target != "open" and actor_id is None:
        raise Unprocessable("actor_required", "处理标红必须带上操作人（请求头 X-User-Id）", field="X-User-Id")

    if target == "authorized":
        if patch.authorization_id is None:
            raise Unprocessable(
                "authorization_required", "标记为 authorized 必须关联授权书 authorization_id", field="authorization_id"
            )
        _validate_authorization(
            session, org_id=org_id, episode_id=flag.episode_id, authorization_id=patch.authorization_id, moment=moment
        )
    elif patch.authorization_id is not None:
        raise Unprocessable(
            "authorization_not_applicable", "只有 authorized 状态可以关联授权书", field="authorization_id"
        )

    if target == "false_positive" and not note:
        raise Unprocessable("note_required", "标记为误报必须填写 resolution_note", field="resolution_note")

    flag.status = target
    flag.updated_at = moment
    if target == "open":
        flag.authorization_id = None
        flag.resolved_by = None
        flag.resolved_at = None
        flag.resolution_note = note
    else:
        flag.resolution_note = note
        flag.authorization_id = patch.authorization_id if target == "authorized" else None
        flag.resolved_by = actor_id
        flag.resolved_at = moment

    try:
        session.commit()
    except IntegrityError as exc:  # 数据库兜底被触发时不要让 500 冒出去
        session.rollback()
        raise Conflict("constraint_violation", f"标红处理被数据库约束拒绝：{exc.orig}") from exc
    session.refresh(flag)
    return flag


def open_flag_count(session: Session, *, org_id: uuid.UUID, episode_id: uuid.UUID) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(ContentRiskFlag)
            .where(
                ContentRiskFlag.episode_id == episode_id,
                ContentRiskFlag.org_id == org_id,
                ContentRiskFlag.status == "open",
                ContentRiskFlag.deleted_at.is_(None),
            )
        ).scalar_one()
    )


def evaluate_authorization_gate(
    session: Session, *, org_id: uuid.UUID, episode_id: uuid.UUID, now: dt.datetime | None = None
) -> AuthorizationGate:
    """授权闸门：只要还有 open 标红就不通过。该函数同时被 HTTP 接口和别的模块直接调用。"""
    get_episode(session, org_id, episode_id)
    blocking = [
        row
        for row in session.execute(
            select(ContentRiskFlag.id)
            .where(
                ContentRiskFlag.episode_id == episode_id,
                ContentRiskFlag.org_id == org_id,
                ContentRiskFlag.status == "open",
                ContentRiskFlag.deleted_at.is_(None),
            )
            .order_by(ContentRiskFlag.start_sec, ContentRiskFlag.risk_type)
        ).scalars()
    ]
    total = int(
        session.execute(
            select(func.count())
            .select_from(ContentRiskFlag)
            .where(
                ContentRiskFlag.episode_id == episode_id,
                ContentRiskFlag.org_id == org_id,
                ContentRiskFlag.deleted_at.is_(None),
            )
        ).scalar_one()
    )
    return AuthorizationGate(
        open_count=len(blocking),
        total_count=total,
        blocking_flag_ids=list(blocking),
        passed=len(blocking) == 0,
        checked_at=now or utcnow(),
    )
