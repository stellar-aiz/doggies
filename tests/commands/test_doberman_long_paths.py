"""プロジェクトのパスが長いときの書き込み（#3255、PR #3279 の UAT の発見 1）。

Windows の通常のパスは、フルパスが 260 文字（終端を含む）までしか開けない。置き換えの一時ファイルを元の名前に
接尾辞を足して作っていたので、元のファイルは読めるのに、置き換えだけが ``FileNotFoundError``（winerror 3）で
失敗していた。一時ファイルを短い名前にしたので、書き込み先が上限に収まれば置き換えも通る。書き込み先そのものが
上限を超えるものは、LLM を呼ぶ前に「扱えない」（``path_too_long``）にする。

実 LLM は呼ばない（偽の backend）。上限の境目は Windows だけで意味があるので、境目のテストは Windows 以外では skip。
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.commands import pinned_files
from doggies.cli import cli
from doggies.commands.doberman import data_tags, minutes_bury, minutes_tags, records, tags, work_tags
from doggies.commands.session_lock import pinned_directory
from doggies.domain.common.ports import TurnResult
from doggies.paths import long_path
from doggies.services import confinement
from doggies.utils.object_id import new_id

windows_only = pytest.mark.skipif(os.name != "nt", reason="フルパスの長さの上限は Windows だけのもの")
_SALES = "20261101_社内資料/売上実績.csv"


@pytest.fixture(autouse=True)
def _this_month(monkeypatch):
    """作業の日付を当月にし、移動の段（#3308）で作業が動かないようにする。"""
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 16))


def _deep(base: Path, length: int, tail: str) -> Path:
    """``base`` の下の、``<作る1段>/<tail>`` のフルパスがちょうど ``length`` 文字になるフォルダ（1 段）。"""
    pad = length - len(os.path.abspath(base / "p" / tail))
    assert pad >= 0, "一時フォルダが深すぎてテストできない"
    return base / ("p" + "x" * pad)


@pytest.mark.parametrize("length", [240, 250, 259])
def test_replace_file_works_when_the_target_path_is_near_the_limit(tmp_path, length):
    name = f"{'a' * 64}.md"
    directory = _deep(tmp_path, length, name)
    directory.mkdir()
    (directory / name).write_bytes(b"old\n")
    assert len(os.path.abspath(directory / name)) == length and records.fits(directory, name)
    with pinned_directory(directory.parent, Path(directory.name)) as (pinned, dir_fd):
        pinned_files.replace_file(pinned, dir_fd, name, b"new\n")
    assert (directory / name).read_bytes() == b"new\n"
    assert sorted(path.name for path in directory.iterdir()) == [name]  # 一時ファイルは残らない


def test_temporary_names_are_short_and_hidden():
    name = pinned_files.temporary_name()
    assert len(name) == 13 and name.startswith(".") and name.endswith(".tmp")
    pinned_files.check_temporary(name)
    with pytest.raises(records.JournalError):
        pinned_files.check_temporary(f"{'a' * 64}.md.{'0' * 32}.tmp")  # 以前の長い一時ファイルの名前は通さない


@windows_only
def test_fits_counts_the_temporary_file_for_short_names(tmp_path):
    directory = _deep(tmp_path, 240, "")
    assert records.fits(directory, "a" * 18) and not records.fits(directory, "a" * 19)  # 240 + 1 + 18 = 259
    # 短い名前（TAG.md）は、一時ファイル（13 文字）のほうが長いので、そちらで決まる
    deeper = _deep(tmp_path, 246, "")
    assert len(os.path.abspath(deeper / "TAG.md")) == 253 and not records.fits(deeper, "TAG.md")
    assert records.fits(_deep(tmp_path, 245, ""), "TAG.md")


