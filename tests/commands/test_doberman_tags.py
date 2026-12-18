"""タグと 4 つの目次を ID で扱う整備（Issue #90）。

LLM は偽物に差し替え、``patrol --target … --json`` を confined の子として（再実行せずに）動かす。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import data_tags, doctor, minutes_tags, work_tags
from doggies.domain.common.index import index_rows
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.common.ports import TurnResult
from doggies.domain.common.tags import read_tag
from doggies.services import confinement
from doggies.utils.object_id import new_id

_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
_ROUTINE = Path("3_Work/Routine")


class _Fake:
    """``返す項目`` の項目だけを返す LLM。``answers`` で項目の値を変えられる。"""

    def __init__(self, answers: dict | None = None) -> None:
        self.prompts: list[str] = []
        self.answers: dict[str, Any] = {"participants": ["田中"], "topics": ["価格"]} | (answers or {})

    def resolve(self, spec, *, ctx, backend_name):  # noqa: ANN001, ANN201
        return self

    async def __aenter__(self):  # noqa: ANN204
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        keys = re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]
        output = {key: self.answers[key] for key in keys} | self.answers.get("_extra", {})
        return TurnResult(text="", session_id="s", structured_output=output)


@pytest.fixture(autouse=True)
def _confined(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")


def _patrol(project: Path, monkeypatch, target: str, fake: _Fake | None = None, verb: str = "tag") -> dict:  # noqa: ANN001
    fake = fake or _Fake()
    for module in (minutes_tags, work_tags, data_tags):
        monkeypatch.setattr(module, "resolve", fake.resolve)
    result = CliRunner().invoke(cli, ["doberman", verb, str(project), "--target", target, "--json"])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return lines[-1]["payload"] | {"exit_code": result.exit_code}


def _index(project: Path, target: str) -> list[str]:
    text = (project / ".doggies/index" / target / "ALL_INDEX.md").read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.startswith("- ")]


def _rows(project: Path, target: str) -> list[tuple[str, dict]]:
    """目次の行を共有の読み方（``index_rows``）で。形の合わない行は無いこと。"""
    text = (project / ".doggies/index" / target / "ALL_INDEX.md").read_text(encoding="utf-8")
    rows, skipped = index_rows(text, bundled_object_types(), target)
    assert skipped == 0
    return rows


def _events(project: Path, name: str) -> list[dict]:
    found = []
    for path in sorted((project / ".doggies").rglob("events.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("event") == name:
                found.append(record)
    return found


def _id(path: Path, type_name: str = "work") -> str:
    tag = read_tag(path.read_bytes(), bundled_object_types(), type_name)
    assert tag.id, (path, tag)
    return tag.id


def _work(project: Path, name: str, tag: str | None = None) -> Path:
    folder = project / _WORK / name
    (folder / "v1").mkdir(parents=True)
    (folder / "v1" / "memo.md").write_text("# 価格の検討\n", encoding="utf-8")
    if tag is not None:
        (folder / "TAG.md").write_text(tag, encoding="utf-8")
    return folder


# ---------------------------------------------------------------------------
# AC-1・AC-2: 3 つの Property のタグと、ID と場所を持つ行
# ---------------------------------------------------------------------------


def test_minutes_get_a_new_tag_and_a_row_with_id_and_place(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261201_1030_定例.md").write_text("# 定例会議\n本文\n", encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "minutes")
    assert payload["exit_code"] == 0 and payload["tag"]["written"] == 1
    text = (tmp_path / _MINUTES / "20261201_1030_定例.md").read_text(encoding="utf-8")
    tag_id = _id(tmp_path / _MINUTES / "20261201_1030_定例.md", "minutes")
    assert text == (
        f'---\nid: "{tag_id}"\ntitle: "定例会議"\ndate: "2026-12-01T10:30"\nparticipants: ["田中"]\n'
        'topics: ["価格"]\n---\n# 定例会議\n本文\n'
    )
    [row] = _index(tmp_path, "minutes")
    assert row == (
        f'- {{"id": "{tag_id}", "path": "1_Communication/Minutes/20261201_1030_定例.md", "title": "定例会議", '
        '"date": "2026-12-01T10:30", "participants": ["田中"], "topics": ["価格"]}'
    )
    again = _patrol(tmp_path, monkeypatch, "minutes")
    assert again["tag"]["outcome"] == "nothing_to_do" and again["index"]["outcome"] == "unchanged"


def test_the_common_columns_are_in_the_same_order_in_every_index(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261201_定例.md").write_text("# 定例\n", encoding="utf-8")
    _work(tmp_path, "20261202_1000_調査")
    (tmp_path / _DATA / "20261203_受領").mkdir(parents=True)
    (tmp_path / _DATA / "20261203_受領" / "a.csv").write_text("x\n", encoding="utf-8")
    for target in ("minutes", "work", "data"):
        _patrol(tmp_path, monkeypatch, target)
    for target in ("minutes", "work", "data"):
        [row] = _index(tmp_path, target)
        names = list(json.loads(row.removeprefix("- ")))
        common = [name for name in names if name in ("id", "path", "date", "topics")]
        assert common == ["id", "path", "date", "topics"], (target, row)


# ---------------------------------------------------------------------------
# AC-3・AC-4・AC-5: 動かす・写す
# ---------------------------------------------------------------------------


def test_a_moved_work_keeps_its_id_and_the_link_to_it(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_前")
    _patrol(tmp_path, monkeypatch, "work")
    before = _id(tmp_path / _WORK / "20261201_1000_前" / "TAG.md")
    _work(tmp_path, "20261202_1000_後", f'---\nid: "{new_id("work")}"\nprevious_work: "{before}"\n---\n')
    _patrol(tmp_path, monkeypatch, "work")
    shutil.move(tmp_path / _WORK / "20261201_1000_前", tmp_path / _WORK / "20261201_1000_改名")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert _id(tmp_path / _WORK / "20261201_1000_改名" / "TAG.md") == before
    rows = _rows(tmp_path, "work")
    assert ("3_Work/20261201_1000_改名", before) in [(path, values["id"]) for path, values in rows]
    assert any(values.get("previous_work") == before for _, values in rows)
    assert payload["index"]["broken_links"] == []


def test_a_copied_work_gets_a_new_id_and_the_original_keeps_it(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_元")
    _patrol(tmp_path, monkeypatch, "work")
    original = _id(tmp_path / _WORK / "20261201_1000_元" / "TAG.md")
    shutil.copytree(tmp_path / _WORK / "20261201_1000_元", tmp_path / _WORK / "20261201_1000_写し")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert _id(tmp_path / _WORK / "20261201_1000_元" / "TAG.md") == original
    copied = _id(tmp_path / _WORK / "20261201_1000_写し" / "TAG.md")
    assert copied != original and copied.startswith("work_")
    [event] = _events(tmp_path, "work_tag_id_reissued")
    assert event["payload"]["old_id"] == original and event["payload"]["new_id"] == copied
    assert payload["index"]["reissued"] == [
        {"path": "3_Work/20261201_1000_写し/", "old_id": original, "new_id": copied}
    ]
    assert "reissued" not in payload["tag"]
    assert len(_index(tmp_path, "work")) == 2
    # 付け直しは目次の段の中で、目次を書く前に済んでいる
    [run] = [
        path for path in (tmp_path / ".doggies").rglob("events.jsonl") if "work_tag_id_reissued" in path.read_text()
    ]
    names = [json.loads(line)["event"] for line in run.read_text(encoding="utf-8").splitlines()]
    assert names.index("work_tag_id_reissued") < names.index("work_index_written")


@pytest.mark.parametrize("target", ["minutes", "work", "data"])
def test_the_index_step_alone_does_not_reissue(tmp_path: Path, monkeypatch, target: str) -> None:
    """``bury`` だけの実行（タグの段を行わない）は、決められる複製があってもタグを書き換えない。"""
    if target == "minutes":
        (tmp_path / _MINUTES).mkdir(parents=True)
        (tmp_path / _MINUTES / "20261201_1000_元.md").write_text("# 元\n", encoding="utf-8")
        _patrol(tmp_path, monkeypatch, target)
        shutil.copy(tmp_path / _MINUTES / "20261201_1000_元.md", tmp_path / _MINUTES / "20261201_1000_写し.md")
        files = sorted((tmp_path / _MINUTES).glob("*.md"))
    else:
        root = tmp_path / (_WORK if target == "work" else _DATA)
        (root / "20261201_1000_元").mkdir(parents=True)
        (root / "20261201_1000_元" / "memo.md").write_text("# 価格\n", encoding="utf-8")
        _patrol(tmp_path, monkeypatch, target)
        shutil.copytree(root / "20261201_1000_元", root / "20261201_1000_写し")
        files = sorted(root.rglob("TAG.md"))
    before = {path: path.read_bytes() for path in files}
    payload = _patrol(tmp_path, monkeypatch, target, verb="bury")
    assert {path: path.read_bytes() for path in files} == before
    assert "tag" not in payload
    assert not _events(tmp_path, f"{'data_folders' if target == 'data' else target}_tag_id_reissued")


def test_copy_and_move_together_changes_nothing_and_is_reported(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_元")
    _patrol(tmp_path, monkeypatch, "work")
    original = _id(tmp_path / _WORK / "20261201_1000_元" / "TAG.md")
    shutil.copytree(tmp_path / _WORK / "20261201_1000_元", tmp_path / _WORK / "20261201_1000_写し")
    shutil.move(tmp_path / _WORK / "20261201_1000_元", tmp_path / _WORK / "20261201_1000_移動")
    tags_before = {p: p.read_bytes() for p in (tmp_path / _WORK).rglob("TAG.md")}
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert {p: p.read_bytes() for p in (tmp_path / _WORK).rglob("TAG.md")} == tags_before
    assert payload["index"]["duplicates"] == [
        {"id": original, "paths": ["3_Work/20261201_1000_写し/", "3_Work/20261201_1000_移動/"]}
    ]
    assert _events(tmp_path, "work_tag_id_duplicate")
    # 片方だけを後で動かしても、前回決められなかった ID は決めない（複製を元と認めない）
    shutil.move(tmp_path / _WORK / "20261201_1000_移動", tmp_path / _WORK / "20261201_1000_再移動")
    _patrol(tmp_path, monkeypatch, "work")
    assert _id(tmp_path / _WORK / "20261201_1000_写し" / "TAG.md") == original
    assert _id(tmp_path / _WORK / "20261201_1000_再移動" / "TAG.md") == original


# ---------------------------------------------------------------------------
# AC-6: 話題
# ---------------------------------------------------------------------------


def test_known_topics_are_in_the_prompt_and_spellings_are_aligned(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "a.md").write_text(
        f'---\nid: "{new_id("minutes")}"\ntitle: "a"\ndate: "2026-12-01"\ntopics: ["価格改定"]\n---\n',
        encoding="utf-8",
    )
    (tmp_path / _MINUTES / "b.md").write_text("# b\n", encoding="utf-8")
    fake = _Fake({"topics": ["価格改定 ", "新規"]})
    _patrol(tmp_path, monkeypatch, "minutes", fake)
    [prompt] = fake.prompts
    assert "## すでに使われている話題" in prompt and "- 価格改定" in prompt
    assert 'topics: ["価格改定", "新規"]\n' in (tmp_path / _MINUTES / "b.md").read_text(encoding="utf-8")


# 空の話題も拒む（書けば次の整備でまた聞くことになる）。
@pytest.mark.parametrize("answers", [{"topics": list("abcdef")}, {"topics": []}, {"_extra": {"summary": "x"}}])
def test_answers_out_of_shape_are_rejected(tmp_path: Path, monkeypatch, answers: dict) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "b.md").write_text("# b\n", encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "minutes", _Fake(answers))
    assert payload["exit_code"] == 1
    assert payload["tag"]["results"][0]["reason"] == "invalid_output"
    assert (tmp_path / _MINUTES / "b.md").read_text(encoding="utf-8") == "# b\n"


# ---------------------------------------------------------------------------
# AC-7・AC-8: データはフォルダ単位、管理用の値は .doggies に
# ---------------------------------------------------------------------------


def test_a_data_folder_of_300_files_gets_one_small_tag_and_a_state_file(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / _DATA / "20261201_受領"
    folder.mkdir(parents=True)
    for n in range(300):
        (folder / f"{n:03}.csv").write_text("x\n", encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "data")
    assert payload["exit_code"] == 0
    text = (folder / "TAG.md").read_text(encoding="utf-8")
    keys = re.findall(r"^([a-z_]+):", text, re.MULTILINE)
    assert keys == ["id", "name", "date", "topics"]
    for word in ("rows", "kind", "bundle", "received_from", "summary", "files", "contents"):
        assert word not in text
    tag_id = _id(folder / "TAG.md")
    state = json.loads((tmp_path / ".doggies/doberman/tag-state" / f"{tag_id}.json").read_text(encoding="utf-8"))
    assert state["files"] == 300 and state["type"] == "data" and len(state["fingerprint"]) == 16
    assert state["run_id"]
    # 消えたタグの管理用の値は、読み切れた実行で消す
    shutil.rmtree(folder)
    _patrol(tmp_path, monkeypatch, "data")
    assert not (tmp_path / ".doggies/doberman/tag-state" / f"{tag_id}.json").exists()


# ---------------------------------------------------------------------------
# AC-9: 古い形のタグ
# ---------------------------------------------------------------------------


def test_an_old_tag_is_left_alone_and_reported_and_retagged_once_deleted(tmp_path: Path, monkeypatch) -> None:
    old = "---\nformat: 2\nsummary: 旧い概要\nlisting: lines\n---\n\n- a.csv | 数値データ | 概要 | 本文 | 0123\n"
    folder = tmp_path / _DATA / "20261201_受領"
    folder.mkdir(parents=True)
    (folder / "a.csv").write_text("x\n", encoding="utf-8")
    (folder / "TAG.md").write_text(old, encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "data")
    assert (folder / "TAG.md").read_text(encoding="utf-8") == old
    assert payload["tag"]["mismatched"] == 1
    assert payload["tag"]["mismatched_items"][0]["path"] == "2_Data/20261201_受領/"
    assert "unknown_key" in payload["tag"]["mismatched_items"][0]["reasons"]
    assert _index(tmp_path, "data") == []
    (folder / "TAG.md").unlink()
    _patrol(tmp_path, monkeypatch, "data")
    assert _id(folder / "TAG.md").startswith("data_")


def test_old_eight_key_minutes_stay_byte_for_byte_and_are_reported(tmp_path: Path, monkeypatch) -> None:
    """以前の Shepherd が書いた 8 項目の議事録は整備で 1 バイトも変わらず、形の合わないタグになる（Issue #92 AC-5）。"""
    old = (
        "---\ntitle: 定例\nstarted_at: 2026-12-01T10:30:00+09:00\nduration_minutes: 30\nsource_type: mic\n"
        "participants: [田中]\nagenda: [価格]\nlanguage: ja\nsession_id: 20261201_103000\n---\n# 定例\n本文\n"
    )
    (tmp_path / _MINUTES).mkdir(parents=True)
    path = tmp_path / _MINUTES / "20261201_1030_定例.md"
    path.write_text(old, encoding="utf-8")
    fake = _Fake()
    payload = _patrol(tmp_path, monkeypatch, "minutes", fake)
    assert path.read_text(encoding="utf-8") == old and fake.prompts == []
    [item] = payload["tag"]["mismatched_items"]
    assert "unknown_key" in item["reasons"]
    assert _index(tmp_path, "minutes") == []


