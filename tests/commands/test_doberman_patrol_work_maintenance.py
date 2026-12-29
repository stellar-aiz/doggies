"""``3_Work/MAINTENANCE.md`` のフォルダ構成で作業を振り分ける ``patrol --target work``（#3574）。

実 LLM は呼ばない。bury の判断の stage（``bury.resolve``）を決まった値を返す偽の backend に差し替え、confined の子の
中（``IN_CONTAINER_ENV``）として走らせる。``TAG.md`` の補完は ``--limit 0`` で呼ばない（判断は ``--judge-limit``）。
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands.doberman import bury, minutes_bury, patrol, stages, work_tags
from doggies.commands.doberman import maintenance as layouts
from doggies.domain.common.ports import TurnResult
from doggies.domain.doberman.maintenance import UNDECIDED
from doggies.services import confinement
from doggies.utils.object_id import new_id
from tests import doberman_index

_WORK = Path("3_Work")
_LAYOUT = """---
folders:
  - name: WS1_営業
    description: 営業改革の作業
  - name: WS2_効率化
    description: 業務効率化の作業
---

営業の作業は WS1_営業、効率化の作業は WS2_効率化 へ。
"""
_SECRET = "本文の印_SECRET"


def _tag(topic: str, report_to: str | None = None) -> str:
    """型の定義に合う作業のタグ（ID と話題。あれば報告対象）。"""
    line = f'report_to: "{report_to}"\n' if report_to else ""
    return f'---\nid: "{new_id("work")}"\n{line}topics: ["{topic}"]\n---\n'


_JUDGE = ("--limit", "0", "--judge-limit", "20")


def _choose(prompt: str) -> dict:
    """1 件の資料（フォルダ構成の後ろ）だけを見て選ぶ。"""
    item = prompt[prompt.index("<<</フォルダ構成") :]
    if "営業" in item:
        return {"folder": "WS1_営業"}
    if "効率化" in item:
        return {"folder": "WS2_効率化"}
    return {"folder": UNDECIDED}


class _Fake:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        assert spec is stages.DOBERMAN_BURY
        return _Session(self)


class _Session:
    def __init__(self, fake: _Fake) -> None:
        self.fake = fake

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.fake.prompts.append(prompt)
        return TurnResult(text="", session_id="sess", structured_output=_choose(prompt))


class _Forbidden(_Fake):
    def resolve(self, spec, *, ctx, backend_name):
        raise AssertionError("LLM must not be called")


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2025, 11, 15))


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    doberman_index.simulate_host(monkeypatch)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    _write(
        tmp_path / _WORK,
        {
            # 直下の作業（TAG.md あり）
            "20251110_0900_売上分析/TAG.md": _tag("営業の売上分析", report_to="営業本部長"),
            "20251110_0900_売上分析/v1/outputs/sales.pptx": "pptx",
            "20251110_0900_売上分析/v1/notes.md": f"{_SECRET} 効率化",
            # 直下の作業（TAG.md なし。成果物の名前で判断する）
            "20251111_1000_工数調査/v1/outputs/効率化_工数.xlsx": "xlsx",
            "20251111_1000_工数調査/v1/memo.md": _SECRET,
            # 月のフォルダの中の作業
            "202510/20251005_0900_計画/TAG.md": _tag("営業計画"),
            "202510/20251005_0900_計画/v1/outputs/plan.md": _SECRET,
            # どれにも当てはまらない作業
            "20251112_0900_雑務/v1/outputs/memo.md": _SECRET,
            # 今日の作業（書き込みの途中でありうる）
            "20251115_0900_営業速報/v1/outputs/flash.md": _SECRET,
            # 一覧のフォルダに既に入っている作業
            "WS1_営業/20250901_0900_既存/v1/outputs/old.md": "old",
            # TAG.md だけを持つ利用者のフォルダ（振り分けの単位にしない）
            "参考資料/TAG.md": _tag("営業の参考資料"),
            "参考資料/x.md": "x",
            # ルーチンの定義
            "Routine/weekly/SKILL.md": "---\nname: weekly\n---\n",
        },
    )
    return tmp_path


def _layout(project: Path, text: str = _LAYOUT) -> None:
    path = project / ".doggies/maintenance/work/MAINTENANCE.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _patrol(project: Path, fake: _Fake, monkeypatch, *args: str, verb: str = "patrol") -> tuple[int, dict]:
    monkeypatch.setattr(bury, "resolve", fake.resolve)
    monkeypatch.setattr(work_tags, "resolve", _Forbidden().resolve)
    result = CliRunner().invoke(
        cli,
        [
            "doberman",
            "patrol",
            str(project),
            *([] if verb == "patrol" else [f"--{verb}"]),
            "--target",
            "work",
            "--json",
            *args,
        ],
    )
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _events(project: Path) -> list[dict]:
    run = sorted((project_logs(project) / "doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _named(project: Path, name: str) -> list[dict]:
    return [event["payload"] for event in _events(project) if event["event"] == name]


def _files(root: Path) -> dict[str, bytes]:
    """``.doggies`` を除くファイルの中身。"""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.relative_to(root).as_posix().startswith(".doggies")
    }


def _inside(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _kept(payload: dict) -> dict[str, str]:
    return {item["path"]: item["reason"] for item in payload["bury"]["kept"]}


# ---------------------------------------------------------------------------
# AC-1・AC-2・AC-3: 振り分けと目次
# ---------------------------------------------------------------------------


def test_ac1_moves_work_folders_whole_and_keeps_bytes(project, monkeypatch):
    _layout(project)
    work = project / _WORK
    before = {
        name: _inside(work / place)
        for name, place in (
            ("売上分析", "20251110_0900_売上分析"),
            ("工数調査", "20251111_1000_工数調査"),
            ("計画", "202510/20251005_0900_計画"),
        )
    }
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0, payload
    assert payload["maintenance"]["outcome"] == "loaded"
    assert payload["bury"]["layout"] == "maintenance"
    assert {(item["from"], item["to"]) for item in payload["bury"]["moved"]} == {
        ("20251110_0900_売上分析", "WS1_営業/20251110_0900_売上分析"),
        ("20251111_1000_工数調査", "WS2_効率化/20251111_1000_工数調査"),
        ("202510/20251005_0900_計画", "WS1_営業/20251005_0900_計画"),
    }
    assert _inside(work / "WS1_営業/20251110_0900_売上分析") == before["売上分析"]
    assert _inside(work / "WS2_効率化/20251111_1000_工数調査") == before["工数調査"]
    assert _inside(work / "WS1_営業/20251005_0900_計画") == before["計画"]
    assert not (work / "20251110_0900_売上分析").exists()
    assert (work / "202510").is_dir()  # 空になった月のフォルダは消さない
    moved = _named(project, "work_buried")
    assert moved and all(event["layout"] == "maintenance" for event in moved)
    assert {event["to_folder"] for event in moved} == {"WS1_営業", "WS2_効率化"}
    assert payload["bury"]["judge"]["judged"] == 4  # 3 件と、当てはまらない 1 件


def test_ac2_ac3_index_lists_works_where_they_are(project, monkeypatch):
    _layout(project)
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    places = (
        "WS1_営業/20251110_0900_売上分析",
        "WS2_効率化/20251111_1000_工数調査",
        "WS1_営業/20251005_0900_計画",
        "WS1_営業/20250901_0900_既存",
    )
    # 目次に載るのは ID のあるタグだけ（Issue #90）。移った先のタグに ID を書けば、移った先の場所で載る
    for place in places:
        (project / _WORK / place / "TAG.md").write_text(f"---\nid: {new_id('work')}\n---\n", encoding="utf-8")
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    listed = doberman_index.paths(project, "work")
    for place in places:
        assert f"3_Work/{place}" in listed
    assert "3_Work/WS1_営業" not in listed  # 一覧のフォルダは作業ではない
    # 一覧のフォルダに既に入っている作業は動かず、走査（補完の対象）に入る
    assert _kept(payload)["WS1_営業"] == "listed_folder"
    assert (project / _WORK / "WS1_営業/20250901_0900_既存/v1/outputs/old.md").is_file()
    layout = layouts.read(project, "work").maintenance
    places = {unit.location for unit in work_tags.scan(project, layout=layout).units}
    assert "3_Work/WS1_営業/20250901_0900_既存/" in places and "3_Work/WS1_営業/" not in places


# ---------------------------------------------------------------------------
# AC-4・決め 3: 一覧に無いフォルダ、TAG.md だけのフォルダ
# ---------------------------------------------------------------------------


def test_ac4_user_folder_stays_and_is_one_work(project, monkeypatch):
    _layout(project)
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    # TAG.md だけを持つフォルダは振り分けの単位にしない（話題に「営業」があっても動かさない）
    assert _kept(payload)["参考資料"] == "user_folder"
    assert (project / _WORK / "参考資料/x.md").is_file()
    layout = layouts.read(project, "work").maintenance
    places = {unit.location for unit in work_tags.scan(project, layout=layout).units}
    assert "3_Work/参考資料/" in places


def test_folder_with_versions_is_a_unit_even_without_date(project, monkeypatch):
    _layout(project)
    _write(project / _WORK, {"営業ふりかえり/v1/outputs/r.md": "r"})
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    assert (project / _WORK / "WS1_営業/営業ふりかえり/v1/outputs/r.md").is_file()


# ---------------------------------------------------------------------------
# AC-5: 当てはまらない作業
# ---------------------------------------------------------------------------


def test_ac5_undecided_stays_and_is_not_asked_again(project, monkeypatch):
    _layout(project)
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    assert _kept(payload)["20251112_0900_雑務"] == "undecided"
    store = json.loads((project / ".doggies/doberman/bury/work.json").read_text(encoding="utf-8"))
    assert UNDECIDED in store["items"].values()
    code, payload = _patrol(project, _Forbidden(), monkeypatch, *_JUDGE)
    assert code == 0
    assert _kept(payload)["20251112_0900_雑務"] == "undecided"
    assert (project / _WORK / "20251112_0900_雑務").is_dir()


# ---------------------------------------------------------------------------
# AC-6: 判断の材料
# ---------------------------------------------------------------------------


def test_ac6_material_is_name_topics_report_to_and_output_names_only(project, monkeypatch):
    """Issue #106 AC-3: 資料はタグの話題と報告対象を持つ。古い形のタグ（``summary``）からは何も読まない。"""
    old = "---\nsummary: 価格改定の概要\n---\n"
    _write(project / _WORK, {"20251113_0900_旧形式/TAG.md": old, "20251113_0900_旧形式/v1/outputs/old.md": _SECRET})
    _layout(project)
    fake = _Fake()
    _patrol(project, fake, monkeypatch, *_JUDGE)
    assert fake.prompts and all(_SECRET not in prompt for prompt in fake.prompts)
    effort = next(prompt for prompt in fake.prompts if "工数調査" in prompt)
    assert "作業の名前: 20251111_1000_工数調査" in effort and "効率化_工数.xlsx" in effort
    assert "話題:" not in effort and "報告対象:" not in effort  # TAG.md が無い
    sales = next(prompt for prompt in fake.prompts if "売上分析" in prompt)
    assert "話題: 営業の売上分析" in sales and "報告対象: 営業本部長" in sales
    assert "sales.pptx" in sales and "# 作業" in sales
    legacy = next(prompt for prompt in fake.prompts if "旧形式" in prompt)
    assert "old.md" in legacy and "価格改定" not in legacy and "概要" not in legacy.split("<<<作業", 1)[-1]
    assert (project / _WORK / "20251113_0900_旧形式/TAG.md").read_text(encoding="utf-8") == old