class _Fake:
    """聞かれた項目（話題）だけに値を返す偽の backend。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        return TurnResult(text="", session_id="s", structured_output={"topics": ["売上"]})


def _patrol(project: Path, fake: _Fake, monkeypatch, target: str, *args: str) -> tuple[int, dict, str]:
    for module in (data_tags, work_tags):
        monkeypatch.setattr(module, "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", target, *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, (lines[-1]["payload"] if lines else {}), result.output


def _data_project(base: Path, tag_length: int, monkeypatch) -> Path:
    """データのフォルダの ``TAG.md`` のフルパスが ``tag_length`` 文字になるプロジェクト（データ 1 件、#3501）。"""
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = _SALES.rsplit("/", 1)[0]
    project = _deep(base, tag_length, os.path.join("2_Data", folder, "TAG.md"))
    sales = Path(long_path(project / "2_Data" / _SALES))  # 長いパスを有効にしていない PC でも作れる綴り
    sales.parent.mkdir(parents=True)
    sales.write_text("月,売上\n2026-10,120\n", encoding="utf-8")
    return project


@pytest.mark.parametrize("length", [233, 245, 252])
def test_a_data_tag_is_written_and_filled_at_a_long_path(tmp_path, monkeypatch, length):
    """UAT の発見 1（#3255）: フルパスの長い場所の書き足しが失敗していた。フォルダのタグも新しく書け、書き足せる。"""
    project = _data_project(tmp_path, length, monkeypatch)
    code, _, _ = _patrol(project, _Fake(), monkeypatch, "data", "--json")
    assert code == 0
    tag = project / "2_Data" / _SALES.rsplit("/", 1)[0] / "TAG.md"
    assert len(os.path.abspath(tag)) == length and tag.read_text(encoding="utf-8").startswith('---\nid: "data_')
    tag.write_text(
        "---\nname: 社内資料\ndate: 2026-11-01\ntopics: [社内]\n---\n", encoding="utf-8"
    )  # ID だけ欠けたタグ
    code, _, _ = _patrol(project, fake := _Fake(), monkeypatch, "data", "--json")
    assert code == 0 and fake.prompts == []
    written = tag.read_text(encoding="utf-8")
    assert written.startswith('---\nid: "data_') and written.endswith(
        '"\nname: "社内資料"\ndate: "2026-11-01"\ntopics: ["社内"]\n---\n'
    )
    assert sorted(path.name for path in tag.parent.iterdir()) == ["TAG.md", "売上実績.csv"]


@windows_only
def test_a_data_tag_that_cannot_be_written_is_unreadable_before_calling_the_llm(tmp_path, monkeypatch):
    project = _data_project(tmp_path, 262, monkeypatch)
    code, _, human = _patrol(project, fake := _Fake(), monkeypatch, "data")
    assert code == 0 and fake.prompts == [] and not list((project / "2_Data").rglob("TAG.md"))
    assert "パスが長すぎます" in human
    code, payload, _ = _patrol(project, _Fake(), monkeypatch, "data", "--json")
    folder = "2_Data/" + _SALES.rsplit("/", 1)[0] + "/"
    assert payload["tag"]["unreadable_items"] == [{"path": folder, "reason": records.PATH_TOO_LONG}]


@windows_only
@pytest.mark.parametrize("length", [253, 260])
def test_a_tag_md_that_cannot_be_replaced_is_unreadable_before_calling_the_llm(tmp_path, monkeypatch, length):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    project = tmp_path / "p"
    stem = os.path.abspath(project / "3_Work" / "20261101_0900_" / "TAG.md")
    work = "20261101_0900_" + "x" * (length - len(stem))
    folder = Path(long_path(project / "3_Work" / work))
    folder.mkdir(parents=True)
    (folder / "a.md").write_text("# a\n", encoding="utf-8")
    found = work_tags.scan(project)
    assert found.units == [] and found.unreadable == [{"path": f"3_Work/{work}/", "reason": records.PATH_TOO_LONG}]
    assert not work_tags.needs_llm(project, 20)


