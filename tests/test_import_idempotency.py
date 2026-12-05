"""验收 1：同一批标红重复导入两次，记录数不变。外加导入侧的入参校验。"""

from __future__ import annotations

import concurrent.futures

from sqlalchemy import text

from conftest import (
    ORG_ID,
    OTHER_ORG_ID,
    count_rows,
    flag_body,
    headers,
    import_batch,
    list_flags,
    patch_flag,
)
from app.db import get_session_factory
from app.schemas import RiskFlagIn
from app.services.risk_flags import import_flags


def test_first_import_inserts_every_flag(client, episode):
    flags = [
        flag_body(risk_type="third_party_info", start_sec=120, end_sec=138),
        flag_body(risk_type="undisclosed_business_data", start_sec=305, end_sec=330, ai_confidence=0.77),
        flag_body(source="staff", risk_type="unauthorized_brand", start_sec=451, end_sec=470, ai_confidence=None),
    ]
    response = import_batch(client, episode.id, flags)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["received"] == 3
    assert body["inserted"] == 3
    assert body["duplicates"] == 0
    assert len(body["items"]) == 3


def test_second_identical_import_keeps_record_count(client, episode, db):
    """验收 1 的主用例：同一批导两次，库里的行数不变。"""
    flags = [flag_body(start_sec=120), flag_body(start_sec=305, risk_type="other")]
    first = import_batch(client, episode.id, flags)
    assert first.json()["inserted"] == 2
    count_after_first = count_rows(db, "episode_id = :eid", {"eid": episode.id})

    second = import_batch(client, episode.id, flags)
    assert second.status_code == 200
    payload = second.json()
    assert payload["received"] == 2
    assert payload["inserted"] == 0
    assert payload["duplicates"] == 2
    count_after_second = count_rows(db, "episode_id = :eid", {"eid": episode.id})

    assert count_after_first == 2
    assert count_after_second == count_after_first
    listed = list_flags(client, episode.id)
    assert listed.json()["total"] == 2


