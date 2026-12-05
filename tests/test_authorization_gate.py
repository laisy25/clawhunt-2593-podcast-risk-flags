"""验收 3：节目有 open 标红时授权闸门返回不通过（含跨模型集成测试）。"""

from __future__ import annotations

from sqlalchemy import text

from conftest import (
    ORG_ID,
    OTHER_ORG_ID,
    flag_body,
    gate,
    headers,
    import_batch,
    list_flags,
    patch_flag,
)
from app.services.risk_flags import evaluate_authorization_gate, open_flag_count


def test_gate_blocks_when_open_flags_exist(client, episode):
    import_batch(client, episode.id, [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")])
    body = gate(client, episode.id).json()
    assert body["passed"] is False
    assert body["open_count"] == 2
    assert body["total_count"] == 2
    assert len(body["blocking_flag_ids"]) == 2


def test_gate_blocking_ids_are_the_open_ones(client, episode):
    import_batch(
        client,
        episode.id,
        [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")],
    )
    items = list_flags(client, episode.id).json()["items"]
    first, second = items[0]["id"], items[1]["id"]
    patch_flag(client, first, {"status": "removed"})

    body = gate(client, episode.id).json()
    assert body["open_count"] == 1
    assert body["blocking_flag_ids"] == [second]


def test_gate_passes_only_when_no_open_flags_left(client, episode, authorization):
    import_batch(
        client,
        episode.id,
        [
            flag_body(start_sec=120),
            flag_body(start_sec=305, risk_type="undisclosed_business_data"),
            flag_body(start_sec=451, risk_type="unauthorized_brand"),
        ],
    )
    items = list_flags(client, episode.id).json()["items"]
    assert gate(client, episode.id).json()["passed"] is False

    patch_flag(client, items[0]["id"], {"status": "removed"})
    assert gate(client, episode.id).json()["passed"] is False

    patch_flag(client, items[1]["id"], {"status": "authorized", "authorization_id": str(authorization.id)})
    assert gate(client, episode.id).json()["passed"] is False

    patch_flag(client, items[2]["id"], {"status": "false_positive", "resolution_note": "品牌是客户自己的注册商标"})
    body = gate(client, episode.id).json()
    assert body["passed"] is True
    assert body["open_count"] == 0
    assert body["total_count"] == 3


def test_gate_ignores_non_open_statuses(client, episode):
    import_batch(
        client,
        episode.id,
        [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")],
    )
    items = list_flags(client, episode.id).json()["items"]
    patch_flag(client, items[0]["id"], {"status": "removed"})
    patch_flag(client, items[1]["id"], {"status": "removed"})
    body = gate(client, episode.id).json()
    assert body["open_count"] == 0
    assert body["total_count"] == 2
    assert body["passed"] is True


def test_gate_passes_for_episode_without_flags(client, episode):
    body = gate(client, episode.id).json()
    assert body["passed"] is True
    assert body["open_count"] == 0
    assert body["total_count"] == 0
    assert body["blocking_flag_ids"] == []


def test_gate_rejects_unknown_episode(client, episode):
    import uuid

    response = gate(client, uuid.uuid4())
    assert response.status_code == 404


def test_gate_rejects_other_org_episode(client, foreign_episode):
    response = gate(client, foreign_episode.id, org_id=ORG_ID)
    assert response.status_code == 404


def test_gate_other_org_sees_its_own_flags_only(client, episode, foreign_episode):
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    import_batch(client, foreign_episode.id, [flag_body(start_sec=120)], org_id=OTHER_ORG_ID)
    assert gate(client, episode.id).json()["open_count"] == 1
    assert gate(client, foreign_episode.id, org_id=OTHER_ORG_ID).json()["open_count"] == 1
    assert gate(client, episode.id, org_id=OTHER_ORG_ID).status_code == 404


def test_gate_does_not_count_soft_deleted_flags(client, episode, db):
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    db.execute(text("UPDATE content_risk_flags SET deleted_at = now() WHERE episode_id = :eid"), {"eid": episode.id})
    db.commit()
    body = gate(client, episode.id).json()
    assert body["open_count"] == 0
    assert body["passed"] is True


def test_gate_is_consumable_by_other_modules_directly(client, episode, db):
    """集成测试：授权模块不经 HTTP，直接调 service 函数也能拿到同样结论。"""
    import_batch(client, episode.id, [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")])
    result = evaluate_authorization_gate(db, org_id=ORG_ID, episode_id=episode.id)
    assert result.passed is False
    assert result.open_count == 2
    assert open_flag_count(db, org_id=ORG_ID, episode_id=episode.id) == 2

    items = list_flags(client, episode.id).json()["items"]
    patch_flag(client, items[0]["id"], {"status": "removed"})
    patch_flag(client, items[1]["id"], {"status": "removed"})
    db.expire_all()
    assert evaluate_authorization_gate(db, org_id=ORG_ID, episode_id=episode.id).passed is True


def test_gate_http_and_service_agree(client, episode, authorization, db):
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    http_body = gate(client, episode.id).json()
    service_gate = evaluate_authorization_gate(db, org_id=ORG_ID, episode_id=episode.id)
    assert http_body["passed"] == service_gate.passed
    assert http_body["open_count"] == service_gate.open_count
    assert http_body["checked_at"]


def test_gate_checks_timestamp_is_recent(client, episode):
    import datetime as dt

    body = gate(client, episode.id).json()
    checked = dt.datetime.fromisoformat(body["checked_at"].replace("Z", "+00:00"))
    assert abs((dt.datetime.now(tz=dt.timezone.utc) - checked).total_seconds()) < 120


def test_gate_after_new_import_flips_to_blocked(client, episode):
    """先处理后新来一批 AI 标红：闸门必须重新不通过，不能缓存旧结论。"""
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    items = list_flags(client, episode.id).json()["items"]
    patch_flag(client, items[0]["id"], {"status": "removed"})
    assert gate(client, episode.id).json()["passed"] is True

    import_batch(client, episode.id, [flag_body(start_sec=620, risk_type="undisclosed_business_data")])
    body = gate(client, episode.id).json()
    assert body["passed"] is False
    assert body["open_count"] == 1


def test_gate_counts_staff_and_ai_flags_alike(client, episode):
    import_batch(
        client,
        episode.id,
        [flag_body(source="ai", start_sec=120), flag_body(source="staff", start_sec=305, ai_confidence=None)],
    )
    body = gate(client, episode.id).json()
    assert body["open_count"] == 2
    assert body["passed"] is False
