"""会話の道具 ``usecase`` でユースケースの定義を読み・保存し・消す（#3537）。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_mcp, data_tags, doctor, procedures, stages, usecase_files
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.runlog import RunLog

_DATA = Path("2_Data")
_INDEX = Path(".doggies/index")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_THINGS = [{"name": "契約", "match": ["覚書"]}]
_DESCRIPTION = "契約の条件を確かめるときに見る物"
_GUIDE = "契約書の本体は PDF が多い。"
_SIMPLE = "---\ndescription: d\ntype: 論点\nthings:\n  - {name: 甲}\n---\n"


class _Fake:
    def resolve(self, spec, *, ctx, backend_name):
        assert spec in (stages.DOBERMAN_TAG_DATA, stages.DOBERMAN_TAG_DATA_FOLDER)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        keys = re.search(r"返す項目: (.+)\n", prompt)[1].split(", ")  # type: ignore[index]
        topic = next((word for word in ("契約", "覚書") if word in prompt), "風景")
        values = {"kind": "文書・報告書", "summary": "資料の概要", "short_name": "資料", "topics": [topic]}
        return TurnResult(text="", session_id="s", structured_output={key: values[key] for key in keys})


def _patrol(project: Path, monkeypatch) -> dict:
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data", "--json"])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    assert result.exit_code == 0, result.output
    return lines[-1]["payload"]["index"]["usecases"]


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """タグの付いた 3 フォルダ（契約・覚書の写し・風景）。定義はまだ無い。"""
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    for folder, name in (
        ("20261101_契約/", "本体.md"),
        ("20261102_覚書の写し/", "覚書の写し.md"),
        ("20261103_写真/", "風景.md"),
    ):
        (tmp_path / _DATA / folder).mkdir(parents=True)
        (tmp_path / _DATA / folder / name).write_text(f"# {name}\n本文\n", encoding="utf-8")
    _patrol(tmp_path, monkeypatch)
    return tmp_path


def _call(project: Path, **args) -> dict:
    """道具を 1 回呼ぶ。毎回新しい道具の集まりなので、成功なら添えられる手順（#3714）は外して比べる。"""
    result = context_mcp.DobermanTools(project).call("usecase", args)
    assert ("procedure" in result) is result["ok"]
    return {key: value for key, value in result.items() if key != "procedure"}


def _save(project: Path, name: str = "contract", expected: str = "missing", **values) -> dict:
    values = {"description": _DESCRIPTION, "type": "論点", "things": _THINGS, "guide": _GUIDE} | values
    return _call(project, command="save", name=name, expected=expected, **values)


def _tree(project: Path) -> dict[str, bytes]:
    roots = [project / _USECASES, project / _INDEX]
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "data" not in path.relative_to(root).parts
    }


