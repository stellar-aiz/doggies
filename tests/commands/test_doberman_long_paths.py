"""プロジェクトのパスが長いときの書き込み（#3255、PR #3279 の UAT の発見 1）。

Windows の通常のパスは、フルパスが 260 文字（終端を含む）までしか開けない。置き換えの一時ファイルを元の名前に
接尾辞を足して作っていたので、元のファイルは読めるのに、置き換えだけが ``FileNotFoundError``（winerror 3）で
失敗していた。一時ファイルを短い名前にしたので、書き込み先が上限に収まれば置き換えも通る。書き込み先そのものが
上限を超えるものは、LLM を呼ぶ前に「扱えない」（``path_too_long``）にする。

実 LLM は呼ばない（偽の backend）。上限の境目は Windows だけで意味があるので、境目のテストは Windows 以外では skip。
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
import yaml

from doggies.commands.doberman import minutes_bury, minutes_tags, records, work_tags
from doggies.commands.doberman.chat_lock import pinned_directory
from doggies.services import confinement
from tests.commands.test_doberman_patrol_data_definitions import _Fake, _define, _patrol, _sniff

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
        records.replace_file(pinned, dir_fd, name, b"new\n")
    assert (directory / name).read_bytes() == b"new\n"
    assert sorted(path.name for path in directory.iterdir()) == [name]  # 一時ファイルは残らない


def test_temporary_names_are_short_and_hidden():
    name = records._temporary_name()
    assert len(name) == 13 and name.startswith(".") and name.endswith(".tmp")
    records._temporary(name)
    with pytest.raises(records.JournalError):
        records._temporary(f"{'a' * 64}.md.{'0' * 32}.tmp")  # 以前の長い一時ファイルの名前は通さない


@windows_only
def test_fits_counts_the_temporary_file_for_short_names(tmp_path):
    directory = _deep(tmp_path, 240, "")
    assert records.fits(directory, "a" * 18) and not records.fits(directory, "a" * 19)  # 240 + 1 + 18 = 259
    # 短い名前（TAG.md）は、一時ファイル（13 文字）のほうが長いので、そちらで決まる
    deeper = _deep(tmp_path, 246, "")
    assert len(os.path.abspath(deeper / "TAG.md")) == 253 and not records.fits(deeper, "TAG.md")
    assert records.fits(_deep(tmp_path, 245, ""), "TAG.md")


def _data_project(base: Path, tag_length: int, monkeypatch) -> Path:
    """データのフォルダの ``TAG.md`` のフルパスが ``tag_length`` 文字になるプロジェクト（データ 1 件、#3501）。"""
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    folder = _SALES.rsplit("/", 1)[0]
    project = _deep(base, tag_length, os.path.join("2_Data", folder, "TAG.md"))
    (project / "2_Data" / _SALES).parent.mkdir(parents=True)
    (project / "2_Data" / _SALES).write_text("月,売上\n2026-10,120\n", encoding="utf-8")
    return project


@pytest.mark.parametrize("length", [233, 245, 259])
def test_project_fields_are_added_to_a_data_tag_with_a_long_project_path(tmp_path, monkeypatch, length):
    """UAT の発見 1（#3255）: フルパスの長い場所の書き足しが失敗していた。フォルダのタグでも同じに書ける。"""
    project = _data_project(tmp_path, length, monkeypatch)
    code, _, _ = _patrol(project, _Fake(), monkeypatch, "--json")
    assert code == 0
    tag = project / "2_Data" / _SALES.rsplit("/", 1)[0] / "TAG.md"
    assert len(os.path.abspath(tag)) == length and tag.is_file()
    _define(project)
    code, _, _ = _patrol(project, fake := _Fake(), monkeypatch, "--json")
    assert code == 0 and len(fake.prompts) == 1
    assert yaml.safe_load(tag.read_text(encoding="utf-8").split("---\n")[1])["project_fields"] == {
        "secrecy": "社外秘",
        "periods": ["2026-10"],
    }