@pytest.mark.parametrize(
    ("data", "reason"),
    [(b"# head-less note\n", "no_tag"), (b"---\nid: x\n---\n" + b"a" * (256 * 1024), "too_large")],
)
def test_a_tag_md_without_a_head_or_too_large_is_left_alone(
    tmp_path: Path, monkeypatch, data: bytes, reason: str
) -> None:
    """先頭の塊の無い TAG.md（``work start`` もタグではない物として触らない）と、256 KiB を超える TAG.md は書かない。"""
    tag = _work(tmp_path, "20261201_1000_作業") / "TAG.md"
    tag.write_bytes(data)
    fake = _Fake()
    payload = _patrol(tmp_path, monkeypatch, "work", fake)
    assert tag.read_bytes() == data and fake.prompts == []
    assert payload["tag"]["mismatched_items"][0]["reasons"] == [reason]


# ---------------------------------------------------------------------------
# AC-10: 報告対象は聞かない
# ---------------------------------------------------------------------------


def test_report_to_is_neither_asked_nor_written(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_調査")
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "work", fake)
    assert "返す項目: topics\n" in fake.prompts[0]
    assert "report_to" not in (tmp_path / _WORK / "20261201_1000_調査" / "TAG.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# AC-11・AC-12: 並びと切れた参照
# ---------------------------------------------------------------------------


def test_rows_are_newest_first_and_undated_last_without_a_latest_mark(tmp_path: Path, monkeypatch) -> None:
    """最新の印は持たない。同じ話題の行は日時の新しい順に並び、日時の無い行は最後（同じなら場所の順）。"""
    _work(tmp_path, "20261201_1000_古")
    _work(tmp_path, "20261203_1000_新")
    _work(tmp_path, "20261202_1000_中")
    _work(tmp_path, "日付なしB", f'---\nid: "{new_id("work")}"\ntopics: ["価格"]\n---\n')
    _work(tmp_path, "日付なしA", f'---\nid: "{new_id("work")}"\ntopics: ["価格"]\n---\n')
    _patrol(tmp_path, monkeypatch, "work")
    rows = _rows(tmp_path, "work")
    assert [path for path, _ in rows] == [
        "3_Work/20261203_1000_新",
        "3_Work/20261202_1000_中",
        "3_Work/20261201_1000_古",
        "3_Work/日付なしA",
        "3_Work/日付なしB",
    ]
    assert all(values["topics"] == ["価格"] for _, values in rows)
    assert all("latest" not in line for line in _index(tmp_path, "work"))


def test_a_broken_link_is_listed_and_reported(tmp_path: Path, monkeypatch) -> None:
    gone = new_id("work")
    _work(tmp_path, "20261202_1000_後", f'---\nid: "{new_id("work")}"\nprevious_work: "{gone}"\ntopics: ["前"]\n---\n')
    payload = _patrol(tmp_path, monkeypatch, "work")
    [(_, values)] = _rows(tmp_path, "work")
    assert values["previous_work"] == gone
    assert payload["index"]["broken_links"] == [
        {"path": "3_Work/20261202_1000_後/", "field": "previous_work", "target": gone}
    ]
    [event] = _events(tmp_path, "work_index_link_broken")
    assert event["payload"]["target"] == gone


def test_routines_are_collected_into_their_index_and_used_routines_are_checked(tmp_path: Path, monkeypatch) -> None:
    """ルーチンのタグは書かずに集め、作業の「使ったルーチン」をルーチンの目次の ID と照らす。"""
    known, gone = new_id("routine"), new_id("routine")
    (tmp_path / _ROUTINE / "weekly").mkdir(parents=True)
    (tmp_path / _ROUTINE / "weekly" / "SKILL.md").write_text("# 週次\n", encoding="utf-8")
    routine_tag = f'---\nid: "{known}"\nname: "weekly"\n---\n'
    (tmp_path / _ROUTINE / "weekly" / "TAG.md").write_text(routine_tag, encoding="utf-8")
    (tmp_path / _ROUTINE / "untagged").mkdir(parents=True)
    (tmp_path / _ROUTINE / "untagged" / "SKILL.md").write_text("# 未\n", encoding="utf-8")
    _work(tmp_path, "20261202_1000_使った", f'---\nid: "{new_id("work")}"\nroutine: "{known}"\ntopics: ["a"]\n---\n')
    _work(tmp_path, "20261203_1000_切れた", f'---\nid: "{new_id("work")}"\nroutine: "{gone}"\ntopics: ["a"]\n---\n')
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert (tmp_path / _ROUTINE / "weekly" / "TAG.md").read_text(encoding="utf-8") == routine_tag
    assert not (tmp_path / _ROUTINE / "untagged" / "TAG.md").exists()
    assert _rows(tmp_path, "routine") == [("3_Work/Routine/weekly", {"id": known, "name": "weekly"})]
    assert payload["index"]["routines"]["listed"] == 1 and payload["index"]["routines"]["not_listed"] == 1
    assert payload["index"]["broken_links"] == [
        {"path": "3_Work/20261203_1000_切れた/", "field": "routine", "target": gone}
    ]
    assert not any(path.startswith("3_Work/Routine") for path, _ in _rows(tmp_path, "work"))


def test_a_project_without_routines_gets_no_routine_index(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261202_1000_調査")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert payload["index"]["routines"]["outcome"] == "no_routines"
    assert not (tmp_path / ".doggies/index/routine").exists()


def test_an_old_generated_index_is_rewritten_in_the_new_line_shape(tmp_path: Path, monkeypatch) -> None:
    """生成の印のある古い形の目次（縦棒で区切る行）は作り直され、印の無い目次（人が書いた物）は上書きしない。"""
    _work(tmp_path, "20261202_1000_調査")
    index = tmp_path / ".doggies/index/work/ALL_INDEX.md"
    index.parent.mkdir(parents=True)
    index.write_text("---\ngenerated_by: doggies doberman\n---\n\n- 3_Work/20261202_1000_調査/ | 概要: x\n", "utf-8")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert payload["index"]["outcome"] == "written"
    assert [path for path, _ in _rows(tmp_path, "work")] == ["3_Work/20261202_1000_調査"]
    assert "| 概要" not in index.read_text(encoding="utf-8")
    index.write_text("# 手書きの一覧\n", encoding="utf-8")
    _work(tmp_path, "20261203_1000_追加")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert payload["index"]["outcome"] == "refused_unmarked"
    assert index.read_text(encoding="utf-8") == "# 手書きの一覧\n"


# ---------------------------------------------------------------------------
# AC-13: 案件の整備定義は読まない
# ---------------------------------------------------------------------------


def test_a_project_definition_is_ignored(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".doggies/doberman/definitions").mkdir(parents=True)
    (tmp_path / ".doggies/doberman/definitions/minutes.md").write_text("壊れた定義", encoding="utf-8")
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "a.md").write_text("# a\n", encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "minutes")
    assert payload["exit_code"] == 0 and "definition" not in payload
    assert "project_fields" not in (tmp_path / _MINUTES / "a.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 欠けたタグ・書き足しの規則
# ---------------------------------------------------------------------------


def test_a_tag_missing_only_its_id_gets_one_and_keeps_body_newlines_and_bom(tmp_path: Path, monkeypatch) -> None:
    """ID を足し、先頭の塊を型の定義の順に書き直す（空のキーは書かない）。本文・改行・BOM は変えない。"""
    (tmp_path / _MINUTES).mkdir(parents=True)
    path = tmp_path / _MINUTES / "a.md"
    original = b"\xef\xbb\xbf---\r\ntopics: [x]\r\ntitle: a\r\ndate: 2026-12-01\r\nparticipants: []\r\n---\r\nbody\r\n"
    path.write_bytes(original)
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "minutes", fake)
    new = path.read_bytes()
    assert fake.prompts == []  # 参加者は空でも聞かない（空は「不明」）
    tag_id = _id(path, "minutes")
    head = f'---\r\nid: "{tag_id}"\r\ntitle: "a"\r\ndate: "2026-12-01"\r\ntopics: ["x"]\r\n---\r\n'
    assert new == b"\xef\xbb\xbf" + head.encode() + b"body\r\n"


def test_minutes_with_a_tag_are_asked_only_their_empty_topics(tmp_path: Path, monkeypatch) -> None:
    """参加者を聞くのはタグの無い議事録に初めて付けるときだけ。タグのある議事録は空の話題だけを聞く。"""
    (tmp_path / _MINUTES).mkdir(parents=True)
    path = tmp_path / _MINUTES / "a.md"
    minutes_id = new_id("minutes")
    path.write_text(f'---\nid: "{minutes_id}"\ntitle: "a"\nparticipants: []\ntopics: []\n---\n# a\n', "utf-8")
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "minutes", fake)
    assert len(fake.prompts) == 1 and "返す項目: topics\n" in fake.prompts[0]
    assert path.read_text(encoding="utf-8") == f'---\nid: "{minutes_id}"\ntitle: "a"\ntopics: ["価格"]\n---\n# a\n'