# ---------------------------------------------------------------------------
# AC-7: 規則に反する MAINTENANCE.md
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("---\nfolders:\n  - name: A\n    description: a\ntarget: ../\n---\n", "schema"),
        ("---\nfolders:\n  - name: Routine\n    description: a\n---\n", "reserved_folder"),
        ("---\nfolders:\n  - name: ../x\n    description: a\n---\n", "invalid_folder_name"),
    ],
)
def test_ac7_rejected_layout_moves_nothing(project, monkeypatch, text, reason):
    _layout(project, text)
    before = _files(project)
    code, payload = _patrol(project, _Forbidden(), monkeypatch, *_JUDGE)
    assert code == 1
    assert payload["maintenance"]["outcome"] == "rejected" and payload["maintenance"]["reason"] == reason
    assert payload["tag"]["outcome"] == "maintenance_rejected"
    assert payload["index"]["reason"] == "maintenance_rejected"
    assert _files(project) == before
    assert _named(project, "maintenance_rejected")[0]["reason"] == reason
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    assert "maintenance_rejected" in result.output and reason in result.output


def test_ac7_host_does_not_start_child_when_rejected(project, monkeypatch):
    _layout(project, "---\nfolders: [\n---\n")
    assert not patrol.needs_llm(project, "work", 20, 20)


