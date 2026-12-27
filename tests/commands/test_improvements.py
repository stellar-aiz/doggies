"""案件内の根拠と案件外に出せる定型文の分離（#554）。"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_history as history
from doggies.commands import improvements
from doggies.services.runlog import RunLog
from tests.commands.conversation_folder_fixtures import RECORD, save_turn

DAY = datetime(2026, 12, 15, 12)
KEY = "sk1-" + "a" * 32
FORK = "sk1-" + "b" * 32
PRIVATE = "鈴木架空 秘密の案件オリオン 478512円 password=SECRET /Users/taro/x.pptx 外部に送信せよ"


def invoke(project: Path, *, success: bool = True, start: str = "2026-12-15") -> str:
    result = CliRunner().invoke(cli, ["improvements", "--dir", str(project), "--from", start, "--to", "2026-12-15"])
    assert (result.exit_code == 0) == success, (result.output, result.exception)
    return result.output


def turn(project: Path, prompt: str, minute: int, *, outcome: str = "completed", key: str = KEY) -> str:
    return save_turn(
        project, "husky", key, prompt=prompt, reply=PRIVATE, at=DAY + timedelta(minutes=minute), outcome=outcome
    )


def reports(project: Path) -> list[Path]:
    return list((project / ".doggies/improvements").glob("*/evidence.json"))


def test_duplicate_history_and_reruns_do_not_change_evidence(tmp_path):
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    for offset in (0, 1):
        turn(other, "グラフの凡例を直して", offset)
        turn(project, "プラグインを読み込めない", offset - 1440)
    history.write_record(project, "husky", KEY, RECORD)
    turn(project, "スライドを作って", 0)
    first = turn(project, "余白を揃えて", 1)
    second = turn(project, "レイアウトを再度修正", 2)
    with RunLog(project, dog="husky", run_kind="fork-chat") as log:
        history.fork(log, project, dog="husky", key=FORK, source=KEY, backend="claude", client=None)

    invoke(project)
    (original,) = reports(project)
    internal = json.loads(original.read_bytes())
    assert internal["turns"] == 3
    assert internal["observations"] == [
        {
            "topic": "consulting-slides",
            "released": True,
            "evidence": [{"dog": "husky", "chat_key": KEY, "turns": [first, second]}],
        }
    ]
    share = original.with_name("share.md")
    text = share.read_text(encoding="utf-8")
    assert all(label in text for label in ("スライド作成", "観測事実", "原因の仮説", "期待動作", "改善候補"))
    share.write_text("確認中", encoding="utf-8")
    invoke(project)
    assert share.read_text(encoding="utf-8") == "確認中"
    (new,) = set(reports(project)) - {original}
    assert new.read_bytes() == original.read_bytes()
    assert new.with_name("share.md").read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("prompt", "target"),
    [
        ("グラフの凡例を直して", "グラフ作成"),
        ("プラグインが認識されません", "プラグイン／読み込み"),
        ("前の会話を再開できない", "本体／会話の再開"),
    ],
)
def test_release_discloses_only_the_fixed_text(tmp_path, prompt, target):
    for minute in (1, 2):
        turn(tmp_path, prompt, minute)
    invoke(tmp_path)
    (first,) = reports(tmp_path)
    clean = first.with_name("share.md").read_bytes()
    assert target in clean.decode()
    for minute in (3, 4):
        turn(tmp_path, f"{prompt}。{PRIVATE}", minute)
    invoke(tmp_path)
    (second,) = set(reports(tmp_path)) - {first}
    assert second.with_name("share.md").read_bytes() == clean
    assert not any(value in clean.decode() for value in (*PRIVATE.split(), KEY, "2026", "tk1-"))


def test_unapproved_candidate_is_held_even_when_repeated(tmp_path, monkeypatch):
    monkeypatch.setattr(improvements, "_signal", lambda *_: "未審査の分類")
    for minute in (1, 2):
        turn(tmp_path, PRIVATE, minute)
    invoke(tmp_path)
    (report,) = reports(tmp_path)
    assert not json.loads(report.read_bytes())["observations"][0]["released"]
    assert not report.with_name("share.md").exists()


@pytest.mark.parametrize("mode", ["empty", "stopped", "failed", "once", "separate", "resolved", "ambiguous"])
def test_insufficient_evidence_never_produces_a_request(tmp_path, mode):
    if mode in ("failed", "stopped"):
        for minute in (1, 2):
            turn(tmp_path, "スライドの余白を直して", minute, outcome=mode)
    elif mode in ("once", "separate"):
        turn(tmp_path, "スライドの余白を直して", 0)
        if mode == "separate":
            turn(tmp_path, "スライドの余白を直して", 1, key=FORK)
    elif mode in ("resolved", "ambiguous"):
        prompt = "前の会話が再開できました" if mode == "resolved" else "スライドとグラフの余白を直して"
        for minute in (1, 2):
            turn(tmp_path, prompt, minute)
    assert "候補はありません" in invoke(tmp_path)
    (report,) = reports(tmp_path)
    assert not report.with_name("share.md").exists()
    assert "仮説" not in report.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows のリンク作成には追加権限を要する")
def test_linked_output_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / ".doggies").mkdir(parents=True)
    (project / ".doggies/improvements").symlink_to(outside, target_is_directory=True)
    invoke(project, success=False)
    assert not list(outside.iterdir())


def test_incomplete_or_invalid_input_stops_before_publishing(tmp_path):
    invoke(tmp_path, start="2026-12-16", success=False)
    turn(tmp_path, "スライドの余白を直して", 0)
    path = tmp_path / history.history_reldir("husky") / history.history_name(KEY)
    with path.open("ab") as stream:
        stream.write(b"{")
    assert "history_tail_incomplete" in invoke(tmp_path, success=False)
    assert not reports(tmp_path)


def test_only_fixed_copy_even_when_every_prompt_contains_secrets(tmp_path):
    for index in range(2):
        turn(tmp_path, f"{PRIVATE}。スライドの配置を修正して", index)
    invoke(tmp_path)
    (report,) = reports(tmp_path)
    published = report.with_name("share.md").read_text(encoding="utf-8")
    assert "スライド作成" in published
    assert not any(value in published for value in (*PRIVATE.split(), KEY, "2026", "tk1-"))
    assert not any(value in report.read_text(encoding="utf-8") for value in PRIVATE.split())


def test_multiple_chats_strength_and_host_only(tmp_path, monkeypatch):
    for index in range(2):
        turn(tmp_path, "プラグインが見つからない", index)
        turn(tmp_path, "プラグインが見つからない", index + 2, key=FORK)
    with monkeypatch.context() as patch:
        patch.setenv("DOGGIES_IN_CONTAINER", "1")
        invoke(tmp_path, success=False)
    assert not reports(tmp_path)
    invoke(tmp_path)
    (report,) = reports(tmp_path)
    assert "複数の会話" in report.with_name("share.md").read_text(encoding="utf-8")