@pytest.mark.parametrize("empty", ["topics: []", 'topics: ""', "topics:"])
def test_empty_topics_written_by_the_maker_are_filled(tmp_path: Path, monkeypatch, empty: str) -> None:
    """``work start``（Issue #91）が空で書いた話題を埋める。値のあるキー（ID・日時）は変えず、空のキーは書かない。"""
    work_id = new_id("work")
    head = f'---\r\nid: "{work_id}"\r\ndate: 2026-12-01T10:00\r\nreport_to: ""\r\n{empty}\r\nroutine: ""\r\n---\r\n'
    tag = _work(tmp_path, "20261201_1000_空の話題") / "TAG.md"
    tag.write_bytes(head.encode())
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "work", fake)
    assert len(fake.prompts) == 1 and "返す項目: topics\n" in fake.prompts[0]
    expected = f'---\r\nid: "{work_id}"\r\ndate: "2026-12-01T10:00"\r\ntopics: ["価格"]\r\n---\r\n'
    assert tag.read_bytes().decode() == expected


def test_dry_run_and_sniff_count_without_writing(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "a.md").write_text("# a\n", encoding="utf-8")
    (tmp_path / _MINUTES / "b.md").write_text("---\nstarted_at: x\n---\n", encoding="utf-8")
    args = ["doberman", "patrol", str(tmp_path), "--target", "minutes", "--dry-run", "--json"]
    result = CliRunner().invoke(cli, args)
    payload = json.loads(result.output.splitlines()[-1])["payload"]
    assert payload["tag"]["incomplete"] == 1 and payload["tag"]["mismatched"] == 1
    assert (tmp_path / _MINUTES / "a.md").read_text(encoding="utf-8") == "# a\n"
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(tmp_path), "--target", "minutes", "--json"])
    counts = json.loads(result.output.splitlines()[-1])["payload"]["sniff"]["minutes"]
    assert counts["incomplete"] == 1 and counts["absent"] == 1 and counts["mismatched"] == 1


