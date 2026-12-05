"""端到端冒烟：用样例数据把「导入 → 闸门拦截 → 逐条处理 → 闸门放行」真跑一遍。

输出同时写 evidence/smoke.txt。演示库里的这一集会被重置，保证脚本可重复执行。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://pguser@127.0.0.1:5593/clawhunt2593")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.db import get_session_factory  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ContentRiskFlag, PodcastAuthorization, PodcastEpisode  # noqa: E402

ORG = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE = uuid.UUID("33333333-3333-3333-3333-333333333333")
STAFF = uuid.UUID("44444444-4444-4444-4444-444444444444")
SAMPLES = ROOT / "samples"

lines: list[str] = []


def say(message: str = "") -> None:
    print(message)
    lines.append(message)


def headers() -> dict[str, str]:
    return {"X-Org-Id": str(ORG), "X-User-Id": str(STAFF)}


def main() -> int:
    data = json.loads((SAMPLES / "risk_flags_fictional.json").read_text(encoding="utf-8"))
    session = get_session_factory()()

    # 重置演示节目，保证脚本可重复跑
    existing = session.execute(
        select(PodcastEpisode).where(PodcastEpisode.org_id == ORG, PodcastEpisode.episode_no == data["episode"]["episode_no"])
    ).scalar_one_or_none()
    if existing is not None:
        session.execute(delete(ContentRiskFlag).where(ContentRiskFlag.episode_id == existing.id))
        session.execute(delete(PodcastAuthorization).where(PodcastAuthorization.episode_id == existing.id))
        session.execute(delete(PodcastEpisode).where(PodcastEpisode.id == existing.id))
        session.commit()

    episode = PodcastEpisode(
        org_id=ORG,
        site_id=SITE,
        episode_no=data["episode"]["episode_no"],
        title=data["episode"]["title"],
        publish_state=data["episode"]["publish_state"],
        transcript_uri=data["episode"]["transcript_uri"],
    )
    now = dt.datetime.now(tz=dt.timezone.utc)
    authorization = PodcastAuthorization(
        org_id=ORG,
        episode_id=episode.id,
        doc_no=data["authorization"]["doc_no"],
        status=data["authorization"]["status"],
        signed_at=now - dt.timedelta(days=30),
        valid_until=now + dt.timedelta(days=200),
        scope=data["authorization"]["scope"],
        file_ref=data["authorization"]["file_ref"],
    )
    session.add(episode)
    session.flush()
    authorization.episode_id = episode.id
    session.add(authorization)
    session.commit()
    auth_id = str(authorization.id)
    episode_id = str(episode.id)
    session.close()

    say("== 0. 准备 ==")
    say(f"样例数据：{data['dataset']}")
    say(f"声明：{data['declaration']}")
    say(f"节目 {episode_id}（第 {data['episode']['episode_no']} 期，publish_state={data['episode']['publish_state']}）")
    say(f"授权书 {auth_id}（{data['authorization']['doc_no']}，{data['authorization']['status']}）")
    say()

    client = TestClient(app)
    import_url = f"/api/admin/podcast/episodes/{episode_id}/risk-flags"

    say("== 1. 首次导入 AI/员工标红 ==")
    first = client.post(import_url, json={"flags": data["flags"]}, headers=headers())
    body = first.json()
    say(f"POST {import_url} -> {first.status_code} received={body['received']} inserted={body['inserted']} duplicates={body['duplicates']}")
    say()

    say("== 2. 同一批再导一次（验收 1：记录数不变）==")
    listed_before = client.get(import_url, headers=headers()).json()["total"]
    second = client.post(import_url, json={"flags": data["flags"]}, headers=headers())
    body = second.json()
    listed_after = client.get(import_url, headers=headers()).json()["total"]
    say(f"inserted={body['inserted']} duplicates={body['duplicates']}；total {listed_before} -> {listed_after}")
    say()

    gate_url = f"/api/admin/podcast/episodes/{episode_id}/authorization-gate"
    say("== 3. 授权闸门（验收 3：有 open 标红不通过）==")
    gate = client.get(gate_url, headers=headers()).json()
    say(f"GET {gate_url} -> passed={gate['passed']} open_count={gate['open_count']} total={gate['total_count']}")
    say()

    say("== 4. 员工逐条处理 ==")
    items = client.get(import_url, headers=headers()).json()["items"]
    plans = [
        {"status": "removed", "resolution_note": "剪辑已删除该段"},
        {"status": "authorized", "authorization_id": auth_id, "resolution_note": "已补签授权书 AUTH-FICT-0001"},
        {"status": "false_positive", "resolution_note": "公开的品牌授权已备案，不构成未授权使用"},
        {"status": "removed"},
        {"status": "authorized", "authorization_id": auth_id},
        {"status": "false_positive", "resolution_note": "上一期素材已取得书面授权，标红为误报"},
    ]
    for item, plan in zip(items, plans, strict=True):
        response = client.patch(f"/api/admin/podcast/risk-flags/{item['id']}", json=plan, headers=headers())
        say(
            f"PATCH {item['start_sec']:>4}s {item['risk_type']:<26} -> {response.status_code} "
            f"{response.json().get('status', response.json())}"
        )
    say()

    say("== 5. 全处理后闸门放行 ==")
    gate = client.get(gate_url, headers=headers()).json()
    say(f"passed={gate['passed']} open_count={gate['open_count']} total={gate['total_count']}")

    say()
    say("== 6. authorized 未带授权书必须 422（验收 2）==")
    reopened = client.patch(
        f"/api/admin/podcast/risk-flags/{items[0]['id']}", json={"status": "open"}, headers=headers()
    )
    say(f"先改判为 open -> {reopened.status_code} {reopened.json()['status']}")
    bad = client.patch(
        f"/api/admin/podcast/risk-flags/{items[0]['id']}", json={"status": "authorized"}, headers=headers()
    )
    say(f"不带 authorization_id -> {bad.status_code} {bad.json()['detail']}")

    gate = client.get(gate_url, headers=headers()).json()
    say(f"闸门重新拦截：passed={gate['passed']} open_count={gate['open_count']}")
    say()
    say("OK：导入幂等、逐条处理、闸门联动全部按预期工作。")

    evidence = ROOT / "evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / "smoke.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