def test_duplicate_import_does_not_reset_processed_status(client, episode):
    """重复导入只补缺，不能把员工已处理的标红改回 open。"""
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    flag_id = list_flags(client, episode.id).json()["items"][0]["id"]

    resolved = client.patch(
        f"/api/admin/podcast/risk-flags/{flag_id}",
        json={"status": "removed", "resolution_note": "剪辑已删掉这一句"},
        headers=headers(),
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "removed"

    again = import_batch(client, episode.id, [flag_body(start_sec=120)])
    assert again.json()["duplicates"] == 1
    items = list_flags(client, episode.id).json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "removed"


def test_duplicate_import_keeps_first_excerpt_and_confidence(client, episode):
    """同一幂等键第二次带了不同文案，保留入库的那份，不覆盖。"""
    import_batch(client, episode.id, [flag_body(start_sec=120, transcript_excerpt="第一次入库的虚构片段", ai_confidence=0.71)])
    import_batch(
        client,
        episode.id,
        [flag_body(start_sec=120, transcript_excerpt="第二次导入时模型换了措辞的片段", ai_confidence=0.95)],
    )
    items = list_flags(client, episode.id).json()["items"]
    assert len(items) == 1
    assert items[0]["transcript_excerpt"] == "第一次入库的虚构片段"
    assert abs(items[0]["ai_confidence"] - 0.71) < 1e-6


def test_inline_duplicates_in_one_batch_collapse(client, episode):
    flags = [
        flag_body(start_sec=120),
        flag_body(start_sec=120),
        flag_body(start_sec=120, risk_type="other"),
    ]
    response = import_batch(client, episode.id, flags)
    assert response.status_code == 200
    body = response.json()
    assert body["inserted"] == 2
    assert body["duplicates"] == 1
    assert len(body["items"]) == 2


def test_same_start_different_risk_type_inserts_both(client, episode):
    import_batch(
        client,
        episode.id,
        [flag_body(start_sec=200, risk_type="third_party_info"), flag_body(start_sec=200, risk_type="unauthorized_brand")],
    )
    assert list_flags(client, episode.id).json()["total"] == 2


def test_same_start_different_source_inserts_both(client, episode):
    import_batch(
        client,
        episode.id,
        [flag_body(start_sec=200, source="ai"), flag_body(start_sec=200, source="staff", ai_confidence=None)],
    )
    assert list_flags(client, episode.id).json()["total"] == 2


def test_soft_deleted_flag_can_be_reimported(client, episode, db):
    """软删除的标红不占用幂等键，重新导入会补一条新的。"""
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    db.execute(
        text("UPDATE content_risk_flags SET deleted_at = now() WHERE episode_id = :eid"),
        {"eid": episode.id},
    )
    db.commit()
    assert list_flags(client, episode.id).json()["total"] == 0

    again = import_batch(client, episode.id, [flag_body(start_sec=120)])
    assert again.json()["inserted"] == 1
    assert list_flags(client, episode.id).json()["total"] == 1
    assert count_rows(db, "episode_id = :eid", {"eid": episode.id}) == 2


def test_concurrent_duplicate_import_inserts_once(client, episode):
    """并发导入同一批：部分唯一索引兜底，最终只有一份。"""
    flags = [flag_body(start_sec=100 + i) for i in range(6)]

    def worker(_index: int) -> int:
        session = get_session_factory()()
        try:
            parsed = [RiskFlagIn(**item) for item in flags]
            result = import_flags(
                session, org_id=ORG_ID, episode_id=episode.id, flags=parsed, actor_id=None
            )
            return result.inserted
        finally:
            session.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        inserted_counts = list(pool.map(worker, range(4)))

    session = get_session_factory()()
    try:
        total = session.execute(
            text("SELECT count(*) FROM content_risk_flags WHERE episode_id = :eid"), {"eid": episode.id}
        ).scalar_one()
    finally:
        session.close()
    assert total == 6
    assert sum(inserted_counts) == 6


def test_import_response_is_sorted_by_start_sec(client, episode):
    import_batch(client, episode.id, [flag_body(start_sec=400), flag_body(start_sec=60), flag_body(start_sec=200)])
    starts = [item["start_sec"] for item in list_flags(client, episode.id).json()["items"]]
    assert starts == sorted(starts)


def test_import_requires_at_least_one_flag(client, episode):
    response = client.post(
        f"/api/admin/podcast/episodes/{episode.id}/risk-flags", json={"flags": []}, headers=headers()
    )
    assert response.status_code == 422


def test_import_rejects_batch_over_limit(client, episode):
    flags = [flag_body(start_sec=i) for i in range(201)]
    response = import_batch(client, episode.id, flags)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "batch_too_large"


def test_import_unknown_episode_returns_404(client, episode):
    import uuid

    response = import_batch(client, uuid.uuid4(), [flag_body()])
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "episode_not_found"


def test_import_other_org_episode_returns_404(client, foreign_episode):
    response = import_batch(client, foreign_episode.id, [flag_body()], org_id=ORG_ID)
    assert response.status_code == 404


def test_import_rejects_end_before_start(client, episode):
    response = import_batch(client, episode.id, [flag_body(start_sec=300, end_sec=200)])
    assert response.status_code == 422


def test_import_rejects_confidence_out_of_range(client, episode):
    response = import_batch(client, episode.id, [flag_body(ai_confidence=1.4)])
    assert response.status_code == 422


def test_import_rejects_confidence_on_staff_flag(client, episode):
    response = import_batch(client, episode.id, [flag_body(source="staff", ai_confidence=0.5)])
    assert response.status_code == 422


def test_import_rejects_blank_excerpt(client, episode):
    response = import_batch(client, episode.id, [flag_body(transcript_excerpt="   ")])
    assert response.status_code == 422


def test_import_rejects_unknown_risk_type(client, episode):
    response = import_batch(client, episode.id, [flag_body(risk_type="copyright")])
    assert response.status_code == 422


def test_import_rejects_unknown_source(client, episode):
    response = import_batch(client, episode.id, [flag_body(source="crawler")])
    assert response.status_code == 422


def test_import_rejects_unknown_field(client, episode):
    payload = flag_body()
    payload["amount_cents"] = 19900  # AI 不产金额，多余字段直接拒
    response = import_batch(client, episode.id, [payload])
    assert response.status_code == 422


def test_import_never_changes_episode_publish_state(client, published_episode, db):
    """AI 输出只进复核队列：导入不发布、不下架、不删除节目。"""
    before = db.execute(
        text("SELECT publish_state, deleted_at FROM podcast_episodes WHERE id = :eid"),
        {"eid": published_episode.id},
    ).one()
    import_batch(client, published_episode.id, [flag_body(start_sec=10)])
    db.expire_all()
    after = db.execute(
        text("SELECT publish_state, deleted_at FROM podcast_episodes WHERE id = :eid"),
        {"eid": published_episode.id},
    ).one()
    assert before == after
    assert after.publish_state == "published"
    assert after.deleted_at is None


def test_duplicate_import_keeps_authorization_link(client, episode, authorization):
    """重复导入不会把已经补过授权的标红改回 open，也不丢 authorization_id。"""
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    flag_id = list_flags(client, episode.id).json()["items"][0]["id"]
    patch_flag(
        client,
        flag_id,
        {"status": "authorized", "authorization_id": str(authorization.id), "resolution_note": "已补签"},
    )
    again = import_batch(client, episode.id, [flag_body(start_sec=120)])
    assert again.json()["duplicates"] == 1
    item = list_flags(client, episode.id).json()["items"][0]
    assert item["status"] == "authorized"
    assert item["authorization_id"] == str(authorization.id)


def test_cross_episode_same_start_and_type_does_not_conflict(client, episode, published_episode):
    """幂等键按集作用域：两集同起点、同风险类型可以各自有一条。"""
    import_batch(client, episode.id, [flag_body(start_sec=120)])
    import_batch(client, published_episode.id, [flag_body(start_sec=120)])
    assert list_flags(client, episode.id).json()["total"] == 1
    assert list_flags(client, published_episode.id).json()["total"] == 1


def test_import_does_not_write_to_other_org(client, episode, foreign_episode, db):
    import_batch(client, episode.id, [flag_body(start_sec=11)])
    import_batch(client, foreign_episode.id, [flag_body(start_sec=11)], org_id=OTHER_ORG_ID)
    own = count_rows(db, "org_id = :org", {"org": ORG_ID})
    other = count_rows(db, "org_id = :org", {"org": OTHER_ORG_ID})
    assert (own, other) == (1, 1)