# ---------------------------------------------------------------------------
# 憲章 5: 出したイベントはすべて doctor の語彙にある
# ---------------------------------------------------------------------------


def test_every_event_of_the_tag_steps_is_in_the_doctor_vocabulary(tmp_path: Path, monkeypatch) -> None:
    """タグ・目次・状態のファイルの段で出るイベント（成功・付け直し・重複・切れた参照・失敗）を doctor が読める。"""
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261201_1000_定例.md").write_text("# 定例\n", encoding="utf-8")
    (tmp_path / _MINUTES / "20261202_1000_旧.md").write_text("---\nagenda: [a]\n---\n", encoding="utf-8")
    _work(tmp_path, "20261201_1000_元")
    _work(tmp_path, "20261203_1000_切れ", f'---\nid: "{new_id("work")}"\nprevious_work: "{new_id("work")}"\n---\n')
    (tmp_path / _ROUTINE / "旧").mkdir(parents=True)
    (tmp_path / _ROUTINE / "旧" / "TAG.md").write_text("---\nsummary: x\n---\n", encoding="utf-8")
    (tmp_path / _DATA / "資料").mkdir(parents=True)
    (tmp_path / _DATA / "資料" / "a.md").write_text("a\n", encoding="utf-8")
    for target in ("minutes", "work", "data"):
        _patrol(tmp_path, monkeypatch, target, verb="patrol")
    shutil.copytree(tmp_path / _WORK / "20261201_1000_元", tmp_path / _WORK / "20261201_1000_写し")
    _patrol(tmp_path, monkeypatch, "work", _Fake({"topics": list("abcdef")}))
    shutil.copytree(tmp_path / _WORK / "20261201_1000_写し", tmp_path / _WORK / "20261201_1000_写し2")
    shutil.move(tmp_path / _WORK / "20261201_1000_写し", tmp_path / _WORK / "20261201_1000_移動")
    _patrol(tmp_path, monkeypatch, "work")
    shutil.rmtree(tmp_path / _DATA / "資料")
    _patrol(tmp_path, monkeypatch, "data")
    names = set()
    for path in (tmp_path / ".doggies/logs").rglob("events.jsonl"):
        names |= {json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()}
    for expected in ("minutes_tagged", "work_tag_id_reissued", "work_tag_id_duplicate", "work_index_link_broken",
                     "data_folders_tagged", "data_folders_state_written", "data_folders_state_removed",
                     "minutes_tag_mismatched", "routine_tag_mismatched", "routine_index_written"):  # fmt: skip
        assert expected in names, expected
    # turn_metrics は共通の計測（domain/common/telemetry.py）で、Doberman の語彙ではない
    assert names - set(doctor._VOCABULARY) == {"turn_metrics"}


