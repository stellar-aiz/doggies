"""``.github/workflows/pr-review-notify.yml`` と ``notify-slack-pr-review`` の契約（#2891）。

守るのは「PR のコメントとレビューが 1 件につき 1 回だけ Slack へ流れ、落としたものは
落としたと分かること」。固定するのは:

1. **購読する事象は 2 つだけ**（``issue_comment: created`` / ``pull_request_review: submitted``）。
   ``pull_request_review_comment`` を足すとレビュー 1 件が N+1 回流れる
2. **job の if で PR・bot・作者本人を落とす**。スクリプト側で握り潰すと Actions に skipped が
   残らず「落としたこと」が見えなくなる。``if`` の検査は式の部分文字列を見る仕組みのトリップ
   ワイヤで、挙動の検証ではない（GitHub の式を評価する器を持たない）
3. **権限は読み取りだけ、checkout は既定ブランチ**。PR の head を実行しない
4. **文面は env だけから組める**（AC-2〜AC-4）。CI を回さずローカルで検証できる
5. **Slack の失敗は warning で可視化する**（AC-5）。隣の 2 action と同じ

AC 番号は #2891 の体系。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "pr-review-notify.yml"
ACTION_DIR = REPO_ROOT / ".github" / "actions" / "notify-slack-pr-review"
ACTION_PATH = ACTION_DIR / "action.yml"
SCRIPT_PATH = ACTION_DIR / "build-payload.sh"
_UBUNTU_RUNNER_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="GitHub Actions の ubuntu runner でだけ動くスクリプト"
)
_UBUNTU_RUNNER_ONLY_WITH_JQ = pytest.mark.skipif(
    sys.platform == "win32", reason="GitHub Actions の ubuntu runner でだけ動くスクリプト（jq が要る）"
)


@pytest.fixture(scope="module")
def workflow() -> dict:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    # PyYAML は `on:` を bool の True として読む（YAML 1.1）。
    data["on"] = data.get("on", data.get(True))
    return data


@pytest.fixture(scope="module")
def action() -> dict:
    return yaml.safe_load(ACTION_PATH.read_text(encoding="utf-8"))


def _payload(**env: str) -> dict:
    """``build-payload.sh`` を env だけで実行し、stdout の JSON を返す。"""
    base = {
        "EVENT_NAME": "issue_comment",
        "SLACK_CHANNEL": "C0TEST",
        "PR_NUMBER": "2891",
        "PR_TITLE": "ci(system): PR のコメントとレビューを Slack へ通知する",
        "PR_URL": "https://github.com/stellar-aiz/doggies/pull/2891",
        "ACTOR": "example-user",
        "BODY": "LGTM",
        "TARGET_URL": "https://github.com/stellar-aiz/doggies/pull/2891#issuecomment-1",
    }
    base.update(env)
    result = subprocess.run(
        [str(SCRIPT_PATH)],
        env={**base, "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


# --- AC-1: workflow の構造 -------------------------------------------------


def test_ac1_subscribes_only_comment_created_and_review_submitted(workflow):
    assert workflow["on"] == {
        "issue_comment": {"types": ["created"]},
        "pull_request_review": {"types": ["submitted"]},
    }
    assert "pull_request_review_comment" not in workflow["on"], "行コメントごとに N+1 回流れる"


def test_ac1_job_if_drops_non_pr_bots_and_self_comments(workflow):
    condition = workflow["jobs"]["notify"]["if"]
    assert "github.event.issue.pull_request != null" in condition, "素の Issue のコメントを落とす"
    assert "github.event.comment.user.type != 'Bot'" in condition
    assert "github.event.review.user.type != 'Bot'" in condition
    assert "github.event.comment.user.login != github.event.issue.user.login" in condition
    assert "github.event.review.user.login != github.event.pull_request.user.login" in condition


def test_ac1_permissions_are_read_only_and_checkout_is_default_branch(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["notify"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["persist-credentials"] is False


def test_ac1_calls_the_composite_action_with_the_bot_token(workflow):
    steps = workflow["jobs"]["notify"]["steps"]
    notify = next(s for s in steps if s.get("uses") == "./.github/actions/notify-slack-pr-review")
    assert notify["with"]["slack-bot-token"] == "${{ secrets.SLACK_BOT_TOKEN }}"


# --- AC-2〜AC-4: 文面 ------------------------------------------------------


@_UBUNTU_RUNNER_ONLY
def test_ac2_comment_payload_carries_pr_link_actor_excerpt_and_comment_link():
    payload = _payload(BODY='これは "引用" と \\ バックスラッシュ')
    assert payload["channel"] == "C0TEST"
    text = payload["text"]
    assert text.startswith(":speech_balloon: *コメント* ")
    assert (
        "<https://github.com/stellar-aiz/doggies/pull/2891"
        "|#2891 ci(system): PR のコメントとレビューを Slack へ通知する>"
    ) in text
    assert "by example-user" in text
    assert 'これは "引用" と \\ バックスラッシュ' in text
    assert "<https://github.com/stellar-aiz/doggies/pull/2891#issuecomment-1|コメントを開く>" in text


@_UBUNTU_RUNNER_ONLY
@pytest.mark.parametrize(
    ("state", "head"),
    [
        ("changes_requested", ":no_entry: *変更を要求*"),
        ("approved", ":white_check_mark: *Approve*"),
        ("commented", ":eyes: *レビューコメント*"),
        # REST API は大文字で返す。webhook の小文字と同じ分岐へ寄せる
        ("CHANGES_REQUESTED", ":no_entry: *変更を要求*"),
    ],
)
def test_ac3_review_head_follows_the_state(state, head):
    text = _payload(EVENT_NAME="pull_request_review", REVIEW_STATE=state, BODY="")["text"]
    assert text.startswith(head + " ")


@_UBUNTU_RUNNER_ONLY
def test_ac3_review_without_body_has_no_empty_excerpt_line():
    text = _payload(EVENT_NAME="pull_request_review", REVIEW_STATE="commented", BODY="")["text"]
    assert "\n\n" not in text
    assert text.splitlines()[-1] == ("<https://github.com/stellar-aiz/doggies/pull/2891#issuecomment-1|レビューを開く>")
    assert len(text.splitlines()) == 2


@_UBUNTU_RUNNER_ONLY
def test_ac4_excerpt_is_truncated_to_200_chars_then_escaped():
    body = "あ" * 199 + "&" + "い" * 50
    text = _payload(BODY=body)["text"]
    excerpt = text.splitlines()[1]
    assert excerpt == "あ" * 199 + "&amp;" + "…", "200 文字で切ってから escape する"


@_UBUNTU_RUNNER_ONLY
def test_ac4_mrkdwn_control_chars_are_escaped_in_body_and_title():
    text = _payload(BODY="a < b & c > d", PR_TITLE="<title> & co")["text"]
    assert "a &lt; b &amp; c &gt; d" in text
    assert "|#2891 &lt;title&gt; &amp; co>" in text


@_UBUNTU_RUNNER_ONLY
def test_ac4_crlf_body_is_normalised_and_trailing_newlines_dropped():
    text = _payload(BODY="one\r\ntwo\r\n\n")["text"]
    assert "\r" not in text
    assert text.splitlines()[1:3] == ["one", "two"]


@_UBUNTU_RUNNER_ONLY
def test_unknown_event_fails_loudly():
    result = subprocess.run(
        [str(SCRIPT_PATH)],
        env={"EVENT_NAME": "push", "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "unsupported EVENT_NAME" in result.stderr


# --- AC-5: action の配線と失敗の可視化 --------------------------------------


@pytest.mark.parametrize("name", ["failure", "release", "pr-review"])
def test_ac5_action_surfaces_slack_errors_as_warning(name):
    action = yaml.safe_load(
        (REPO_ROOT / ".github/actions" / f"notify-slack-{name}" / "action.yml").read_text(encoding="utf-8")
    )
    run = action["runs"]["steps"][0]["run"]
    assert "jq -e '.ok'" in run
    assert "::warning::Slack notification failed:" in run
    # curl 自体の失敗（DNS / TLS）は set -e で step が落ちて warning に届かないので、同じ形の応答に畳む
    assert '|| response="{\\"ok\\":false' in run


def test_ac5_action_posts_to_the_same_channel_as_ci_failures(action):
    """#2891 D2: 通知先は CI 失敗通知と同じ。文字列でなく隣の action と等しいことを固定する。"""
    failure = yaml.safe_load(
        (REPO_ROOT / ".github" / "actions" / "notify-slack-failure" / "action.yml").read_text(encoding="utf-8")
    )
    assert action["runs"]["steps"][0]["env"]["SLACK_CHANNEL"] == failure["runs"]["steps"][0]["env"]["SLACK_CHANNEL"]


