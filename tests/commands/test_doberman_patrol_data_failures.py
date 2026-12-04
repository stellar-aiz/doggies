"""``doberman patrol --target data``: 上限を使い切った・LLM の呼び出しが失敗したときの扱い（#3531）。

実 LLM は呼ばない。``data_tags.resolve`` を偽の backend に差し替え、confined の子の中（``IN_CONTAINER_ENV``）として
走らせる（``test_doberman_patrol_data.py`` と同じやり方。応答の作り方もそこのものを使う）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from doggies.cli import cli
from doggies.commands.doberman import data_report, data_tags
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from tests.commands.test_doberman_patrol_data import (
    _DATA,
    _Fake,
    _events,
    _folder_of,
    _index_lines,
    _patrol,
    _rows,
    _tag,
)

_FOLDER = "20261105_ヒアリング/"
_LOOSE = ("20261003_見積.md", "メモ.md", "20261010_議事メモ.md")


class _Failing(_Fake):
    """``target`` の呼び出し（``file``・``folder``・``all``）だけ、例外で落ちる偽の backend。"""

    def __init__(self, target: str) -> None:
        super().__init__()
        self.target = target

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        kind = "folder" if _folder_of(prompt) is not None else "file"
        if self.target in ("all", kind):
            raise RuntimeError("boom")
        return TurnResult(text="", session_id="sess", structured_output=self.reply(prompt))


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    (tmp_path / _DATA).mkdir()
    return tmp_path


def _loose(project: Path, count: int) -> None:
    for name in _LOOSE[:count]:
        (project / _DATA / name).write_text(f"# {name}\n見積の明細。\n", encoding="utf-8")


def _tagged(project: Path) -> list[str]:
    return sorted(f"{p.parent.name}/" for p in (project / _DATA).glob("*/TAG.md"))


# ---------------------------------------------------------------------------
# 現象 1: 直置きの分で上限を使い切っても、聞いた値は TAG.md に残る
# ---------------------------------------------------------------------------


def test_ac1_ac2_values_asked_for_loose_files_are_kept_when_the_limit_runs_out(project, monkeypatch):
    _loose(project, 2)
    code, payload = _patrol(project, fake := _Fake(), monkeypatch, "--limit", "2")
    assert code == 0, payload
    assert (len(fake.files), fake.folders) == (2, [])  # 上限を超えて呼ばない
    folders = _tagged(project)
    assert len(folders) == 2
    for folder in folders:
        rows = _rows(project, folder)
        assert len(rows) == 1 and "数値データ" in rows[0] and "の概要" in rows[0]
        assert (_tag(project, folder)["summary"], _tag(project, folder)["contents"]) == (None, "")
    assert (payload["tag"]["written"], payload["tag"]["remaining"]) == (2, 2)
    deferred = [e["payload"] for e in _events(project) if e["event"] == "data_folder_tagged"]
    assert [(e["outcome"], e["rows_new"], e["asked"]) for e in deferred] == [("written", 1, [])] * 2

    # AC-2: 次の実行はファイルを聞き直さず、フォルダの概要だけを聞く
    code, payload = _patrol(project, again := _Fake(), monkeypatch, "--limit", "2")
    assert code == 0, payload
    assert (again.files, again.folders) == ([], folders)
    assert all(_tag(project, folder)["summary"] == f"{folder} の概要" for folder in folders)


def test_ac2_index_lists_a_folder_whose_summary_is_not_asked_yet(project, monkeypatch):
    _loose(project, 2)
    _patrol(project, _Fake(), monkeypatch, "--limit", "2")
    lines = _index_lines(project)
    assert sorted(line.split(" | ")[0] for line in lines) == [f"- 2_Data/{f}" for f in _tagged(project)]
    assert all("概要はまだありません" in line for line in lines)


def test_ac3_the_limit_is_not_exceeded_and_asked_values_stay(project, monkeypatch):
    _loose(project, 3)
    code, payload = _patrol(project, fake := _Fake(), monkeypatch, "--limit", "2")
    assert code == 0, payload
    assert len(fake.prompts) == 2
    assert len(_tagged(project)) == 2
    assert all(len(_rows(project, folder)) == 1 for folder in _tagged(project))
    assert len([p for p in (project / _DATA).iterdir() if p.is_file()]) == 1  # 聞かなかった 1 件は直置きのまま


def test_limit_zero_asks_nothing_and_writes_no_tag(project, monkeypatch):
    _loose(project, 2)
    code, payload = _patrol(project, fake := _Fake(), monkeypatch, "--limit", "0")
    assert code == 0, payload
    assert (fake.prompts, _tagged(project), payload["tag"]["outcome"]) == ([], [], "limit_zero")


def test_a_folder_without_values_from_this_run_waits_once_the_limit_runs_out(project, monkeypatch):
    (project / _DATA / _FOLDER).mkdir()
    (project / _DATA / _FOLDER / "メモ.md").write_text("# メモ\n", encoding="utf-8")
    _loose(project, 1)
    code, payload = _patrol(project, fake := _Fake(), monkeypatch, "--limit", "1")
    assert code == 0, payload
    assert len(fake.prompts) == 1
    assert _FOLDER not in _tagged(project) and len(_tagged(project)) == 1


# ---------------------------------------------------------------------------
# 現象 2: 中身が変わらない TAG.md は、tagged_run_id だけのために書き直さない
# ---------------------------------------------------------------------------


def _seed_folder(project: Path) -> Path:
    (project / _DATA / _FOLDER).mkdir()
    (project / _DATA / _FOLDER / "メモ.md").write_text("# メモ\n山田: 伸びている。\n", encoding="utf-8")
    return project / _DATA / _FOLDER / "TAG.md"


@pytest.mark.parametrize("target", ["file", "folder"])
def test_ac4_ac5_a_failing_folder_keeps_its_tag_untouched(project, monkeypatch, target):
    tag = _seed_folder(project)
    code, _payload = _patrol(project, _Failing(target), monkeypatch)
    assert code == 1
    first, stamp = tag.read_bytes(), tag.stat().st_mtime_ns
    first_run = _tag(project, _FOLDER)["tagged_run_id"]

    code, payload = _patrol(project, _Failing(target), monkeypatch)
    assert code == 1
    assert (tag.read_bytes(), tag.stat().st_mtime_ns) == (first, stamp)
    assert _tag(project, _FOLDER)["tagged_run_id"] == first_run
    assert payload["tag"]["written"] == 0
    settled = [e["payload"]["outcome"] for e in _events(project) if e["event"] == "data_folder_tagged"]
    assert settled == ["unchanged"]


def test_ac6_a_folder_that_failed_is_rewritten_once_the_llm_answers(project, monkeypatch):
    _seed_folder(project)
    _patrol(project, _Failing("file"), monkeypatch)
    failed_run = _tag(project, _FOLDER)["tagged_run_id"]

    code, payload = _patrol(project, _Fake(), monkeypatch)
    assert code == 0, payload
    run_id = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1].name
    assert _tag(project, _FOLDER)["tagged_run_id"] == run_id != failed_run
    assert _tag(project, _FOLDER)["summary"] == f"{_FOLDER} の概要"
    assert len(_rows(project, _FOLDER)) == 1


# ---------------------------------------------------------------------------
# 現象 3: 手動の整備の冒頭の文に、失敗した件数を出す
# ---------------------------------------------------------------------------


def _headline(tag: dict) -> str:
    console = Console(record=True, width=400)
    data_report._print_tag(tag, console, Console(record=True, width=400))
    return console.export_text().splitlines()[0]


def _numbers(**numbers: int) -> dict:
    base = {"outcome": "processed", "processed": 2, "written": 2, "failed": 0, "remaining": 0, "reused": 0}
    return base | {"budget": None, "results": [], "excerpt_failed": [], "unsupported": []} | numbers | {
        f"basis_{key}": 0 for key in data_report.data_tag.BASIS
    }  # fmt: skip


def test_ac9_the_headline_counts_failures(project, monkeypatch):
    _seed_folder(project)
    monkeypatch.setattr(data_tags, "resolve", _Failing("file").resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data"])
    assert result.exit_code == 1
    assert next(line for line in result.output.splitlines() if line.startswith("データのタグ")) == (
        "データのタグを整備できませんでした: LLM に 1 回聞き、すべて失敗しました"
        "（TAG.md を 1 件書きました。残り 1 件）。"
    )


@pytest.mark.parametrize(
    ("numbers", "headline"),
    [
        ({}, "データのタグを整備しました: LLM に 2 回聞き、TAG.md を 2 件書きました（残り 0 件）。"),
        (
            {"failed": 1, "written": 1, "remaining": 1},
            "データのタグを整備しましたが、1 件は失敗しました: LLM に 2 回聞き、"
            "TAG.md を 1 件書きました（残り 1 件）。",
        ),
        (
            {"failed": 2, "written": 0, "remaining": 1},
            "データのタグを整備できませんでした: LLM に 2 回聞き、すべて失敗しました"
            "（TAG.md を 0 件書きました。残り 1 件）。",
        ),
    ],
)
def test_ac9_headlines(numbers, headline):
    assert _headline(_numbers(**numbers)) == headline