# ---------------------------------------------------------------------------
# AC-8: MAINTENANCE.md が無ければ今までと同じ
# ---------------------------------------------------------------------------


def test_ac8_without_layout_dates_rule_is_used(project, monkeypatch):
    code, payload = _patrol(project, _Forbidden(), monkeypatch, "--limit", "0")
    assert code == 0
    assert set(payload) == {"target", "bury", "tag", "index"}
    assert {"layout", "judge"}.isdisjoint(payload["bury"])
    assert (project / _WORK / "202511/20251110_0900_売上分析").is_dir() is False  # 当月は動かさない
    assert (project / _WORK / "202510/20251005_0900_計画").is_dir()
    assert (project / _WORK / "WS1_営業").is_dir()
    # 増えるのは maintenance_loaded（absent）の 1 行だけ。移動のイベントに layout は無い
    assert _named(project, "maintenance_loaded") == [
        _named(project, "maintenance_loaded")[0] | {"target": "work", "outcome": "absent"}
    ]
    assert all("layout" not in event for event in _named(project, "work_bury_completed"))
    assert patrol.dates_on_host(project, "work")


# ---------------------------------------------------------------------------
# AC-9: sniff
# ---------------------------------------------------------------------------


def test_ac9_sniff_counts_pending_judgements_and_changes_nothing(project):
    from doggies.commands.doberman import sniff
    from doggies.services.runlog import RunLog

    _layout(project)
    before = _files(project)
    with RunLog(cwd=project, dog="doberman", run_kind="sniff") as log:
        counts = sniff.collect(project, log)
    work = counts["work"]
    assert work["maintenance"]["outcome"] == "loaded"
    assert work["bury"]["judge"]["remaining"] == 4
    assert work["movable"] == 0
    assert _files(project) == before
    assert not (project / ".doggies/doberman/bury").exists()