def test_a_cp932_file_in_a_folder_reaches_the_llm_as_text(tmp_path: Path, monkeypatch) -> None:
    """日本語の Windows が作った CSV（cp932）も、抜粋と同じ読み方で文字にして渡す。"""
    (tmp_path / _DATA / "資料").mkdir(parents=True)
    (tmp_path / _DATA / "資料" / "売上.csv").write_bytes("顧客,売上高\nA 社,1200\n".encode("cp932"))
    _patrol(tmp_path, monkeypatch, "data", fake := _Fake())
    assert "顧客,売上高" in fake.prompts[0]


def test_115_the_reason_shown_for_a_mismatched_tag_does_not_guess_its_history(tmp_path: Path, monkeypatch) -> None:
    """Issue #115 AC-7: 形の合わないタグの人向けの理由は、経緯の推測（古い形）を言わない。タグは 1 バイトも変えない。"""
    old = "---\nsummary: 前の要約\ncontinues: []\n---\n"
    folder = tmp_path / _WORK / "20261102_1000_検討"
    (folder / "v1").mkdir(parents=True)
    (folder / "v1" / "memo.md").write_text("# 検討\n", encoding="utf-8")
    (folder / "TAG.md").write_text(old, encoding="utf-8")
    for module in (minutes_tags, work_tags, data_tags):
        monkeypatch.setattr(module, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--target", "work", "--limit", "0"])
    assert result.exit_code == 0, result.output
    assert "20261102_1000_検討/（型の定義に無いキーがあります）" in result.output
    assert "古い形" not in result.output
    # 整備は先月までの作業を月のフォルダへ移すので、タグは名前で探す。
    [tag] = (tmp_path / _WORK).rglob("20261102_1000_検討/TAG.md")
    assert tag.read_bytes() == old.encode("utf-8")


def test_115_sniff_counts_the_tagged_things_as_complete_and_incomplete_tags(tmp_path: Path) -> None:
    """Issue #115 AC-8: ``tagged`` は型の定義に合うタグの付いた物（揃ったタグと欠けたタグ）。タグの無い物と形の違う
    タグは数えない。画面はこの値をそのまま出す。数えていない対象も 0 件を持つ（画面は index で見分ける）。"""
    _work(tmp_path, "20261201_1000_揃った", f'---\nid: "{new_id("work")}"\ntopics: ["価格"]\n---\n')
    _work(tmp_path, "20261202_1000_欠けた", f'---\nid: "{new_id("work")}"\ntopics: []\n---\n')
    _work(tmp_path, "20261203_1000_無い")
    _work(tmp_path, "20261204_1000_違う", "---\nsummary: 前の要約\n---\n")
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(tmp_path), "--json"])
    sniff = json.loads(result.output.splitlines()[-1])["payload"]["sniff"]
    work = sniff["work"]
    assert {key: work[key] for key in ("complete", "incomplete", "absent", "mismatched", "tagged")} == {
        "complete": 1,
        "incomplete": 2,
        "absent": 1,
        "mismatched": 1,
        "tagged": 2,
    }
    assert sniff["minutes"]["index"] == "minutes_dir_missing" and sniff["minutes"]["tagged"] == 0
    [scanned] = _events(tmp_path, "work_sniffed")
    assert scanned["payload"]["tagged"] == 2