@windows_only
def test_a_data_tag_that_cannot_be_written_is_unsupported_before_calling_the_llm(tmp_path, monkeypatch):
    project = _data_project(tmp_path, 262, monkeypatch)
    status = _sniff(project)
    assert status["unsupported"] == 1
    code, payload, human = _patrol(project, fake := _Fake(), monkeypatch)
    assert code == 0 and fake.prompts == [] and not list((project / "2_Data").rglob("TAG.md"))
    assert "パスが長すぎます" in human
    code, payload, _ = _patrol(project, _Fake(), monkeypatch, "--json")
    folder = _SALES.rsplit("/", 1)[0] + "/"
    assert payload["tag"]["unsupported"] == [{"path": folder, "reason": records.PATH_TOO_LONG}]


@windows_only
def test_a_tag_md_that_cannot_be_replaced_is_unsupported_before_calling_the_llm(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    work = "20261101_0900_" + "長" * 4
    project = _deep(tmp_path, 247, os.path.join("3_Work", work))
    (project / "3_Work" / work).mkdir(parents=True)
    (project / "3_Work" / work / "a.md").write_text("# a\n", encoding="utf-8")
    found = work_tags.scan(project)
    assert [(t.name, t.state, t.path_problem) for t in found.works] == [(work, "unsupported", records.PATH_TOO_LONG)]
    assert found.unsupported == [{"path": work, "reason": records.PATH_TOO_LONG}]
    assert not work_tags.needs_llm(project, 20)


@windows_only
def test_minutes_with_a_short_name_in_a_deep_folder_are_unsupported(tmp_path):
    project = _deep(tmp_path, 247 - len(os.sep + "1_Communication" + os.sep + "Minutes"), "")
    folder = project / "1_Communication" / "Minutes"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text("# a\n", encoding="utf-8")
    targets, _, unsupported = minutes_tags.scan(project)
    assert targets == [] and unsupported == [{"path": "a.md", "reason": records.PATH_TOO_LONG}]


# 作業の整備定義（#3255 の PR-2）。TAG.md への project_fields の書き足しも、短い一時ファイルの置き換えを通る。
_WORK = "20261101_0900_市場調査"
_WORK_FIELDS = """\
  - name: owner
    label: 担当者
    type: text
    description: 作業の担当者
"""


class _WorkFake(_Fake):
    def resolve(self, spec, *, ctx, backend_name):
        self.schemas.append(ctx.output_schema())
        return self

    async def turn(self, prompt: str):
        from doggies.domain.common.ports import TurnResult

        self.prompts.append(prompt)
        keys = prompt.rsplit("返す項目: ", 1)[1].strip().split(", ")
        answers = {"summary": "概要", "status": "進行中", "continues": "", "owner": "山田"}
        return TurnResult(text="", session_id="sess", structured_output={key: answers[key] for key in keys})


def _work_project(base: Path, tag_length: int, monkeypatch) -> tuple[Path, str]:
    """Husky が書いた TAG.md（3 項目）のフルパスが ``tag_length`` 文字になるプロジェクトと作業名、作業の整備定義。

    長さは作業名で稼ぐ（プロジェクトを深くすると、``.doggies/`` の下のフォルダが作れなくなる）。
    """
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    project = base / "p"
    stem = os.path.abspath(project / "3_Work" / "20261101_0900_" / "TAG.md")
    work = "20261101_0900_" + "x" * (tag_length - len(stem))
    folder = project / "3_Work" / work
    folder.mkdir(parents=True)
    (folder / "a.md").write_bytes(b"# a\n")
    (folder / "TAG.md").write_bytes("---\nsummary: 調査\nstatus: 進行中\n---\n".encode())
    definition = project / ".doggies/doberman/definitions/work.md"
    definition.parent.mkdir(parents=True)
    definition.write_text(f"---\nfields:\n{_WORK_FIELDS}---\n", encoding="utf-8")
    return project, work


def _patrol_work(project: Path, fake: _Fake, monkeypatch) -> tuple[int, str]:
    from click.testing import CliRunner

    from doggies.cli import cli

    monkeypatch.setattr(work_tags, "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "work"])
    return result.exit_code, result.output


# TAG.md は名前（6 文字）が一時ファイル（13 文字）より短いので、置き換えられるのはフルパス 252 文字まで。
@pytest.mark.parametrize("length", [240, 246, 252])
def test_project_fields_are_added_to_a_tag_md_with_a_long_path(tmp_path, monkeypatch, length):
    project, work = _work_project(tmp_path, length, monkeypatch)
    tag = project / "3_Work" / work / "TAG.md"
    assert len(os.path.abspath(tag)) == length
    code, _ = _patrol_work(project, fake := _WorkFake(), monkeypatch)
    assert code == 0 and len(fake.prompts) == 1
    assert tag.read_text(encoding="utf-8").endswith("project_fields:\n  owner: 山田\n---\n")
    assert sorted(path.name for path in tag.parent.iterdir()) == ["TAG.md", "a.md"]


@windows_only
def test_a_tag_md_whose_replacement_does_not_fit_is_unsupported_even_with_a_definition(tmp_path, monkeypatch):
    project, work = _work_project(tmp_path, 253, monkeypatch)
    before = (project / "3_Work" / work / "TAG.md").read_bytes()
    code, human = _patrol_work(project, fake := _WorkFake(), monkeypatch)
    assert code == 0 and fake.prompts == []
    assert (project / "3_Work" / work / "TAG.md").read_bytes() == before
    assert f"- TAG.md を扱えない作業: {work}（TAG.md を書く場所のパスが長すぎます。" in human


@pytest.mark.parametrize(
    ("module", "reason"),
    [("data_tags", records.PATH_TOO_LONG), ("work_tags", records.PATH_TOO_LONG)],
)
def test_path_too_long_explanations_have_no_inner_parentheses(module, reason):
    """#3281 の UAT: 説明を「（…）」で囲んで出すので、説明の中に括弧を置かない（#3257 と同じ形）。"""
    from doggies.commands.doberman import data_tags, patrol

    text = {"data_tags": data_tags._why, "work_tags": work_tags._why}[module](reason)
    assert "パスが長すぎます" in text and "（" not in text and "）" not in text
    assert "（" not in patrol._TAG_REASONS[records.PATH_TOO_LONG]


def test_legacy_temporary_files_left_behind_are_not_scanned(tmp_path, monkeypatch):
    """#3281 の UAT: 以前の形の一時ファイル（<名前>.<32 桁>.tmp）が残っていても、データ・作業・議事録に数えない。"""
    from doggies.commands.doberman import data_scan

    legacy = "0123456789abcdef" * 2
    (tmp_path / "2_Data").mkdir()
    (tmp_path / "2_Data" / "売上.csv").write_text("a\n", encoding="utf-8")
    (tmp_path / "2_Data" / f"INDEX.md.{legacy}.tmp").write_text("# 目次\n", encoding="utf-8")
    (tmp_path / "2_Data" / ".0123abcd.tmp").write_text("x", encoding="utf-8")
    assert [file.path for file in data_scan.scan(tmp_path).loose] == ["売上.csv"]
    folder = tmp_path / "3_Work" / _WORK
    folder.mkdir(parents=True)
    (folder / "a.md").write_bytes(b"# a\n")
    (folder / f"TAG.md.{legacy}.tmp").write_text("---\nsummary: s\n---\n", encoding="utf-8")
    assert [work.entries for work in work_tags.scan(tmp_path).works] == [(("a.md", 4),)]
    minutes = tmp_path / "1_Communication" / "Minutes"
    minutes.mkdir(parents=True)
    (minutes / "20261101_0900_定例.md").write_text("# 定例\n", encoding="utf-8")
    (minutes / f"20261101_0900_定例.md.{legacy}.tmp").write_text("# 定例\n", encoding="utf-8")
    targets, _, unsupported = minutes_tags.scan(tmp_path)
    assert [target.rel for target in targets] == ["20261101_0900_定例.md"] and unsupported == []
    assert not records.is_temporary("売上.csv") and records.is_temporary(f"data-hashes.json.{legacy}.tmp")