@windows_only
def test_minutes_with_a_short_name_in_a_deep_folder_are_unreadable(tmp_path):
    project = _deep(tmp_path, 247 - len(os.sep + "1_Communication" + os.sep + "Minutes"), "")
    folder = project / "1_Communication" / "Minutes"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text("# a\n", encoding="utf-8")
    found = minutes_tags.scan(project)
    assert found.units == []
    assert found.unreadable == [{"path": "1_Communication/Minutes/a.md", "reason": records.PATH_TOO_LONG}]


# TAG.md は名前（6 文字）が一時ファイル（13 文字）より短いので、置き換えられるのはフルパス 252 文字まで。
@pytest.mark.parametrize("length", [240, 246, 252])
def test_a_work_tag_is_filled_at_a_long_path(tmp_path, monkeypatch, length):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    project = tmp_path / "p"
    stem = os.path.abspath(project / "3_Work" / "20261101_0900_" / "TAG.md")
    work = "20261101_0900_" + "x" * (length - len(stem))
    folder = project / "3_Work" / work
    folder.mkdir(parents=True)
    (folder / "a.md").write_bytes(b"# a\n")
    (folder / "TAG.md").write_bytes(f"---\nid: {new_id('work')}\n---\n".encode())
    assert len(os.path.abspath(folder / "TAG.md")) == length
    code, _, _ = _patrol(project, fake := _Fake(), monkeypatch, "work")
    assert code == 0 and len(fake.prompts) == 1
    assert (folder / "TAG.md").read_text(encoding="utf-8").endswith('\ntopics: ["売上"]\n---\n')  # 空のキーだけを埋める
    assert sorted(path.name for path in folder.iterdir()) == ["TAG.md", "a.md"]


def test_path_too_long_explanation_has_no_inner_parentheses():
    """#3281 の UAT: 説明を「（…）」で囲んで出すので、説明の中に括弧を置かない（#3257 と同じ形）。"""
    assert "（" not in tags.why(records.PATH_TOO_LONG) and "（" not in tags.why("compose_failed")
    assert "パスが長すぎます" in tags.why(records.PATH_TOO_LONG)


def test_legacy_temporary_files_left_behind_are_not_scanned(tmp_path, monkeypatch):
    """#3281 の UAT: 以前の形の一時ファイル（<名前>.<32 桁>.tmp）が残っていても、データ・作業・議事録に数えない。"""
    from doggies.commands.doberman import data_scan

    legacy = "0123456789abcdef" * 2
    (tmp_path / "2_Data").mkdir()
    (tmp_path / "2_Data" / "売上.csv").write_text("a\n", encoding="utf-8")
    (tmp_path / "2_Data" / f"INDEX.md.{legacy}.tmp").write_text("# 目次\n", encoding="utf-8")
    (tmp_path / "2_Data" / ".0123abcd.tmp").write_text("x", encoding="utf-8")
    assert [file.path for file in data_scan.scan(tmp_path).loose] == ["売上.csv"]
    work = "20261101_0900_市場調査"
    folder = tmp_path / "3_Work" / work
    folder.mkdir(parents=True)
    (folder / "a.md").write_bytes(b"# a\n")
    (folder / f"TAG.md.{legacy}.tmp").write_text("---\nsummary: s\n---\n", encoding="utf-8")
    assert [unit.location for unit in work_tags.scan(tmp_path).units] == [f"3_Work/{work}/"]
    minutes = tmp_path / "1_Communication" / "Minutes"
    minutes.mkdir(parents=True)
    (minutes / "20261101_0900_定例.md").write_text("# 定例\n", encoding="utf-8")
    (minutes / f"20261101_0900_定例.md.{legacy}.tmp").write_text("# 定例\n", encoding="utf-8")
    found = minutes_tags.scan(tmp_path)
    assert [unit.location for unit in found.units] == ["1_Communication/Minutes/20261101_0900_定例.md"]
    assert found.unreadable == []
    assert not records.is_temporary("売上.csv") and records.is_temporary(f"data-hashes.json.{legacy}.tmp")