# ---------------------------------------------------------------------------
# AC-10・AC-11・決め 2: 関門・Routine・今日の作業
# ---------------------------------------------------------------------------


def test_ac10_destination_exists_is_kept(project, monkeypatch):
    _layout(project)
    _write(project / _WORK, {"WS1_営業/20251110_0900_売上分析/v1/other.md": "other"})
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    assert _kept(payload)["20251110_0900_売上分析"] == "destination_exists"
    assert (project / _WORK / "20251110_0900_売上分析/v1/notes.md").is_file()
    assert (project / _WORK / "WS1_営業/20251110_0900_売上分析/v1/other.md").read_text(encoding="utf-8") == "other"


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_ac10_links_are_not_followed(project, tmp_path_factory, monkeypatch):
    _layout(project)
    outside = tmp_path_factory.mktemp("outside")
    _write(outside, {"20251101_0900_営業外/v1/a.md": "a"})
    (project / _WORK / "20251101_0900_営業外").symlink_to(outside / "20251101_0900_営業外")
    (project / _WORK / "WS2_効率化").symlink_to(outside, target_is_directory=True)
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    kept = _kept(payload)
    assert kept["20251101_0900_営業外"] == "linked_entry"
    assert kept["20251111_1000_工数調査"] == "linked_destination"
    assert sorted(path.name for path in outside.iterdir()) == ["20251101_0900_営業外"]
    for item in payload["bury"]["moved"]:
        assert not item["to"].startswith(("/", "..")) and ".." not in item["to"]


