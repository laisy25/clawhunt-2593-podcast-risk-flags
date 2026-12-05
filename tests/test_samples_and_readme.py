"""验收 4：样例转写稿与标红数据全部虚构，README 有声明；样例能被接口真实吃下。"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from conftest import ORG_ID, flag_body, import_batch, list_flags

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
README = ROOT / "README.md"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
URL_RE = re.compile(r"https?://[^\s)]+")


@pytest.fixture(scope="module")
def sample_data() -> dict:
    return json.loads((SAMPLES / "risk_flags_fictional.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def transcript() -> str:
    return (SAMPLES / "episode_transcript_fictional.md").read_text(encoding="utf-8")


def test_sample_files_exist():
    assert (SAMPLES / "episode_transcript_fictional.md").is_file()
    assert (SAMPLES / "risk_flags_fictional.json").is_file()
    assert (SAMPLES / "authorizations" / "AUTH-FICT-0001.md").is_file()


def test_sample_dataset_declares_fictional(sample_data):
    assert "虚构" in sample_data["declaration"]
    assert sample_data["dataset"].startswith("clawhunt-2593-fictional")


def test_transcript_is_declared_fictional(transcript):
    assert "内容声明" in transcript
    assert "虚构" in transcript
    assert "不对应任何真实个人、企业或品牌" in transcript or "不对应任何真实个人或企业" in transcript


def test_transcript_has_no_real_personal_data(transcript):
    assert not EMAIL_RE.search(transcript), "转写稿里不应出现邮箱"
    assert not PHONE_RE.search(transcript), "转写稿里不应出现手机号"
    assert not ID_CARD_RE.search(transcript), "转写稿里不应出现身份证号"
    assert "http://" not in transcript and "https://" not in transcript


def test_flags_have_no_real_personal_data(sample_data):
    payload = json.dumps(sample_data["flags"], ensure_ascii=False)
    assert not EMAIL_RE.search(payload)
    assert not PHONE_RE.search(payload)
    assert not ID_CARD_RE.search(payload)
    assert not URL_RE.search(payload)


def test_every_excerpt_comes_from_the_transcript(sample_data, transcript):
    """标红片段必须真的能在转写稿里定位，避免样例对不上稿子。"""
    for flag in sample_data["flags"]:
        assert flag["transcript_excerpt"] in transcript, flag["transcript_excerpt"]


def test_every_flag_start_matches_a_transcript_timestamp(sample_data, transcript):
    for flag in sample_data["flags"]:
        hh, rem = divmod(flag["start_sec"], 3600)
        mm, ss = divmod(rem, 60)
        stamp = f"[{hh:02d}:{mm:02d}:{ss:02d}]"
        assert stamp in transcript, f"{flag['start_sec']} 秒对应的 {stamp} 不在转写稿里"
        assert flag["end_sec"] > flag["start_sec"]


def test_sample_flags_pass_input_validation(sample_data):
    from app.schemas import RiskFlagIn

    for flag in sample_data["flags"]:
        parsed = RiskFlagIn(**flag)
        assert parsed.end_sec > parsed.start_sec
        if parsed.source == "staff":
            assert parsed.ai_confidence is None


def test_sample_episode_and_authorization_are_fictional(sample_data):
    episode = sample_data["episode"]
    authorization = sample_data["authorization"]
    assert "虚构" in episode["title"]
    assert episode["publish_state"] in ("draft", "scheduled", "published")
    assert authorization["doc_no"].startswith("AUTH-FICT")
    assert "虚构" in authorization["scope"]


def test_samples_import_end_to_end_and_are_idempotent(client, episode, sample_data):
    first = import_batch(client, episode.id, sample_data["flags"])
    assert first.status_code == 200, first.text
    assert first.json()["inserted"] == 6

    second = import_batch(client, episode.id, sample_data["flags"])
    assert second.status_code == 200
    assert second.json()["inserted"] == 0
    assert second.json()["duplicates"] == 6
    assert list_flags(client, episode.id).json()["total"] == 6


def test_readme_exists_and_declares_fictional_data():
    text = README.read_text(encoding="utf-8")
    assert "虚构" in text
    assert "声明" in text
    for keyword in ("样例", "测试"):
        assert keyword in text


def test_readme_documents_run_and_test_commands():
    text = README.read_text(encoding="utf-8")
    assert "alembic upgrade head" in text
    assert "python -m pytest" in text
    assert "DATABASE_URL" in text


def test_readme_documents_integration_points():
    text = README.read_text(encoding="utf-8")
    for keyword in ("podcast_episodes", "podcast_authorizations", "authorization-gate", "X-Org-Id"):
        assert keyword in text, keyword


def test_delivery_has_no_known_client_name():
    """交付物里不出现客户名称，只出现「会员空间平台」这类中性称呼。"""
    text = README.read_text(encoding="utf-8")
    assert "会员空间平台" in text
    for forbidden in ("星海集团", "云岭控股", "某某会员空间有限公司"):
        assert forbidden not in text
