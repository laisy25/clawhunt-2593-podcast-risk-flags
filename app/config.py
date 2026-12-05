"""运行时配置。所有可变项只从环境变量读取，不在代码里写死连接串或密钥。"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from functools import lru_cache

FALLBACK_ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # 配置错误要早失败，不静默降级
        raise RuntimeError(f"环境变量 {name} 必须是整数，当前值 {raw!r}") from exc
    if value < minimum:
        raise RuntimeError(f"环境变量 {name} 不能小于 {minimum}，当前值 {value}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    default_org_id: uuid.UUID
    max_batch_size: int
    excerpt_max_len: int
    note_max_len: int
    statement_timeout_ms: int


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        # 显式失败，避免连到错误的库还以为在跑测试
        raise RuntimeError("缺少环境变量 DATABASE_URL（形如 postgresql+psycopg://user@127.0.0.1:5432/db）")
    org_raw = os.environ.get("PODCAST_DEFAULT_ORG_ID", "").strip()
    return Settings(
        database_url=database_url,
        default_org_id=uuid.UUID(org_raw) if org_raw else FALLBACK_ORG_ID,
        max_batch_size=_int_env("PODCAST_RISK_MAX_BATCH", 200),
        excerpt_max_len=_int_env("PODCAST_RISK_EXCERPT_MAX_LEN", 2000),
        note_max_len=_int_env("PODCAST_RISK_NOTE_MAX_LEN", 2000),
        statement_timeout_ms=_int_env("PODCAST_DB_STATEMENT_TIMEOUT_MS", 15000),
    )
