"""处理接口：状态机、authorized 必须挂授权书（验收 2）、false_positive 必须写说明。"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import text

from conftest import (
    OTHER_ORG_ID,
    count_rows,
    flag_body,
    gate,
    headers,
    import_batch,
    list_flags,
    patch_flag,
)


def _first_flag(client, episode):
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    return list_flags(client, episode.id).json()["items"][0]


def test_authorized_without_authorization_returns_422(client, episode):
    """验收 2 的主用例。"""
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "authorized"})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "authorization_required"
    assert detail["field"] == "authorization_id"


def test_authorized_without_authorization_leaves_row_open(client, episode, db):
    flag = _first_flag(client, episode)
    patch_flag(client, flag["id"], {"status": "authorized"})
    row = db.execute(
        text("SELECT status, authorization_id, resolved_at FROM content_risk_flags WHERE id = :id"),
        {"id": flag["id"]},
    ).one()
    assert row.status == "open"
    assert row.authorization_id is None
    assert row.resolved_at is None


def test_authorized_with_valid_authorization_succeeds(client, episode, authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(
        client,
        flag["id"],
        {
            "status": "authorized",
            "authorization_id": str(authorization.id),
            "resolution_note": "已补签来宾授权书 AUTH-FICT-0001",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "authorized"
    assert body["authorization_id"] == str(authorization.id)
    assert body["resolved_by"] is not None
    assert body["resolved_at"] is not None


def test_authorized_with_expired_authorization_returns_422(client, episode, expired_authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(expired_authorization.id)})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_expired"


def test_authorized_with_revoked_authorization_returns_422(client, episode, revoked_authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(revoked_authorization.id)})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_not_active"


def test_authorized_with_authorization_of_other_episode_returns_422(client, episode, other_episode_authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(
        client, flag["id"], {"status": "authorized", "authorization_id": str(other_episode_authorization.id)}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_episode_mismatch"


def test_authorized_with_authorization_of_other_org_returns_422(client, episode, foreign_authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(foreign_authorization.id)})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_not_found"


def test_authorized_with_unknown_authorization_returns_422(client, episode):
    import uuid

    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(uuid.uuid4())})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_not_found"


def test_false_positive_without_note_returns_422(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "false_positive"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "note_required"
    assert response.json()["detail"]["field"] == "resolution_note"


def test_false_positive_rejects_whitespace_note(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "false_positive", "resolution_note": "   "})
    assert response.status_code == 422


def test_false_positive_with_note_succeeds(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(
        client, flag["id"], {"status": "false_positive", "resolution_note": "这里说的是公开的行业平均工资，不是个人薪资"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "false_positive"
    assert body["resolution_note"]
    assert body["resolved_at"] is not None


def test_removed_allowed_without_note(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "removed"})
    assert response.status_code == 200
    assert response.json()["status"] == "removed"


def test_patch_requires_actor_header(client, episode):
    flag = _first_flag(client, episode)
    response = client.patch(
        f"/api/admin/podcast/risk-flags/{flag['id']}",
        json={"status": "removed"},
        headers={"X-Org-Id": str(episode.org_id)},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "actor_required"


def test_patch_unknown_flag_returns_404(client, episode):
    import uuid

    response = patch_flag(client, uuid.uuid4(), {"status": "removed"})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "risk_flag_not_found"


def test_patch_other_org_flag_returns_404(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "removed"}, org_id=OTHER_ORG_ID)
    assert response.status_code == 404


def test_patch_is_idempotent(client, episode, db):
    flag = _first_flag(client, episode)
    first = patch_flag(client, flag["id"], {"status": "removed", "resolution_note": "剪辑已删"})
    assert first.status_code == 200
    resolved_at = first.json()["resolved_at"]

    second = patch_flag(client, flag["id"], {"status": "removed", "resolution_note": "剪辑已删"})
    assert second.status_code == 200
    assert second.json()["resolved_at"] == resolved_at
    assert count_rows(db, "id = :id AND status = 'removed'", {"id": flag["id"]}) == 1


def test_reopen_to_open_clears_resolution(client, episode, authorization):
    flag = _first_flag(client, episode)
    patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(authorization.id)})
    reopened = patch_flag(client, flag["id"], {"status": "open", "resolution_note": "授权书范围不对，重新判断"})
    assert reopened.status_code == 200
    body = reopened.json()
    assert body["status"] == "open"
    assert body["authorization_id"] is None
    assert body["resolved_by"] is None
    assert body["resolved_at"] is None


def test_reopen_then_authorize_again(client, episode, authorization):
    flag = _first_flag(client, episode)
    patch_flag(client, flag["id"], {"status": "removed"})
    patch_flag(client, flag["id"], {"status": "open"})
    again = patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(authorization.id)})
    assert again.status_code == 200
    assert again.json()["status"] == "authorized"
    assert again.json()["resolved_at"] is not None


def test_removed_cannot_carry_authorization(client, episode, authorization):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "removed", "authorization_id": str(authorization.id)})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "authorization_not_applicable"


def test_patch_rejects_invalid_status(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "ignored"})
    assert response.status_code == 422


def test_patch_rejects_unknown_field(client, episode):
    flag = _first_flag(client, episode)
    response = patch_flag(client, flag["id"], {"status": "removed", "auto_publish": True})
    assert response.status_code == 422


def test_patch_soft_deleted_flag_returns_404(client, episode, db):
    flag = _first_flag(client, episode)
    db.execute(text("UPDATE content_risk_flags SET deleted_at = now() WHERE id = :id"), {"id": flag["id"]})
    db.commit()
    response = patch_flag(client, flag["id"], {"status": "removed"})
    assert response.status_code == 404


def test_resolved_flag_shows_up_in_list_filter(client, episode, authorization):
    flag = _first_flag(client, episode)
    patch_flag(client, flag["id"], {"status": "authorized", "authorization_id": str(authorization.id)})
    authorized = list_flags(client, episode.id, status="authorized")
    assert authorized.json()["total"] == 1
    assert list_flags(client, episode.id, status="open").json()["total"] == 0


def test_resolution_timestamp_is_timezone_aware(client, episode):
    flag = _first_flag(client, episode)
    body = patch_flag(client, flag["id"], {"status": "removed"}).json()
    resolved_at = dt.datetime.fromisoformat(body["resolved_at"].replace("Z", "+00:00"))
    assert resolved_at.tzinfo is not None
    assert abs((dt.datetime.now(tz=dt.timezone.utc) - resolved_at).total_seconds()) < 120


def test_state_machine_full_matrix(client, episode, authorization):
    """open → removed / authorized / false_positive → 回 open 清场：三条路径逐条断言。"""
    import_batch(client, episode.id, [flag_body(start_sec=i) for i in (100, 200, 300)])
    by_start = {item["start_sec"]: item["id"] for item in list_flags(client, episode.id).json()["items"]}

    removed = patch_flag(client, by_start[100], {"status": "removed"}).json()
    authorized = patch_flag(
        client, by_start[200], {"status": "authorized", "authorization_id": str(authorization.id)}
    ).json()
    false_positive = patch_flag(
        client, by_start[300], {"status": "false_positive", "resolution_note": "公开数据，误报"}
    ).json()

    assert removed["status"] == "removed"
    assert authorized["status"] == "authorized"
    assert false_positive["status"] == "false_positive"
    for body in (removed, authorized, false_positive):
        assert body["resolved_by"] is not None
        assert body["resolved_at"] is not None

    for flag_id in by_start.values():
        reopened = patch_flag(client, flag_id, {"status": "open"}).json()
        assert reopened["status"] == "open"
        assert reopened["resolved_by"] is None
        assert reopened["resolved_at"] is None
        assert reopened["authorization_id"] is None

    assert gate(client, episode.id).json()["open_count"] == 3


def test_gate_after_processing_single_flag(client, episode):
    """处理完唯一一条 open 标红后，闸门从未通过变成通过（与验收 3 互补）。"""
    flag = _first_flag(client, episode)
    assert gate(client, episode.id).json()["passed"] is False
    patch_flag(client, flag["id"], {"status": "removed"})
    body = gate(client, episode.id).json()
    assert body["passed"] is True
    assert body["open_count"] == 0