def test_ac11_routine_is_not_work(project, monkeypatch):
    _layout(project)
    code, payload = _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    assert code == 0
    assert _kept(payload)["Routine"] == "routine_definitions"
    assert (project / _WORK / "Routine/weekly/SKILL.md").is_file()
    layout = layouts.read(project, "work").maintenance
    places = {unit.location for unit in work_tags.scan(project, layout=layout).units}
    assert not any(place.startswith("3_Work/Routine") for place in places)


def test_today_work_stays(project, monkeypatch):
    _layout(project)
    fake = _Fake()
    code, payload = _patrol(project, fake, monkeypatch, *_JUDGE)
    assert code == 0
    assert _kept(payload)["20251115_0900_営業速報"] == "current_day"
    assert (project / _WORK / "20251115_0900_営業速報").is_dir()
    assert not any("営業速報" in prompt for prompt in fake.prompts)


# ---------------------------------------------------------------------------
# host と子・dry-run・doctor
# ---------------------------------------------------------------------------


def test_host_asks_child_and_does_not_move_by_date(project, monkeypatch):
    _layout(project)
    assert patrol.needs_llm(project, "work", 0, 20)  # 補完が要らなくても、判断が要れば子を起こす
    assert not patrol.needs_llm(project, "work", 0, 0)
    assert not patrol.dates_on_host(project, "work")
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
    calls: list[list[str]] = []

    def fake_reexec(argv, **_kwargs):
        calls.append(argv)
        return 0

    monkeypatch.setattr(confinement, "reexec_confined", fake_reexec)
    code, _payload = _patrol(project, _Forbidden(), monkeypatch, *_JUDGE)
    assert code == 0 and len(calls) == 1 and "--bury-run" not in calls[0]
    assert (project / _WORK / "20251110_0900_売上分析").is_dir()  # host は動かさない
    assert not (project / ".doggies/doberman/patrol/work-bury.json").exists()


def test_sniff_changes_nothing_and_reports_what_awaits_judgement(project, monkeypatch):
    _layout(project)
    monkeypatch.setattr(bury, "resolve", _Forbidden().resolve)  # 調べるだけの実行は LLM を呼ばない
    before = _files(project)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--sniff", "--target", "work", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output.splitlines()[-1])["payload"]["sniff"]["work"]
    assert payload["bury"]["dry_run"] and payload["bury"]["planned"] == []
    assert _kept(payload)["20251110_0900_売上分析"] == "awaiting_judgement"
    assert _files(project) == before


def test_doctor_reads_work_judgements_and_moves(project, monkeypatch):
    _layout(project)
    _patrol(project, _Fake(), monkeypatch, *_JUDGE)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    assert result.exit_code == 0, result.output
    text = result.output
    for name in ("work_bury_judged", "work_buried", "work_bury_kept", "current_day", "3_Work/WS1_営業"):
        assert name in text
    assert "営業の作業は" not in text and "営業改革の作業" not in text  # 基準・説明の本文は出さない
    assert _SECRET not in text
