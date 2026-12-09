"""札（タグ）と 3 つの目次を ID で扱う整備（Issue #90）。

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
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.utils.tag_id import new_id

_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
_ID = re.compile(r"^id: (\S+)$", re.MULTILINE)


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


def _events(project: Path, name: str) -> list[dict]:
    found = []
    for path in sorted((project / ".doggies").rglob("events.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("event") == name:
                found.append(record)
    return found


def _id(path: Path) -> str:
    match = _ID.search(path.read_text(encoding="utf-8"))
    assert match, path
    return match[1]


def _work(project: Path, name: str, tag: str | None = None) -> Path:
    folder = project / _WORK / name
    (folder / "v1").mkdir(parents=True)
    (folder / "v1" / "memo.md").write_text("# 価格の検討\n", encoding="utf-8")
    if tag is not None:
        (folder / "TAG.md").write_text(tag, encoding="utf-8")
    return folder


# ---------------------------------------------------------------------------
# AC-1・AC-2: 3 項目の札と、ID と場所を持つ行
# ---------------------------------------------------------------------------


def test_minutes_get_a_new_tag_and_a_row_with_id_and_place(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261201_1030_定例.md").write_text("# 定例会議\n本文\n", encoding="utf-8")
    payload = _patrol(tmp_path, monkeypatch, "minutes")
    assert payload["exit_code"] == 0 and payload["tag"]["written"] == 1
    text = (tmp_path / _MINUTES / "20261201_1030_定例.md").read_text(encoding="utf-8")
    assert text.startswith("---\nid: minutes_")
    expected = (
        "title: 定例会議\ndate: 2026-12-01T10:30\nparticipants:\n- 田中\ntopics:\n- 価格\n---\n# 定例会議\n本文\n"
    )
    assert expected in text
    [row] = _index(tmp_path, "minutes")
    tag_id = _id(tmp_path / _MINUTES / "20261201_1030_定例.md")
    assert row == (
        f"- 1_Communication/Minutes/20261201_1030_定例.md | id: {tag_id} | title: 定例会議 | date: 2026-12-01T10:30"
        " | participants: 田中 | topics: 価格 | latest: 価格"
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
        names = [part.split(": ", 1)[0] for part in row.split(" | ")[1:]]
        common = [name for name in names if name in ("id", "date", "topics")]
        assert common == ["id", "date", "topics"], (target, row)


# ---------------------------------------------------------------------------
# AC-3・AC-4・AC-5: 動かす・写す
# ---------------------------------------------------------------------------


def test_a_moved_work_keeps_its_id_and_the_link_to_it(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_前")
    _patrol(tmp_path, monkeypatch, "work")
    before = _id(tmp_path / _WORK / "20261201_1000_前" / "TAG.md")
    _work(tmp_path, "20261202_1000_後", f"---\nid: {new_id('work')}\nprevious_work: {before}\n---\n")
    _patrol(tmp_path, monkeypatch, "work")
    shutil.move(tmp_path / _WORK / "20261201_1000_前", tmp_path / _WORK / "20261201_1000_改名")
    payload = _patrol(tmp_path, monkeypatch, "work")
    assert _id(tmp_path / _WORK / "20261201_1000_改名" / "TAG.md") == before
    rows = _index(tmp_path, "work")
    assert any(row.startswith(f"- 3_Work/20261201_1000_改名/ | id: {before}") for row in rows)
    assert any(f"previous_work: {before}" in row for row in rows)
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
    assert len(_index(tmp_path, "work")) == 2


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
        f"---\nid: {new_id('minutes')}\ntitle: a\ndate: 2026-12-01\nparticipants: []\ntopics:\n- 価格改定\n---\n",
        encoding="utf-8",
    )
    (tmp_path / _MINUTES / "b.md").write_text("# b\n", encoding="utf-8")
    fake = _Fake({"topics": ["価格改定 ", "新規"]})
    _patrol(tmp_path, monkeypatch, "minutes", fake)
    [prompt] = fake.prompts
    assert "## すでに使われている話題" in prompt and "- 価格改定" in prompt
    assert "topics:\n- 価格改定\n- 新規\n" in (tmp_path / _MINUTES / "b.md").read_text(encoding="utf-8")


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
    # 消えた札の管理用の値は、読み切れた実行で消す
    shutil.rmtree(folder)
    _patrol(tmp_path, monkeypatch, "data")
    assert not (tmp_path / ".doggies/doberman/tag-state" / f"{tag_id}.json").exists()


# ---------------------------------------------------------------------------
# AC-9: 古い形の札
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
    assert "unknown_field" in payload["tag"]["mismatched_items"][0]["reasons"]
    assert _index(tmp_path, "data") == []
    (folder / "TAG.md").unlink()
    _patrol(tmp_path, monkeypatch, "data")
    assert _id(folder / "TAG.md").startswith("data_")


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
# AC-11・AC-12: 最新の印と切れた参照
# ---------------------------------------------------------------------------


def test_the_latest_mark_goes_only_to_the_newest(tmp_path: Path, monkeypatch) -> None:
    _work(tmp_path, "20261201_1000_古")
    _work(tmp_path, "20261202_1000_新")
    _patrol(tmp_path, monkeypatch, "work")
    rows = _index(tmp_path, "work")
    assert rows[0].startswith("- 3_Work/20261202_1000_新/") and rows[0].endswith(" | latest: 価格")
    assert "latest:" not in rows[1]


def test_a_broken_link_is_listed_and_reported(tmp_path: Path, monkeypatch) -> None:
    gone = new_id("work")
    _work(tmp_path, "20261202_1000_後", f"---\nid: {new_id('work')}\nprevious_work: {gone}\ntopics: [前]\n---\n")
    payload = _patrol(tmp_path, monkeypatch, "work")
    [row] = _index(tmp_path, "work")
    assert f"previous_work: {gone}" in row
    assert payload["index"]["broken_links"] == [
        {"path": "3_Work/20261202_1000_後/", "field": "previous_work", "target": gone}
    ]
    [event] = _events(tmp_path, "work_index_link_broken")
    assert event["payload"]["target"] == gone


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
# 欠けた札・書き足しの規則
# ---------------------------------------------------------------------------


def test_a_tag_missing_only_its_id_gets_one_and_keeps_bytes(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / _MINUTES).mkdir(parents=True)
    path = tmp_path / _MINUTES / "a.md"
    original = b"\xef\xbb\xbf---\r\ntitle: a\r\ndate: 2026-12-01\r\nparticipants: []\r\ntopics: [x]\r\n---\r\nbody\r\n"
    path.write_bytes(original)
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "minutes", fake)
    new = path.read_bytes()
    assert fake.prompts == []  # 参加者は空でも聞かない（空は「不明」）
    assert new.startswith(b"\xef\xbb\xbf---\r\ntitle: a\r\ndate: 2026-12-01\r\nparticipants: []\r\ntopics: [x]\r\nid: ")
    assert new.endswith(b"\r\n---\r\nbody\r\n")


@pytest.mark.parametrize("empty", ["topics: []", 'topics: ""', "topics:"])
def test_empty_topics_written_by_the_maker_are_filled_in_place(tmp_path: Path, monkeypatch, empty: str) -> None:
    """``work start``（Issue #91）は話題を空で書いておく。整備はその 1 行だけを置き換え、ほかの行は変えない。"""
    head = (
        f'---\r\nid: {new_id("work")}\r\ndate: 2026-12-01T10:00\r\nreport_to: ""\r\n{empty}\r\nroutine: ""\r\n---\r\n'
    )
    tag = _work(tmp_path, "20261201_1000_空の話題") / "TAG.md"
    tag.write_bytes(head.encode())
    fake = _Fake()
    _patrol(tmp_path, monkeypatch, "work", fake)
    assert len(fake.prompts) == 1 and "返す項目: topics\n" in fake.prompts[0]
    lines = tag.read_bytes().decode().split("\r\n")
    at = lines.index("topics:")
    assert lines[:at] == head.split("\r\n")[:at] and lines[at + 1].startswith("- ")
    assert lines[-3:] == ['routine: ""', "---", ""]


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
    """札・目次・状態のファイルの段で出るイベント（成功・付け直し・重複・切れた参照・失敗）を doctor が読める。"""
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261201_1000_定例.md").write_text("# 定例\n", encoding="utf-8")
    (tmp_path / _MINUTES / "20261202_1000_旧.md").write_text("---\nagenda: [a]\n---\n", encoding="utf-8")
    _work(tmp_path, "20261201_1000_元")
    _work(tmp_path, "20261203_1000_切れ", f"---\nid: {new_id('work')}\nprevious_work: {new_id('work')}\n---\n")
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
                     "minutes_tag_mismatched"):  # fmt: skip
        assert expected in names, expected
    # turn_metrics は共通の計測（domain/common/telemetry.py）で、Doberman の語彙ではない
    assert names - set(doctor._VOCABULARY) == {"turn_metrics"}


def test_a_cp932_file_in_a_folder_reaches_the_llm_as_text(tmp_path: Path, monkeypatch) -> None:
    """日本語の Windows が作った CSV（cp932）も、抜粋と同じ読み方で文字にして渡す。"""
    (tmp_path / _DATA / "資料").mkdir(parents=True)
    (tmp_path / _DATA / "資料" / "売上.csv").write_bytes("顧客,売上高\nA 社,1200\n".encode("cp932"))
    _patrol(tmp_path, monkeypatch, "data", fake := _Fake())
    assert "顧客,売上高" in fake.prompts[0]
