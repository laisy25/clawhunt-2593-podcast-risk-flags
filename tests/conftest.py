"""测试夹具：真连 PostgreSQL 16，用 Alembic 迁移建表，每个用例前清空数据。

DATABASE_URL 必须在导入 app 之前指向测试库（app.config 是 lru_cache）。
默认值对应本机验证实例；CI 上换成环境变量即可。
"""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://pguser@127.0.0.1:5593/clawhunt2593_test",
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import get_engine, get_session_factory  # noqa: E402
from app.models import PodcastAuthorization, PodcastEpisode  # noqa: E402

ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
OTHER_ORG_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SITE_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
USER_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")
OTHER_USER_ID = uuid.UUID("55555555-5555-5555-5555-555555555555")

NOW = dt.datetime.now(tz=dt.timezone.utc)
DAY = dt.timedelta(days=1)


@pytest.fixture(scope="session", autouse=True)
def _migrated_schema():
    """整个会话只迁移一次：先清空 schema，再跑真实的 alembic upgrade head。"""
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean_tables(_migrated_schema):
    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE content_risk_flags, podcast_authorizations, podcast_episodes RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture
def db() -> Session:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@pytest.fixture
def episode(db: Session) -> PodcastEpisode:
    row = PodcastEpisode(
        org_id=ORG_ID,
        site_id=SITE_ID,
        episode_no=101,
        title="虚构示例 · 第 101 期 · 产业园里的咖啡生意",
        publish_state="draft",
        transcript_uri="samples/episode_transcript_fictional.md",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def published_episode(db: Session) -> PodcastEpisode:
    row = PodcastEpisode(
        org_id=ORG_ID,
        site_id=SITE_ID,
        episode_no=102,
        title="虚构示例 · 第 102 期 · 已发布但被标红的节目",
        publish_state="published",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def foreign_episode(db: Session) -> PodcastEpisode:
    row = PodcastEpisode(
        org_id=OTHER_ORG_ID,
        site_id=None,
        episode_no=201,
        title="虚构示例 · 另一家会员企业的节目",
        publish_state="draft",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _authorization(db: Session, episode: PodcastEpisode, **overrides) -> PodcastAuthorization:
    values = dict(
        org_id=episode.org_id,
        episode_id=episode.id,
        doc_no="AUTH-FICT-0001",
        status="active",
        signed_at=NOW - 30 * DAY,
        valid_until=NOW + 90 * DAY,
        scope="虚构授权：允许在节目中引用虚构来宾的公开信息",
        file_ref="samples/authorizations/AUTH-FICT-0001.pdf",
    )
    values.update(overrides)
    row = PodcastAuthorization(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def authorization(db: Session, episode: PodcastEpisode) -> PodcastAuthorization:
    return _authorization(db, episode)


@pytest.fixture
def expired_authorization(db: Session, episode: PodcastEpisode) -> PodcastAuthorization:
    return _authorization(db, episode, doc_no="AUTH-FICT-EXPIRED", valid_until=NOW - 1 * DAY)


@pytest.fixture
def revoked_authorization(db: Session, episode: PodcastEpisode) -> PodcastAuthorization:
    return _authorization(db, episode, doc_no="AUTH-FICT-REVOKED", status="revoked")


@pytest.fixture
def other_episode_authorization(db: Session, published_episode: PodcastEpisode) -> PodcastAuthorization:
    return _authorization(db, published_episode, doc_no="AUTH-FICT-OTHER-EPISODE")


@pytest.fixture
def foreign_authorization(db: Session, foreign_episode: PodcastEpisode) -> PodcastAuthorization:
    return _authorization(db, foreign_episode, doc_no="AUTH-FICT-FOREIGN")


def headers(org_id: uuid.UUID = ORG_ID, user_id: uuid.UUID | None = USER_ID) -> dict[str, str]:
    result = {"X-Org-Id": str(org_id)}
    if user_id is not None:
        result["X-User-Id"] = str(user_id)
    return result


def flag_body(**overrides) -> dict:
    """一条虚构的 AI 标红，字段可直接覆写；改 start_sec 时 end_sec 自动跟着走。"""
    start = int(overrides.get("start_sec", 120))
    body = {
        "source": "ai",
        "risk_type": "third_party_info",
        "start_sec": start,
        "end_sec": overrides.get("end_sec", start + 18),
        "transcript_excerpt": "虚构转写：来宾提到他之前在一家虚构的供应链公司负责仓储。",
        "ai_confidence": 0.82,
    }
    body.update(overrides)
    return body


def import_batch(client: TestClient, episode_id, flags: list[dict], org_id: uuid.UUID = ORG_ID):
    return client.post(
        f"/api/admin/podcast/episodes/{episode_id}/risk-flags",
        json={"flags": flags},
        headers=headers(org_id=org_id),
    )


def list_flags(client: TestClient, episode_id, org_id: uuid.UUID = ORG_ID, **params):
    return client.get(
        f"/api/admin/podcast/episodes/{episode_id}/risk-flags",
        params=params,
        headers=headers(org_id=org_id),
    )


def patch_flag(client: TestClient, flag_id, body: dict, org_id: uuid.UUID = ORG_ID, user_id=USER_ID):
    return client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json=body,
        headers=headers(org_id=org_id, user_id=user_id),
    )


def gate(client: TestClient, episode_id, org_id: uuid.UUID = ORG_ID):
    return client.get(
        f"/api/admin/podcast/episodes/{episode_id}/authorization-gate",
        headers=headers(org_id=org_id),
    )


def count_rows(db: Session, where: str = "TRUE", params: dict | None = None) -> int:
    return int(
        db.execute(text(f"SELECT count(*) FROM content_risk_flags WHERE {where}"), params or {}).scalar_one()
    )
