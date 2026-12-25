"""実行結果を取り違えたり、未実施を合格と数えたりしない。"""

import hashlib
import json

import pytest

from tests.experiments.join470.comparison import compare as c


@pytest.fixture
def report():
    return {
        "baseline": c.BASE,
        "candidate": "baseline",
        "commit": c.COMMITS["baseline"],
        "fixture_sha256": hashlib.sha256((c.run.ROOT / "meeting.html").read_bytes()).hexdigest(),
        "platform": "試験",
        "arch": "試験",
        "python": "3.12",
        "dependencies": {"playwright": "1.60.0"},
        "tests": [
            dict(id=k, expected=c.run.expected(v), status=c.STATES[i % 3 + 1], reasons=["試験"], actual={})
            for i, (k, v) in enumerate(c.CASES.items())
        ],
    }


def read(tmp_path, report):
    folder = tmp_path / "baseline"
    folder.mkdir()
    (folder / "result.json").write_text(json.dumps(report), encoding="utf-8")
    return c.compare(tmp_path)


def test_incomplete(tmp_path, report):
    result = read(tmp_path, report)
    assert result["baseline"]["集計"] == {"成功": 0, "失敗": 6, "未実施": 5, "対象外": 5}
    assert "未測定" in result["direct"] and "集計" not in result["direct"]


@pytest.mark.parametrize("field", ["baseline", "candidate", "commit", "fixture_sha256"])
def test_mismatch(tmp_path, report, field):
    report[field] = "別の測定"
    with pytest.raises(ValueError, match="不一致"):
        read(tmp_path, report)


def test_duplicate(tmp_path, report):
    report["tests"].append(report["tests"][0])
    with pytest.raises(ValueError, match="重複"):
        read(tmp_path, report)


def test_missing_tail(tmp_path):
    key = "teams-main"
    (tmp_path / key).mkdir()
    (tmp_path / key / "audio.f32").write_bytes(b"")
    expected = c.run.expected("main")
    with pytest.raises(ValueError, match="矛盾"):
        c.inspect_row(tmp_path, key, dict(expected=expected, actual=expected, status="成功", reasons=[]))


def test_version(tmp_path, report):
    report["dependencies"]["playwright"] = "1.61.0"
    with pytest.raises(ValueError, match="主要依存"):
        read(tmp_path, report)
