"""見直し（#3559）: 自動整備の段 ``track`` の host の最初で、当たり 0 件・載っている物が同じ目次を数える。

実 LLM は呼ばない。データのタグは偽の backend で付け（``data_tags.resolve``）、会話の記録は置かないので、段 ``track``
の LLM の部分は ``too_few_conversations`` で止まる（見直しはその前に動く）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_mcp, data_tags, doctor, stages, track
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id

_DATA = Path("2_Data")
_TRACK = Path(".doggies/doberman/track.json")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_SECRET = "定義の題の印"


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
        # 話題は資料の名前の語から（Issue #93 から、目次は話題の完全一致で集める）
        topics = [word for word in ("契約", "本体", "覚書", "風景", "新規") if word in prompt] or ["話題"]
        values = {"kind": "文書・報告書", "summary": "資料の概要", "short_name": "資料", "topics": topics}
        return TurnResult(text="", session_id="s", structured_output={key: values[key] for key in keys})


def _tag(project: Path, monkeypatch) -> None:
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data", "--json"])
    assert result.exit_code == 0, result.output


def _folder(project: Path, folder: str, name: str) -> None:
    (project / _DATA / folder).mkdir(parents=True)
    (project / _DATA / folder / name).write_text(f"# {name}\n本文\n", encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """タグの付いた 3 フォルダ（契約の本体・覚書の写し・風景）。定義はまだ無い。

    Issue #93 から目次は話題の完全一致で集めるので、話題はフォルダの名前の語にする（``_Fake``）。
    """
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    for folder, name in (
        ("20261101_契約の本体/", "本体.md"),
        ("20261102_覚書の写し/", "覚書の写し.md"),
        ("20261103_風景/", "風景.md"),
    ):
        _folder(tmp_path, folder, name)
    _tag(tmp_path, monkeypatch)
    return tmp_path


def _define(project: Path, name: str, terms: list[str], *, title: str = _SECRET) -> None:
    """物 1 つ（名前が先頭の言葉、当てる言葉が残り）の定義。"""
    (project / _USECASES).mkdir(parents=True, exist_ok=True)
    match = f", match: [{', '.join(terms[1:])}]" if terms[1:] else ""
    text = f"---\ndescription: {title} {name}\ntype: 論点\nthings:\n  - {{name: {terms[0]}{match}}}\n---\n"
    (project / _USECASES / f"{name}.md").write_text(text, encoding="utf-8")


def _review(project: Path) -> None:
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        track.run_on_host(project, log, "claude")


def _document(project: Path) -> dict:
    return json.loads((project / _TRACK).read_text(encoding="utf-8"))


def _kinds(project: Path) -> list[tuple[str, list[str]]]:
    return [(r["kind"], [u["name"] for u in r["usecases"]]) for r in _document(project)["reviews"]]


def _events(project: Path, name: str) -> list[dict]:
    return [
        json.loads(line)["payload"]
        for path in sorted((project / ".doggies/logs/doberman").rglob("events.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["event"] == name
    ]


def _tree(project: Path) -> dict[str, bytes]:
    roots = [project / _USECASES, project / ".doggies/index"]
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _call(project: Path, **args) -> dict:
    return context_mcp.DobermanTools(project).call("usecase", args)


# AC-1: 当たり 0 件の目次が見直しに載り、定義と目次は 1 バイトも変わらない


def test_ac1_no_hits_is_listed_and_definitions_and_indexes_are_untouched(project, monkeypatch):
    _define(project, "contract", ["契約"])
    _define(project, "zero", ["存在しない言葉"])
    _tag(project, monkeypatch)  # 目次を作っておく
    before = _tree(project)
    assert any(path.endswith("zero_INDEX.md") for path in before)
    _review(project)
    assert _kinds(project) == [("no_hits", ["zero"])]
    (review,) = _document(project)["reviews"]
    assert review["usecases"][0]["title"] == f"{_SECRET} zero" and review["hits"] == 0
    assert _tree(project) == before
    (event,) = _events(project, "track_reviewed")
    assert (event["definitions"], event["no_hits"], event["same_hits"], event["written"]) == (2, 1, 0, True)
    assert _events(project, "track_skipped")[0]["reason"] == "too_few_conversations"


def test_ac1_patrol_all_counts_reviews_without_changing_its_result(project, monkeypatch):
    _define(project, "zero", ["存在しない言葉"])
    monkeypatch.setattr(track, "resolve", lambda *a, **k: pytest.fail("LLM を呼んだ"))
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--all", "--json", "--backend", "claude"])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    assert result.exit_code == 0 and lines[-1]["event"] == "patrol_all_completed"
    assert lines[-1]["payload"]["outcome"] == "done"
    assert _kinds(project) == [("no_hits", ["zero"])]


def test_nothing_to_review_writes_no_file(project):
    _define(project, "contract", ["契約"])
    _review(project)
    assert not (project / _TRACK).exists()
    assert _events(project, "track_reviewed")[0]["written"] is False


# AC-2: 載っている物が同じ目次は組になる


def test_ac2_same_hits_form_one_group_and_zero_hits_stay_separate(project):
    _define(project, "a", ["契約"])
    _define(project, "b", ["本体"])
    _define(project, "c", ["本体", "契約"])
    _define(project, "wide", ["契約", "覚書"])
    _define(project, "z1", ["存在しない言葉"])
    _define(project, "z2", ["無い言葉"])
    _review(project)
    assert _kinds(project) == [("no_hits", ["z1"]), ("no_hits", ["z2"]), ("same_hits", ["a", "b", "c"])]
    assert _document(project)["reviews"][2]["hits"] == 1


def test_rejected_and_over_the_limit_definitions_are_not_reviewed(project):
    (project / _USECASES).mkdir(parents=True)
    (project / _USECASES / "broken.md").write_text("---\ndescription: x\n---\n", encoding="utf-8")
    for i in range(21):
        _define(project, f"u{i:02d}", ["存在しない言葉"])
    _review(project)
    names = [name for _, names in _kinds(project) for name in names]
    assert names == [f"u{i:02d}" for i in range(19)]  # 名前の並びで broken が 1 枠を取り、u19 は too_many


# AC-3: 断った見直しは同じ状態で出し直さない


def test_ac3_declined_review_is_not_listed_again_until_the_definition_changes(project):
    _define(project, "zero", ["存在しない言葉"])
    _review(project)
    (review,) = _document(project)["reviews"]
    result = _call(project, command="decline", candidate=review["id"])
    assert result["ok"] and result["outcome"] == "declined" and result["remaining"] == 0
    assert _call(project, command="decline", candidate=review["id"])["outcome"] == "already_declined"
    _review(project)
    document = _document(project)
    assert document["reviews"] == [] and [d["id"] for d in document["reviews_declined"]] == [review["id"]]
    assert _events(project, "track_reviewed")[-1]["skipped_declined"] == 1
    _define(project, "zero", ["別の無い言葉"])  # 定義を直した → 出し直す。断った物は掃除する
    _review(project)
    document = _document(project)
    assert _kinds(project) == [("no_hits", ["zero"])] and document["reviews"][0]["id"] != review["id"]
    assert document["reviews_declined"] == [] and _events(project, "track_reviewed")[-1]["pruned_declined"] == 1


def test_ac3_declined_zero_review_disappears_once_data_hits(project, monkeypatch):
    _define(project, "fresh", ["新規"])
    _review(project)
    (review,) = _document(project)["reviews"]
    _call(project, command="decline", candidate=review["id"])
    _folder(project, "20261104_新規/", "新規の資料.md")
    _tag(project, monkeypatch)
    _review(project)
    document = _document(project)
    assert document["reviews"] == [] and _events(project, "track_reviewed")[-1]["no_hits"] == 0
    assert [d["id"] for d in document["reviews_declined"]] == [review["id"]]  # 定義は同じなので残る


def test_deleted_definition_prunes_its_declined_review(project):
    _define(project, "zero", ["存在しない言葉"])
    _review(project)
    (review,) = _document(project)["reviews"]
    _call(project, command="decline", candidate=review["id"])
    (project / _USECASES / "zero.md").unlink()
    _review(project)
    assert _document(project)["reviews_declined"] == []


# 保存・削除で、その名前の見直しを外す


def test_save_with_changes_and_delete_drop_reviews_naming_the_definition(project):
    zero = {"description": "d", "type": "論点", "things": [{"name": "存在しない言葉"}], "guide": ""}
    assert _call(project, command="save", name="zero", expected="missing", **zero)["ok"]
    _define(project, "a", ["契約"])
    _define(project, "b", ["本体"])
    _review(project)
    assert len(_document(project)["reviews"]) == 2
    read = _call(project, command="read", name="zero")
    same = _call(project, command="save", name="zero", expected=read["version"], **read["values"])
    assert same["ok"] and not same["changed"] and len(_document(project)["reviews"]) == 2
    changed = read["values"] | {"things": [{"name": "風景"}]}
    assert _call(project, command="save", name="zero", expected=read["version"], **changed)["changed"]
    assert _kinds(project) == [("same_hits", ["a", "b"])]
    version = _call(project, command="read", name="a")["version"]
    assert _call(project, command="delete", name="a", expected=version)["ok"]
    assert _document(project)["reviews"] == []
    assert [e["outcome"] for e in _events(project, "usecase_review_dropped")] == ["dropped", "dropped"]


def test_save_refuses_a_review_id_as_candidate(project):
    _define(project, "zero", ["存在しない言葉"])
    _review(project)
    (review,) = _document(project)["reviews"]
    result = _call(
        project, command="save", name="other", expected="missing", description="d",
        type="論点", things=[{"name": "契約"}], guide="", candidate=review["id"],
    )  # fmt: skip
    assert result["reason"] == "invalid_candidate" and not (project / _USECASES / "other.md").exists()
    assert _call(project, command="decline", candidate="r" + "0" * 12)["reason"] == "candidate_not_found"


# AC-4: 21 個目を拒むときに見直しの名前を添える


def test_ac4_too_many_names_the_reviews(project):
    for i in range(18):
        _define(project, f"u{i:02d}", [f"契約 {i}" if i else "存在しない言葉"])
    _define(project, "u18", ["本体"])
    _define(project, "u19", ["契約"])
    _review(project)
    result = _call(
        project, command="save", name="u20", expected="missing", description="d",
        type="論点", things=[{"name": "契約"}], guide="",
    )  # fmt: skip
    assert result["reason"] == "too_many" and "消してから保存してください" in result["message"]
    assert "見直しの候補：" in result["message"] and "u00（当たりが 0 件）" in result["message"]
    assert "u18・u19（載っている物が同じ）" in result["message"]


def test_ac4_too_many_without_reviews_keeps_the_message(project):
    for i in range(20):
        _define(project, f"u{i:02d}", ["契約"])
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    (project / _TRACK).write_text("{", encoding="utf-8")
    result = _call(
        project, command="save", name="u20", expected="missing", description="d",
        type="論点", things=[{"name": "契約"}], guide="",
    )  # fmt: skip
    assert result["message"] == "定義は 20 個までです。使わない定義を消してから保存してください"


# 今の読み手: reviews の無い古いファイルでも、あるファイルでも同じに動く


def _candidates_file(project: Path, **extra: object) -> str:
    ident = "t" + "a" * 12
    candidate = {"id": ident, "title": "t", "request": "r", "type": "論点", "things": [],
                 "evidence": {"conversations": [{"kind": "k", "key": "sk1-x"}], "count": 3}}  # fmt: skip
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    document = {"format": 2, "read": None, "candidates": [candidate], "declined": []} | extra
    (project / _TRACK).write_text(json.dumps(document), encoding="utf-8")
    return ident


@pytest.mark.parametrize("with_reviews", [False, True])
def test_candidate_readers_work_with_and_without_reviews(project, with_reviews):
    review = {"id": "r" + "b" * 12, "kind": "no_hits", "usecases": [{"name": "x", "title": "t", "sha256": "s"}]}
    extra = {"reviews": [review], "reviews_declined": []} if with_reviews else {}
    ident = _candidates_file(project, **extra)
    result = CliRunner().invoke(cli, ["doberman", "sniff", str(project), "--json"])
    track_status = json.loads(result.output.splitlines()[-1])["payload"]["track"]
    assert track_status["candidates"] == 1
    assert track_status["reviews"] == int(with_reviews)
    assert [proposal["kind"] for proposal in track_status["proposals"]] == (
        ["candidate", "no_hits"] if with_reviews else ["candidate"]
    )
    assert _call(project, command="decline", candidate=ident)["outcome"] == "declined"
    document = _document(project)
    assert document["candidates"] == [] and [d["id"] for d in document["declined"]] == [ident]
    assert document.get("reviews", []) == extra.get("reviews", [])
    ident = _candidates_file(project, **extra)
    saved = _call(
        project, command="save", name="contract", expected="missing", description="d",
        type="論点", things=[{"name": "契約"}], guide="", candidate=ident,
    )  # fmt: skip
    assert saved["candidate"]["outcome"] == "adopted"
    assert _document(project).get("reviews", []) == extra.get("reviews", [])


# AC-5: ログの語彙と、定義の題を出さないこと


def test_ac5_events_are_in_the_vocabulary_and_carry_no_titles(project):
    _define(project, "zero", ["存在しない言葉"])
    (project / _TRACK).parent.mkdir(parents=True, exist_ok=True)
    _review(project)
    (review,) = _document(project)["reviews"]
    _call(project, command="decline", candidate=review["id"])
    _define(project, "zero", ["別の無い言葉"])
    _review(project)
    version = _call(project, command="read", name="zero")["version"]
    _call(project, command="delete", name="zero", expected=version)
    (project / _TRACK).write_text("{", encoding="utf-8")
    _review(project)
    names = {
        json.loads(line)["event"]
        for path in (project / ".doggies/logs").rglob("events.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    }
    stage = {name for name in names if name.startswith(("track_", "usecase_"))}
    assert {"track_reviewed", "usecase_review_dropped", "usecase_candidate_declined", "track_failed"} <= stage
    assert stage <= set(doctor._VOCABULARY)
    assert [e["reason"] for e in _events(project, "track_failed")] == ["review_failed"]
    for event in ("track_reviewed", "usecase_review_dropped", "review_failed"):
        assert event in (doctor.__doc__ or "")
    logs = "".join(path.read_text(encoding="utf-8") for path in (project / ".doggies/logs").rglob("*.jsonl"))
    assert _SECRET not in logs


# 議事録・作業の探し方（#3572）: 当たりは 3 つの対象で数える


def _define_things(project: Path, name: str, things: str) -> None:
    (project / _USECASES).mkdir(parents=True, exist_ok=True)
    text = f"---\ndescription: {name}\ntype: 論点\nthings:\n{things}---\n"
    (project / _USECASES / f"{name}.md").write_text(text, encoding="utf-8")


def _minutes(project: Path, name: str, title: str) -> None:
    path = project / "1_Communication/Minutes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    # 目次に載るのは ID のあるタグだけ（Issue #90）
    path.write_text(f"---\nid: {new_id('minutes')}\ntitle: {title}\ntopics: [{title}]\n---\n本文\n", encoding="utf-8")


def test_minutes_and_work_hits_count_and_the_same_things_form_a_group_across_targets(project):
    _minutes(project, "20261101_1000_定例.md", "週次の定例")
    # 見直しは 3 つの ALL_INDEX.md を読む（Issue #93）。議事録の目次を先に作る
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "minutes", "--limit", "0"])
    assert result.exit_code == 0, result.output
    _define_things(project, "weekly", "  - {name: 週次の定例}\n")
    _define_things(project, "weekly-too", "  - {name: 定例, match: [週次の定例]}\n")
    _define_things(project, "contract", "  - {name: 契約}\n  - {name: 無い語}\n")
    _define_things(project, "work-none", "  - {name: 無い語}\n")
    _review(project)
    assert _kinds(project) == [("no_hits", ["work-none"]), ("same_hits", ["weekly", "weekly-too"])]
    assert _document(project)["reviews"][1]["hits"] == 1


def test_an_unreadable_index_fails_the_review_without_writing(project, tmp_path_factory):
    """読めない ALL_INDEX.md があれば、欠けた一覧で見直しを数えない（Issue #93、sources が例外を投げる）。"""
    _define(project, "zero", ["存在しない言葉"])
    outside = tmp_path_factory.mktemp("outside") / "ALL_INDEX.md"
    outside.write_text("", encoding="utf-8")
    index = project / ".doggies/index/data/ALL_INDEX.md"
    index.unlink()
    index.symlink_to(outside)
    _review(project)
    assert not (project / _TRACK).exists()
    (failed,) = _events(project, "track_failed")
    assert (failed["reason"], failed["detail"]) == ("review_failed", "index_unreadable")