def test_ac1_save_writes_definition_and_index_with_hits_and_head(project):
    result = _save(project)
    assert result["ok"] and result["changed"] and result["name"] == "contract"
    assert result["definition"] == ".doggies/doberman/definitions/usecases/contract.md"
    assert result["index"] == {"path": ".doggies/index/contract_INDEX.md", "outcome": "written", "hits": 2}
    assert [json.loads(line.removeprefix("- "))["path"] for line in result["head"]] == [
        "2_Data/20261102_覚書の写し",
        "2_Data/20261101_契約",
    ]
    text = (project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8")
    assert f"# {_DESCRIPTION}" in text and f"> {_GUIDE}" in text and result["head"][0] in text
    assert _call(project, command="read", name="contract")["version"] == result["version"]
    again = _save(project, expected=result["version"])
    assert again["ok"] and not again["changed"] and again["index"]["outcome"] == "unchanged"


def test_ac1_index_bytes_match_patrol(project, monkeypatch):
    _save(project)
    before = _tree(project)
    usecases = _patrol(project, monkeypatch)
    assert [(entry["usecase"], entry["outcome"]) for entry in usecases["definitions"]] == [("contract", "unchanged")]
    assert _tree(project) == before


def test_without_data_folder_writes_an_index_with_no_hits(tmp_path):
    result = _save(tmp_path)
    assert result["ok"] and result["index"]["hits"] == 0 and result["head"] == []
    assert (tmp_path / _INDEX / "contract_INDEX.md").is_file()


@pytest.mark.parametrize(
    ("args", "reason", "location"),
    [
        ({"things": [{"name": "契約", "models": ["x"]}]}, "schema", "things.0.models"),
        ({"things": [{"name": f"物{n}"} for n in range(21)]}, "schema", "things"),
        ({"things": [{"name": "契" * 51}]}, "schema", "things.0.name"),
        ({"things": [{"name": "契約", "match": ["覚書"] * 21}]}, "schema", "things.0.match"),
        ({"things": [{"name": "契約", "match": ["ｹｲﾔｸ", "ケイヤク"]}]}, "duplicate_term", "things.0"),
        ({"things": [{"name": "契約"}, {"name": "契約"}]}, "duplicate_thing", "things.1.name"),
        ({"type": "論点\n2 行目"}, "not_one_line", "type"),
        ({"description": "1 行目\n2 行目"}, "not_one_line", "description"),
        ({"guide": "制御\x07文字"}, "guide_control", None),
        ({"name": "a b"}, "invalid_name", None),
        ({"name": "契約"}, "invalid_name", None),
        ({"name": "ALL"}, "reserved_name", None),
    ],
)
def test_ac2_malformed_values_are_rejected_without_writing(project, args, reason, location):
    before = _tree(project)
    result = _save(project, **args)
    assert not result["ok"] and result["reason"] == reason and result.get("location") == location
    assert result["message"]
    assert _tree(project) == before


@pytest.mark.parametrize(
    "args",
    [
        {
            "command": "save",
            "name": "x",
            "expected": "missing",
            "description": "d",
            "type": "論点",
            "things": _THINGS,
            "models": "opus",
        },
        {
            "command": "save",
            "name": "x",
            "expected": "missing",
            "description": "d",
            "type": "論点",
            "things": _THINGS,
            "find": [],
        },
        {"command": "save", "name": "x", "expected": "missing", "description": "d", "type": "論点", "things": "契約"},
        {"command": "save", "name": "x", "expected": "missing", "description": "d"},
        {"command": "delete", "name": "x"},
        {"command": "read"},
    ],
)
def test_ac2_unknown_or_missing_arguments_are_rejected(project, args):
    before = _tree(project)
    result = context_mcp.DobermanTools(project).call("usecase", args)
    assert result["ok"] is False and result["reason"] == "invalid_params"
    assert _tree(project) == before


@pytest.mark.parametrize("name", ["..", "../x", "../../0_KeyContext/charter", "a/b", "a\\b", ".x", "x.md"])
def test_ac3_names_pointing_outside_are_rejected(project, name):
    before = _tree(project)
    for command in ("save", "delete"):
        result = (
            _save(project, name=name) if command == "save" else _call(project, command=command, name=name, expected="x")
        )
        assert not result["ok"] and result["reason"] in ("invalid_name", "reserved_name")
    assert not _call(project, command="read", name=name)["ok"]
    assert _tree(project) == before
    assert not (project / ".doggies/doberman/definitions/x.md").exists()


def _unsafe(result: dict) -> bool:
    return result["ok"] is False and result["reason"] == "unsafe_entry" and "リンク" in result["message"]


@pytest.mark.skipif(os.name == "nt", reason="symlink")
@pytest.mark.parametrize("linked", [_USECASES, _USECASES.parent])
def test_ac3_symlinked_folders_are_refused_as_unsafe_entry(project, tmp_path_factory, linked):
    """UAT 発見 1: フォルダがリンクでも、ファイルがリンクのときと同じ理由と日本語の説明を返す。"""
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (project / linked).parent.mkdir(parents=True, exist_ok=True)
    (project / linked).symlink_to(elsewhere, target_is_directory=True)
    assert _unsafe(_save(project))
    assert _unsafe(_call(project, command="read", name="contract"))
    assert _unsafe(_call(project, command="delete", name="contract", expected="missing"))
    assert list(elsewhere.iterdir()) == []


def test_other_os_errors_carry_a_japanese_message(project, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(usecase_files.records, "replace_file", refuse)
    result = _save(project)
    assert result["reason"] == "PermissionError" and result["message"] != "PermissionError"
    assert "読み書きできませんでした" in result["message"]


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_ac3_symlinked_definition_file_is_refused(project, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (project / _USECASES).mkdir(parents=True)
    (elsewhere / "outside.md").write_text(_SIMPLE, encoding="utf-8")
    (project / _USECASES / "contract.md").symlink_to(elsewhere / "outside.md")
    assert _unsafe(_save(project))
    assert (elsewhere / "outside.md").read_text(encoding="utf-8") == _SIMPLE


def test_ac4_stale_version_is_rejected_and_file_unchanged(project):
    first = _save(project)
    path = project / _USECASES / "contract.md"
    path.write_text(path.read_text(encoding="utf-8").replace("覚書", "雛形"), encoding="utf-8")
    edited = path.read_bytes()
    stale = _save(project, expected=first["version"], description="古い版からの書き換え")
    assert not stale["ok"] and stale["reason"] == "conflict" and stale["version"] != first["version"]
    assert not _save(project, expected="missing")["ok"]
    deleted = _call(project, command="delete", name="contract", expected=first["version"])
    assert deleted["reason"] == "conflict"
    assert path.read_bytes() == edited
    assert _save(project, expected=stale["version"], description="読み直してから")["ok"]


def test_ac5_delete_removes_definition_and_marked_index(project):
    saved = _save(project)
    (project / _INDEX / "notes.md").write_text("メモ\n", encoding="utf-8")
    result = _call(project, command="delete", name="contract", expected=saved["version"])
    assert result == {"ok": True, "name": "contract", "removed": [".doggies/index/contract_INDEX.md"]}
    assert not (project / _USECASES / "contract.md").exists()
    assert not (project / _INDEX / "contract_INDEX.md").exists()
    assert (project / _INDEX / "notes.md").is_file() and (project / _INDEX / "data/ALL_INDEX.md").is_file()
    missing = _call(project, command="delete", name="contract", expected=saved["version"])
    assert missing["reason"] == "not_found" and missing["version"] == "missing"


def test_ac5_an_unmarked_index_is_reported_and_kept(project):
    (project / _INDEX / "contract_INDEX.md").write_text("# 人が書いた\n", encoding="utf-8")
    saved = _save(project)
    assert saved["ok"] and saved["index"]["outcome"] == "refused_unmarked"
    assert "doggies が作ったものではない" in saved["message"] and "別の名前" in saved["message"]
    assert _call(project, command="delete", name="contract", expected=saved["version"])["removed"] == []
    assert (project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"


def test_too_many_matches_patrol_and_never_pushes_out_another_definition(project, monkeypatch):
    (project / _USECASES).mkdir(parents=True)
    (project / _USECASES / "契約.md").write_text(_SIMPLE, encoding="utf-8")  # 使えない名前は数えない
    for number in range(1, 20):
        (project / _USECASES / f"u{number:02d}.md").write_text(_SIMPLE, encoding="utf-8")
    assert _save(project, name="u20")["ok"]  # 20 個目
    for name in ("a-first", "zz-last"):  # 名前の並びで前でも後ろでも、21 個目は拒む
        result = _save(project, name=name)
        assert not result["ok"] and result["reason"] == "too_many" and "消して" in result["message"]
        assert not (project / _USECASES / f"{name}.md").exists()
    assert not _save(project, name="U01")["ok"]  # 大小文字だけ違う名前
    usecases = _patrol(project, monkeypatch)
    reasons = {entry["usecase"]: entry.get("reason") for entry in usecases["definitions"]}
    assert reasons.pop("契約") == "invalid_name" and set(reasons.values()) == {None} and len(reasons) == 20


def test_too_many_does_not_save_into_a_folder_patrol_already_overflows(project, monkeypatch):
    (project / _USECASES).mkdir(parents=True)
    for number in range(21):  # 人が 21 個置いた（u20 は整備で拒まれる）
        (project / _USECASES / f"u{number:02d}.md").write_text(_SIMPLE, encoding="utf-8")
    version = _call(project, command="read", name="u20")["version"]
    assert _save(project, name="u20", expected=version)["reason"] == "too_many"
    assert _save(project, name="u00", expected=_call(project, command="read", name="u00")["version"])["ok"]


def test_ac6_usecase_procedure_tests_terms_before_proposing_and_saves_after_approval():
    """言葉を Grep で試してから示し、認めた後に save する。語と順序だけを照合する（#3713）。

    手順は道具の最初の結果に添える（#3714）。指示文には始め方と、道具では確かめられない決まりだけが残る。
    """
    section = procedures.USECASE
    assert section.index("Grep") < section.index("認める前") < section.index("save に認めた値")
    # UAT 発見 4: 指示の語と引数の名前の対応
    arguments = section[section.index("引数では") :]
    assert (
        arguments.index("description") < arguments.index("type") < arguments.index("things") < arguments.index("guide")
    )
    assert "ALL_INDEX.md" in section and "完全一致" in section  # 話題の完全一致で集める（Issue #93）
    assert "当たる行の数" in section  # #3720
    assert "previous_work" in section and "小さな問い" in section  # 1 段の先は犬が行う（Issue #93）
    text = (Path(__file__).resolve().parents[2] / "core/dogs/doberman/reframe.md").read_text(encoding="utf-8")
    assert all(f"`.doggies/index/{target}/ALL_INDEX.md`" in text for target in ("data", "minutes", "work"))
    assert "`usecase` の `start`" in text and "認める前に保存しない" in text
    assert "track.json" not in text and "`candidates`" not in text  # 候補の読み方は手順が持つ


def test_usecase_tool_description_and_procedure_carry_the_save_rules(project):
    """#3713 で道具の説明へ任せた決まり（UAT 発見 2・4）。#3714 で説明と手順に分けた。

    Claude と Codex に同じ物が渡る。
    """
    (tool,) = [tool for tool in context_mcp.build_tools(project) if tool.name == "usecase"]
    for word in ("start", "decline", "candidate", "missing"):
        assert word in tool.description, word
    for word in ("丸ごと置き換える", "人が手で足した文", "things", "decline", "candidate"):
        assert word in procedures.USECASE, word


def test_ac7_events_carry_names_only_and_are_in_doctor_vocabulary(project):
    with RunLog(cwd=project, dog="doberman", run_kind="chat") as log:
        saved = _save(project)
        _save(
            project,
            expected=saved["version"],
            description="秘密の題",
            things=[{"name": "秘密の言葉", "x": ["y"]}],
        )
        _save(project, expected="0" * 64, guide="秘密の案内")
        _call(project, command="delete", name="contract", expected=saved["version"])
    lines = (log.dir / "events.jsonl").read_text(encoding="utf-8")
    events = [
        {"event": item["event"], "stage": item["stage"], **item["payload"]}
        for item in map(json.loads, lines.splitlines())
    ]
    ours = [e for e in events if e["event"].startswith("usecase_")]
    assert [(e["event"], e.get("reason") or e.get("outcome")) for e in ours] == [
        ("usecase_definition_saved", "written"),
        ("usecase_index_written", "written"),
        ("usecase_definition_rejected", "schema"),
        ("usecase_definition_rejected", "conflict"),
        ("usecase_definition_deleted", None),
        ("usecase_index_removed", "definition_gone"),
    ]
    assert {e["stage"] for e in ours} == {"reframe"}
    for secret in (_DESCRIPTION, "契約", "覚書", _GUIDE, "秘密", "2_Data/"):
        assert secret not in lines
    assert {e["event"] for e in ours} <= set(doctor._VOCABULARY)
    report = doctor.inspect_run(project, log.dir)
    assert "usecase_definition_rejected" in report["failures"]
    shown = [e for e in report["events"] if e["event"] == "usecase_definition_saved"]
    assert shown[0]["usecase"] == "contract" and shown[0]["outcome"] == "written"


def test_operate_without_a_runlog_keeps_its_own(project):
    assert usecase_files.operate(project, command="read", name="contract")["version"] == "missing"
    assert (
        usecase_files.operate(
            project, command="save", name="x", expected="bad", description="d", type="論点", things=_THINGS, guide=""
        )["reason"]
        == "conflict"
    )
    assert list((project / ".doggies/logs/doberman").glob("*-context-operation*"))


def test_save_without_guide_is_rejected_and_keeps_the_guide(project):
    """UAT 発見 2: save は丸ごと置き換えるので guide が要る。省いても保存済みの案内は消えない。"""
    saved = _save(project)
    args = {"command": "save", "name": "contract", "expected": saved["version"], "description": "題", "type": "論点",
            "things": _THINGS}  # fmt: skip
    result = _call(project, **args)
    assert result["reason"] == "invalid_params" and "guide" in result["message"] and "read" in result["message"]
    assert _GUIDE in (project / _USECASES / "contract.md").read_text(encoding="utf-8")
    assert _call(project, **args, guide="")["ok"]  # 空文字は案内なし


def test_read_returns_values_that_save_back_unchanged(project):
    """read の values をそのまま渡すと、人が足した本文も含めて同じ定義になる。"""
    path = project / _USECASES / "contract.md"
    saved = _save(project, things=[{"name": "契約", "match": ["下書き"]}, {"name": "覚書"}])
    path.write_text(path.read_text(encoding="utf-8") + "人が足した行。\n", encoding="utf-8")
    read = _call(project, command="read", name="contract")
    assert read["version"] != saved["version"]
    assert read["values"] == {
        "description": _DESCRIPTION,
        "type": "論点",
        "things": [{"name": "契約", "match": ["下書き"]}, {"name": "覚書"}],
        "guide": f"{_GUIDE}\n人が足した行。",
    }
    again = _save(project, expected=read["version"], **read["values"])
    assert again["ok"] and "人が足した行。" in path.read_text(encoding="utf-8")
    path.write_text("---\ndescription: d\ntype: 論点\nthings: []\n---\n", encoding="utf-8")
    broken = _call(project, command="read", name="contract")
    assert "values" not in broken and broken["problem"] == "things（数が足りません）"


@pytest.mark.parametrize(
    ("args", "words"),
    [
        ({"command": "save", "name": "x", "things": "契約"}, ["things は配列"]),
        (
            {"command": "save", "name": "x", "description": 1, "expected": 2},
            ["description は文字列", "expected は文字列"],
        ),
        ({"command": "save", "name": "x", "models": "opus"}, ["知らない引数", "command・name・expected"]),
        ({"command": "read"}, ["name が要ります"]),
    ],
)
def test_invalid_argument_types_carry_a_message_without_values(project, args, words):
    """UAT 発見 3: どの引数がどう違うかを返す。値そのものは返さない。"""
    result = _call(project, **args)
    assert result["reason"] == "invalid_params" and all(word in result["message"] for word in words)
    assert "契約" not in result["message"] and "opus" not in result["message"] and "models" not in result["message"]


def test_case_only_different_name_is_duplicate_name_before_conflict(project):
    """UAT 発見 5: 大小文字だけ違う名前は、版より先に duplicate_name で拒む。"""
    _save(project, name="c03")
    result = _save(project, name="C03", expected="missing")
    assert result["reason"] == "duplicate_name"
    assert sorted(p.name for p in (project / _USECASES).iterdir()) == ["c03.md"]


# ---------------------------------------------------------------------------
# 探し方の候補（#3551）: decline と、save の candidate
# ---------------------------------------------------------------------------

_TRACK = Path(".doggies/doberman/track.json")
_IDS = ("t" + "a" * 12, "t" + "b" * 12)


def _put_candidates(project: Path) -> None:
    candidates = [
        {"id": ident, "title": f"題 {ident}", "request": "頼み", "type": "論点",
         "things": [{"name": "契約", "match": []}],
         "evidence": {"conversations": [{"kind": "k", "key": f"sk1-{ident}"}], "count": 3}}
        for ident in _IDS
    ]  # fmt: skip
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    (project / _TRACK).write_text(
        json.dumps({"format": 2, "read": None, "candidates": candidates, "declined": []}), encoding="utf-8"
    )


def _track(project: Path) -> dict:
    return json.loads((project / _TRACK).read_text(encoding="utf-8"))


def test_ac8_save_with_a_candidate_removes_it_without_declining(project):
    _put_candidates(project)
    result = _save(project, candidate=_IDS[0])
    assert result["ok"] and (project / _USECASES / "contract.md").exists()
    assert result["candidate"] == {"id": _IDS[0], "outcome": "adopted", "remaining": 1}
    document = _track(project)
    assert [c["id"] for c in document["candidates"]] == [_IDS[1]] and document["declined"] == []


def test_ac8_save_with_an_unknown_candidate_still_saves(project):
    _put_candidates(project)
    result = _save(project, candidate="t" + "c" * 12)
    assert result["ok"] and result["candidate"]["outcome"] == "not_found"
    assert (project / _USECASES / "contract.md").exists() and len(_track(project)["candidates"]) == 2


def test_ac8_save_without_a_candidate_leaves_the_candidates(project):
    _put_candidates(project)
    before = (project / _TRACK).read_bytes()
    result = _save(project)
    assert result["ok"] and "candidate" not in result and (project / _TRACK).read_bytes() == before


def test_decline_moves_the_candidate_to_declined(project):
    _put_candidates(project)
    result = _call(project, command="decline", candidate=_IDS[1])
    assert result == {"ok": True, "candidate": _IDS[1], "outcome": "declined", "remaining": 1}
    document = _track(project)
    assert [c["id"] for c in document["candidates"]] == [_IDS[0]]
    assert [(d["id"], d["title"], d["conversations"]) for d in document["declined"]] == [
        (_IDS[1], f"題 {_IDS[1]}", [{"kind": "k", "key": f"sk1-{_IDS[1]}"}])
    ]
    again = _call(project, command="decline", candidate=_IDS[1])
    assert again["ok"] and again["outcome"] == "already_declined"


@pytest.mark.parametrize(
    ("args", "reason", "words"),
    [
        ({"command": "decline", "candidate": "t" + "c" * 12}, "candidate_not_found", ["start で読み直して"]),
        ({"command": "decline", "candidate": "../x"}, "invalid_candidate", ["候補の id"]),
        ({"command": "decline"}, "invalid_params", ["candidate が要ります"]),
        ({"command": "save", "name": "x", "candidate": "x"}, "invalid_candidate", ["候補の id"]),
    ],
)
def test_decline_refusals(project, args, reason, words):
    _put_candidates(project)
    before = _tree(project), (project / _TRACK).read_bytes()
    result = _call(project, **args)
    assert result["ok"] is False and result["reason"] == reason and all(w in result["message"] for w in words)
    assert (_tree(project), (project / _TRACK).read_bytes()) == before


def test_decline_without_a_candidates_file_is_not_found(project):
    result = _call(project, command="decline", candidate=_IDS[0])
    assert result["reason"] == "candidate_not_found" and not (project / _TRACK).exists()


def test_schema_offers_decline_and_candidate_to_both_providers(tmp_path):
    """Claude（in-process）と Codex（stdio）は同じ schema。required は command だけで、命令ごとに検査する。"""
    assert context_mcp.USECASE_SCHEMA["required"] == ["command"]
    assert "decline" in context_mcp.USECASE_SCHEMA["properties"]["command"]["enum"]
    listed = context_mcp._dispatch({"id": 1, "method": "tools/list"}, context_mcp.DobermanTools(tmp_path))
    assert listed is not None
    (tool,) = [t for t in listed["result"]["tools"] if t["name"] == "usecase"]
    assert tool["inputSchema"] is context_mcp.USECASE_SCHEMA and "decline" in tool["description"]


def test_decline_on_a_broken_candidates_file_says_it_will_not_heal_by_waiting(project):
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    (project / _TRACK).write_text("{", encoding="utf-8")
    result = _call(project, command="decline", candidate=_IDS[0])
    assert result["ok"] is False and result["reason"] == "JSONDecodeError"
    assert "track.json を読めない" in result["message"] and "待っても直りません" in result["message"]
    assert "少し待ってから" not in result["message"]
    assert (project / _TRACK).read_text(encoding="utf-8") == "{"
