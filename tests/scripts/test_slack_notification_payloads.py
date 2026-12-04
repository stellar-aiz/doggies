"""既存 Slack 通知の文字 escape と文面互換性（#2898）。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASE = {
    "GITHUB_EVENT_NAME": "pull_request",
    "WORKFLOW": "CI",
    "NEEDS_JSON": '{"tests":{"result":"failure"}}',
    "SLACK_CHANNEL": "C0TEST",
    "RUN_URL": "https://example.invalid/run/1",
    "RUN_NUMBER": "1",
    "ACTOR": "tester",
    "PR_URL": "https://example.invalid/pr/2",
    "PR_NUMBER": "2",
    "PR_TITLE": "通常の修正",
    "REF_NAME": "main",
    "COMMIT_URL": "https://example.invalid/commit/abcdef0",
    "SHA": "abcdef012345",
    "RELEASE_NAME": "v1",
    "TAG_NAME": "v1",
    "RELEASE_URL": "https://example.invalid/release/v1",
    "RELEASE_BODY": "改善しました。",
    "ASSETS_JSON": "[]",
}
_UBUNTU_RUNNER_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="GitHub Actions の ubuntu runner でだけ動くスクリプト"
)


def payload(name, **overrides):
    result = subprocess.run(
        [str(ROOT / f".github/actions/notify-slack-{name}/build-payload.sh")],
        env={"PATH": os.environ["PATH"], **BASE, **overrides},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)["text"]


@_UBUNTU_RUNNER_ONLY
def test_failure_title_escapes_control_characters():
    text = payload("failure", PR_TITLE="fix: <value> & <other>")
    assert "<https://example.invalid/pr/2|#2 fix: &lt;value&gt; &amp; &lt;other&gt;>" in text
    # Run と PR の 2 本だけが Slack リンクとして残る。
    assert text.count("<") == 2


@_UBUNTU_RUNNER_ONLY
def test_failure_workflow_and_ref_escape_control_characters():
    text = payload("failure", GITHUB_EVENT_NAME="push", WORKFLOW="CI <test> & check", REF_NAME="fix/<value>&x")
    assert "*fix/&lt;value&gt;&amp;x is RED*" in text
    assert "CI &lt;test&gt; &amp; check" in text


@_UBUNTU_RUNNER_ONLY
def test_release_title_and_lead_escape_control_characters():
    text = payload("release", RELEASE_NAME="v1 <beta> & co", RELEASE_BODY="a < b & c > d")
    assert "*v1 &lt;beta&gt; &amp; co*" in text
    assert "> a &lt; b &amp; c &gt; d" in text


@_UBUNTU_RUNNER_ONLY
def test_release_escapes_tag_fallback():
    assert "*v1 &lt;beta&gt; &amp; co*" in payload("release", RELEASE_NAME="", TAG_NAME="v1 <beta> & co")


@_UBUNTU_RUNNER_ONLY
def test_release_truncates_before_escaping():
    text = payload("release", RELEASE_BODY="a" * 239 + "&" + "b" * 50)
    assert text.endswith("> " + "a" * 239 + "&amp;…")


@_UBUNTU_RUNNER_ONLY
@pytest.mark.parametrize(
    ("name", "overrides", "expected"),
    [
        (
            "failure",
            {},
            ":x: *CI failed* [tests] — <https://example.invalid/run/1|Run #1>\n"
            "PR: <https://example.invalid/pr/2|#2 通常の修正> by tester",
        ),
        (
            "failure",
            {"GITHUB_EVENT_NAME": "push"},
            ":rotating_light: *main is RED* — CI [tests] — <https://example.invalid/run/1|Run #1>\n"
            "commit: <https://example.invalid/commit/abcdef0|abcdef0> by tester",
        ),
        (
            "release",
            {},
            ":package: *v1* をリリースしました\n"
            "<https://example.invalid/release/v1|リリースノート> by tester\n\n> 改善しました。",
        ),
    ],
)
def test_ordinary_payload_is_unchanged(name, overrides, expected):
    assert payload(name, **overrides) == expected