def test_ac5_user_input_reaches_the_script_only_through_env(action):
    """本文は利用者入力。run: に補間せず env 経由でだけ渡す（script injection を避ける）。"""
    step = action["runs"]["steps"][0]
    assert "github.event.comment" not in step["run"]
    assert "github.event.review" not in step["run"]
    assert step["env"]["BODY"] == "${{ github.event.comment.body || github.event.review.body }}"


@_UBUNTU_RUNNER_ONLY_WITH_JQ
@pytest.mark.parametrize("name", ["failure", "release", "pr-review"])
@pytest.mark.parametrize(
    ("stub", "warning"),
    [
        ("exit 6", "curl exit 6"),
        ('printf \'%s\' \'{"ok":false,"error":"not_in_channel"}\'', "not_in_channel"),
        ("printf '%s' '{\"ok\":true}'", None),
    ],
)
def test_notification_transport_runs_under_errexit(name, stub, warning, tmp_path):
    """実際の投稿ブロックを厳格な bash と偽 curl で実行し、外部へは送信しない。"""
    action = yaml.safe_load(
        (REPO_ROOT / ".github/actions" / f"notify-slack-{name}" / "action.yml").read_text(encoding="utf-8")
    )
    run = action["runs"]["steps"][0]["run"]
    # 文面生成は別テストの責務。GitHub の式は固定のダミー値へ解決する。
    run = run[run.index("response=") :]
    run = run.replace("${{ inputs.slack-bot-token }}", "test-token")
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/bash\n" + stub + "\n")
    curl.chmod(0o755)
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", run],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "payload": "{}"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    expected = f"::warning::Slack notification failed: {warning}\n" if warning else ""
    assert result.stdout == expected
