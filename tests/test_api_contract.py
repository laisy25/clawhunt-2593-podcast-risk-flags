"""接口契约：路径、响应字段、过滤、分页、错误形状。"""

from __future__ import annotations

import uuid

from conftest import (
    ORG_ID,
    USER_ID,
    flag_body,
    gate,
    headers,
    import_batch,
    list_flags,
    patch_flag,
)

ITEM_KEYS = {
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


def test_openapi_exposes_the_four_paths(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/admin/podcast/episodes/{episode_id}/risk-flags" in paths
    assert "post" in paths["/api/admin/podcast/episodes/{episode_id}/risk-flags"]
    assert "get" in paths["/api/admin/podcast/episodes/{episode_id}/risk-flags"]
    assert "/api/admin/podcast/risk-flags/{flag_id}" in paths
    assert "patch" in paths["/api/admin/podcast/risk-flags/{flag_id}"]
    assert "/api/admin/podcast/episodes/{episode_id}/authorization-gate" in paths


def test_import_response_contract(client, episode):
    response = import_batch(client, episode.id, [flag_body()])
    body = response.json()
    assert set(body) == {"episode_id", "received", "inserted", "duplicates", "items"}
    assert set(body["items"][0]) == ITEM_KEYS


def test_response_has_no_money_like_fields(client, episode):
    body = import_batch(client, episode.id, [flag_body()]).json()
    for key in body["items"][0]:
        assert not any(word in key for word in ("amount", "price", "cent", "fee", "money"))


def test_created_by_comes_from_header(client, episode, db):
    from sqlalchemy import text

    body = import_batch(client, episode.id, [flag_body()]).json()
    assert body["items"][0]["created_by"] == str(USER_ID)
    stored = db.execute(text("SELECT created_by FROM content_risk_flags")).scalar_one()
    assert str(stored) == str(USER_ID)


def test_list_filters_by_status(client, episode):
    import_batch(client, episode.id, [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")])
    items = list_flags(client, episode.id).json()["items"]
    patch_flag(client, items[0]["id"], {"status": "removed"})

    assert list_flags(client, episode.id, status="open").json()["total"] == 1
    assert list_flags(client, episode.id, status="removed").json()["total"] == 1
    assert list_flags(client, episode.id, status="authorized").json()["total"] == 0


def test_list_filters_by_source_and_type(client, episode):
    import_batch(
        client,
        episode.id,
        [
            flag_body(source="ai", start_sec=120, risk_type="third_party_info"),
            flag_body(source="staff", start_sec=305, risk_type="unauthorized_brand", ai_confidence=None),
        ],
    )
    assert list_flags(client, episode.id, source="ai").json()["total"] == 1
    assert list_flags(client, episode.id, source="staff").json()["total"] == 1
    assert list_flags(client, episode.id, risk_type="unauthorized_brand").json()["total"] == 1
    assert list_flags(client, episode.id, risk_type="other").json()["total"] == 0


def test_list_pagination(client, episode):
    import_batch(client, episode.id, [flag_body(start_sec=100 + i) for i in range(5)])
    page = list_flags(client, episode.id, limit=2, offset=2).json()
    assert page["total"] == 5
    assert page["limit"] == 2
    assert page["offset"] == 2
    assert len(page["items"]) == 2
    all_items = list_flags(client, episode.id, limit=200).json()["items"]
    starts = [item["start_sec"] for item in all_items]
    assert starts == [100, 101, 102, 103, 104]
    assert [item["start_sec"] for item in page["items"]] == starts[2:4]


def test_list_rejects_out_of_range_limit(client, episode):
    assert list_flags(client, episode.id, limit=0).status_code == 422
    assert list_flags(client, episode.id, limit=201).status_code == 422
    assert list_flags(client, episode.id, offset=-1).status_code == 422


def test_list_rejects_unknown_status_filter(client, episode):
    assert list_flags(client, episode.id, status="deleted").status_code == 422


def test_list_unknown_episode_returns_404(client):
    assert list_flags(client, uuid.uuid4()).status_code == 404


def test_patch_error_shape_is_stable(client, episode):
    flag = import_batch(client, episode.id, [flag_body()]).json()["items"][0]
    response = patch_flag(client, flag["id"], {"status": "authorized"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert set(detail) >= {"code", "message", "field"}
    assert detail["code"] == "authorization_required"


def test_unknown_header_org_is_used_for_isolation(client, episode):
    """别的组织拿不到这个节目的任何东西。"""
    other = {"X-Org-Id": "99999999-9999-9999-9999-999999999999"}
    response = client.get(f"/api/admin/podcast/episodes/{episode.id}/risk-flags", headers=other)
    assert response.status_code == 404


def test_invalid_org_header_returns_422(client, episode):
    response = client.get(
        f"/api/admin/podcast/episodes/{episode.id}/risk-flags", headers={"X-Org-Id": "not-a-uuid"}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_uuid"


def test_gate_response_contract(client, episode):
    body = gate(client, episode.id).json()
    assert set(body) == {"episode_id", "open_count", "total_count", "passed", "blocking_flag_ids", "checked_at"}
    assert body["episode_id"] == str(episode.id)


def test_import_then_list_reflects_same_rows(client, episode):
    imported = import_batch(client, episode.id, [flag_body(start_sec=120), flag_body(start_sec=200, risk_type="other")])
    listed = list_flags(client, episode.id).json()
    assert {item["id"] for item in imported.json()["items"]} == {item["id"] for item in listed["items"]}
    assert imported.json()["items"][0]["org_id"] == str(ORG_ID)
