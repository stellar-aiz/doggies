"""behavior/plugin/status.py: scenario の 5 つの状態と終了コード（#3449）。"""

from __future__ import annotations

import pytest

from behavior.plugin.status import Unmeasurable, classify, exit_code


@pytest.mark.parametrize(
    ("outcome", "exc", "expected"),
    [
        ("passed", None, ("pass", None)),
        ("skipped", pytest.skip.Exception("say が無い"), ("not_run", "say が無い")),
        ("skipped", None, ("not_run", "理由の記載なし")),
        ("failed", Unmeasurable("測れない"), ("unmeasurable", "測れない")),
        ("failed", AssertionError("拾い率 0.4 が 0.6 未満"), ("fail", "拾い率 0.4 が 0.6 未満")),
        ("failed", pytest.fail.Exception("不合格"), ("fail", "不合格")),
        ("failed", RuntimeError("壊れた"), ("error", "RuntimeError: 壊れた")),
        ("failed", TimeoutError("120 秒を超えた"), ("error", "TimeoutError: 120 秒を超えた")),
        ("failed", None, ("error", "失敗したが例外が渡されなかった")),
    ],
)
def test_classify(outcome, exc, expected):
    assert classify(outcome, exc) == expected


def test_classify_assertion_without_message_keeps_type():
    assert classify("failed", AssertionError()) == ("fail", "AssertionError（理由の記載なし）")


@pytest.mark.parametrize(
    ("statuses", "code"),
    [
        (["pass", "pass"], 0),
        (["pass", "fail"], 1),
        (["pass", "error", "not_run"], 1),
        (["pass", "not_run"], 2),
        (["pass", "unmeasurable"], 2),
        (["not_run"], 2),
        ([], 2),
    ],
)
def test_exit_code(statuses, code):
    assert exit_code(statuses) == code
