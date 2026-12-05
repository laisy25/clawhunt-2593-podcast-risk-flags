"""数据库层兜底：约束真的在库里生效，而不只是 Python 里判断。"""

from __future__ import annotations

import datetime as dt
import pathlib
import uuid

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from conftest import ORG_ID

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = dt.datetime.now(tz=dt.timezone.utc)

COLUMNS = {
    "id",
    "org_id",
    "site_id",
    "episode_id",
    "source",
    "risk_type",
    "start_sec",
    "end_sec",
    "transcript_excerpt",
    "ai_confidence",
    "status",
    "resolution_note",
    "authorization_id",
    "resolved_by",
    "resolved_at",
    "created_at",
    "created_by",
    "updated_at",
    "deleted_at",
}

INSERT_SQL = text(
    """
    INSERT INTO content_risk_flags
        (id, org_id, episode_id, source, risk_type, start_sec, end_sec,
         transcript_excerpt, status, ai_confidence, resolution_note, authorization_id, resolved_at)
    VALUES
        (gen_random_uuid(), :org_id, :episode_id, :source, :risk_type, :start_sec, :end_sec,
         :excerpt, :status, :ai_confidence, :note, :authorization_id, :resolved_at)
    """
)


def _insert(db, episode, **overrides):
    start = int(overrides.get("start_sec", 120))
    values = dict(
        org_id=ORG_ID,
        episode_id=episode.id,
        source="ai",
        risk_type="third_party_info",
        start_sec=start,
        end_sec=overrides.get("end_sec", start + 18),
        excerpt="虚构片段",
        status="open",
        ai_confidence=None,
        note=None,
        authorization_id=None,
        resolved_at=None,
    )
    values.update(overrides)
    db.execute(INSERT_SQL, values)
    db.flush()


def test_table_has_all_specified_columns(db):
    assert COLUMNS <= {column["name"] for column in inspect(db.bind).get_columns("content_risk_flags")}


def test_no_monetary_columns_in_risk_flags(db):
    """AI 不计算任何金额，这张表里不该出现钱相关字段。"""
    names = [column["name"] for column in inspect(db.bind).get_columns("content_risk_flags")]
    forbidden = ("amount", "price", "money", "fee", "cents", "budget", "payment", "cost")
    assert [name for name in names if any(word in name for word in forbidden)] == []


def test_idempotency_index_is_partial_unique(db):
    indexdef = db.execute(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_content_risk_flags_idempotency'")
    ).scalar_one()
    assert "UNIQUE" in indexdef.upper()
    assert "episode_id, source, start_sec, risk_type" in indexdef
    assert "deleted_at IS NULL" in indexdef


def test_check_constraints_are_created(db):
    names = set(
        db.execute(
            text("SELECT conname FROM pg_constraint WHERE conrelid = 'content_risk_flags'::regclass AND contype = 'c'")
        ).scalars()
    )
    expected = {
        "ck_content_risk_flags_source_valid",
        "ck_content_risk_flags_risk_type_valid",
        "ck_content_risk_flags_status_valid",
        "ck_content_risk_flags_confidence_range",
        "ck_content_risk_flags_confidence_only_for_ai",
        "ck_content_risk_flags_authorized_needs_authorization",
        "ck_content_risk_flags_false_positive_needs_note",
        "ck_content_risk_flags_resolved_at_when_closed",
        "ck_content_risk_flags_end_after_start",
    }
    assert expected <= names


def test_db_rejects_authorized_without_authorization(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, status="authorized", resolved_at=NOW)
    db.rollback()


def test_db_rejects_false_positive_without_note(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, status="false_positive", resolved_at=NOW, note=None)
    db.rollback()


def test_db_rejects_blank_false_positive_note(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, status="false_positive", resolved_at=NOW, note="   ")
    db.rollback()


def test_db_rejects_confidence_above_one(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, ai_confidence=1.5)
    db.rollback()


def test_db_rejects_confidence_on_staff_flag(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, source="staff", ai_confidence=0.5)
    db.rollback()


def test_db_rejects_end_equal_start(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, start_sec=120, end_sec=120)
    db.rollback()


def test_db_rejects_open_flag_with_resolved_at(db, episode):
    with pytest.raises(IntegrityError):
        _insert(db, episode, status="open", resolved_at=NOW)
    db.rollback()


def test_db_enforces_idempotency_key(db, episode):
    _insert(db, episode, start_sec=300)
    db.commit()
    with pytest.raises(IntegrityError):
        _insert(db, episode, start_sec=300, excerpt="换个文案但键相同")
    db.rollback()


def test_db_allows_same_key_after_soft_delete(db, episode):
    _insert(db, episode, start_sec=310)
    db.commit()
    db.execute(text("UPDATE content_risk_flags SET deleted_at = now() WHERE start_sec = 310"))
    db.commit()
    _insert(db, episode, start_sec=310)
    db.commit()
    assert db.execute(text("SELECT count(*) FROM content_risk_flags WHERE start_sec = 310")).scalar_one() == 2


def test_alembic_has_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1


def test_migration_is_applied(db):
    version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "0001_content_risk_flags"


def test_health_endpoint_reports_database_up(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["app_version"] == "1.0.0"


def test_foreign_keys_point_to_stub_tables(db):
    names = set(
        db.execute(
            text("SELECT conname FROM pg_constraint WHERE conrelid = 'content_risk_flags'::regclass AND contype = 'f'")
        ).scalars()
    )
    assert "fk_content_risk_flags_episode_id_podcast_episodes" in names
    assert "fk_content_risk_flags_authorization_id_podcast_authorizations" in names


def test_uuid_primary_key_is_application_side_uuid4(client, episode):
    """id 由应用生成 UUID4，不依赖数据库扩展，便于分库与回放。"""
    from conftest import flag_body, import_batch, list_flags

    import_batch(client, episode.id, [flag_body(start_sec=777)])
    item = list_flags(client, episode.id).json()["items"][0]
    assert uuid.UUID(item["id"]).version == 4
