"""数据模型。

本单只负责「标红复核队列」。节目（episodes）与授权书（authorizations）属于别的工单，
这里建了两张最小桩表，字段与对方承诺的接口一致，README 写明对接点。
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

RISK_SOURCES = ("ai", "staff")
RISK_TYPES = ("third_party_info", "undisclosed_business_data", "unauthorized_brand", "other")
RISK_STATUSES = ("open", "removed", "authorized", "false_positive")
TERMINAL_STATUSES = ("removed", "authorized", "false_positive")
AUTHORIZATION_STATUSES = ("active", "revoked", "expired")
PUBLISH_STATES = ("draft", "scheduled", "published")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PodcastEpisode(Base, TimestampMixin):
    """节目桩表：真实实现由「创始人播客栏目」主表工单提供。"""

    __tablename__ = "podcast_episodes"
    __table_args__ = (
        CheckConstraint(f"publish_state IN {PUBLISH_STATES}", name="publish_state_valid"),
        UniqueConstraint("org_id", "episode_no", name="uq_podcast_episodes_org_episode_no"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    episode_no: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    publish_state: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'draft'"))
    transcript_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)


class PodcastAuthorization(Base, TimestampMixin):
    """授权书桩表：真实实现由「授权与合规」工单提供。"""

    __tablename__ = "podcast_authorizations"
    __table_args__ = (
        CheckConstraint(f"status IN {AUTHORIZATION_STATUSES}", name="status_valid"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    episode_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_episodes.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    doc_no: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'active'"))
    signed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scope: Mapped[str | None] = mapped_column(String(500), nullable=True)
    file_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ContentRiskFlag(Base, TimestampMixin):
    """转写稿上的风险标红。AI 与员工共用一张表，靠 source 区分来源。"""

    __tablename__ = "content_risk_flags"
    __table_args__ = (
        # 幂等键：同一集 + 同一来源 + 同一起点 + 同一风险类型 只能有一条有效记录。
        # 软删除后允许重新导入，所以用部分唯一索引而非普通唯一约束。
        Index(
            "uq_content_risk_flags_idempotency",
            "episode_id",
            "source",
            "start_sec",
            "risk_type",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_content_risk_flags_episode_status", "episode_id", "status"),
        CheckConstraint(f"source IN {RISK_SOURCES}", name="source_valid"),
        CheckConstraint(f"risk_type IN {RISK_TYPES}", name="risk_type_valid"),
        CheckConstraint(f"status IN {RISK_STATUSES}", name="status_valid"),
        CheckConstraint("start_sec >= 0", name="start_sec_non_negative"),
        CheckConstraint("end_sec > start_sec", name="end_after_start"),
        # AI 不给员工端算钱，这张表里也没有任何金额列；置信度只能是 0..1 的纯比例
        CheckConstraint("ai_confidence IS NULL OR (ai_confidence >= 0 AND ai_confidence <= 1)", name="confidence_range"),
        CheckConstraint("source = 'ai' OR ai_confidence IS NULL", name="confidence_only_for_ai"),
        # 验收 2 的数据库兜底：authorized 必须挂授权书；false_positive 必须写说明
        CheckConstraint("status <> 'authorized' OR authorization_id IS NOT NULL", name="authorized_needs_authorization"),
        CheckConstraint(
            "status <> 'false_positive' OR (resolution_note IS NOT NULL AND btrim(resolution_note) <> '')",
            name="false_positive_needs_note",
        ),
        CheckConstraint("(status = 'open') = (resolved_at IS NULL)", name="resolved_at_when_closed"),
        CheckConstraint("char_length(transcript_excerpt) BETWEEN 1 AND 2000", name="excerpt_len"),
        CheckConstraint("resolution_note IS NULL OR char_length(resolution_note) <= 2000", name="note_len"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    episode_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_episodes.id", ondelete="RESTRICT"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    risk_type: Mapped[str] = mapped_column(String(32), nullable=False)
    start_sec: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sec: Mapped[int] = mapped_column(Integer, nullable=False)
    transcript_excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    ai_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'open'"))
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("podcast_authorizations.id", ondelete="RESTRICT"), nullable=True
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
