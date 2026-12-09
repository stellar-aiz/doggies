"""``patrol --target data`` が書くユースケースの目次 ``.doggies/index/{usecase}_INDEX*.md``（#3351）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import data_tags, doctor, stages
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement

_DATA = Path("2_Data")
_INDEX = Path(".doggies/index")
_USECASES = Path(".doggies/doberman/definitions/usecases")
_CONTRACT = "20261101_契約/"
_MEMO = "20261102_資料/"
_OTHER = "20261103_写真/"
_DEFINITION = (
    "---\ndescription: 契約の条件を確かめるときに見る物\ntype: 論点\nthings:\n  - {name: 契約, match: [覚書]}\n"
    "---\n契約書の本体は PDF が多い。\n"
)


class _Fake:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        assert spec is stages.DOBERMAN_TAG_DATA_FOLDER
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        # 話題はフォルダの中の名前から（覚書の写しのフォルダは、場所ではなくタグの値で当たる、Issue #90 D5）
        # Issue #93 から目次は話題の完全一致で集めるので、契約のフォルダにも話題「契約」を付ける
        topics = [word for word in ("契約", "覚書", "風景") if word in prompt] or ["資料"]
        return TurnResult(text="", session_id="s", structured_output={"topics": topics})


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    for folder, name in ((_CONTRACT, "本体.md"), (_MEMO, "覚書の写し.md"), (_OTHER, "風景.md")):
        (tmp_path / _DATA / folder).mkdir(parents=True)
        (tmp_path / _DATA / folder / name).write_text(f"# {name}\n本文\n", encoding="utf-8")
    _define(tmp_path, "contract", _DEFINITION)
    return tmp_path


def _define(project: Path, name: str, text: str) -> None:
    (project / _USECASES).mkdir(parents=True, exist_ok=True)
    (project / _USECASES / f"{name}.md").write_text(text, encoding="utf-8")


def _patrol(project: Path, monkeypatch, *args: str, fake: _Fake | None = None) -> tuple[int, dict]:
    monkeypatch.setattr(data_tags, "resolve", (fake or _Fake()).resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data", "--json", *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _run(project: Path) -> Path:
    return sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]


def _events(project: Path) -> list[dict]:
    lines = (_run(project) / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [{"event": entry["event"], **entry["payload"]} for entry in map(json.loads, lines)]


def _rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith('- {"id": "data_')]


def _at(line: str, *folders: str) -> bool:
    """目次の行の場所が ``2_Data/{folder}``（末尾の ``/`` を除く）のどれかか。"""
    return json.loads(line.removeprefix("- "))["path"] in {f"2_Data/{folder.rstrip('/')}" for folder in folders}


def _all_index(project: Path) -> list[str]:
    return _rows("".join(p.read_text(encoding="utf-8") for p in sorted((project / _INDEX / "data").glob("*.md"))))


def _usecases(payload: dict) -> dict:
    return payload["index"]["usecases"]


def test_ac1_folders_with_either_word_are_listed_with_the_all_index_line(project, monkeypatch):
    code, payload = _patrol(project, monkeypatch)
    assert code == 0
    text = (project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8")
    expected = [line for line in _all_index(project) if _at(line, _CONTRACT, _MEMO)]
    assert len(expected) == 2 and _rows(text) == expected
    assert "\nhits: 2\n" in text
    (entry,) = _usecases(payload)["definitions"]
    assert entry == {"usecase": "contract", "outcome": "written", "reason": None, "hits": 2}


def test_ac5_ac6_rerun_keeps_bytes_and_an_added_folder_costs_only_its_own_calls(project, monkeypatch):
    _patrol(project, monkeypatch)
    before = (project / _INDEX / "contract_INDEX.md").read_bytes()
    code, payload = _patrol(project, monkeypatch, fake=(fake := _Fake()))
    assert code == 0 and fake.prompts == []
    assert (project / _INDEX / "contract_INDEX.md").read_bytes() == before
    assert _usecases(payload)["definitions"][0]["outcome"] == "unchanged"

    added = "20261104_追加/"
    (project / _DATA / added).mkdir()
    (project / _DATA / added / "契約の別紙.md").write_text("# 別紙\n", encoding="utf-8")
    code, payload = _patrol(project, monkeypatch, fake=(fake := _Fake()))
    assert code == 0 and len(fake.prompts) == 1  # 足したフォルダ 1 件だけ
    assert all(added.rstrip("/") in prompt for prompt in fake.prompts)
    assert len(_rows((project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8"))) == 3


def test_limit_zero_writes_the_index_without_calling_the_llm(project, monkeypatch):
    _patrol(project, monkeypatch)
    _define(project, "photos", "---\ndescription: 写真\ntype: 論点\nthings:\n  - {name: 風景}\n---\n")
    code, _ = _patrol(project, monkeypatch, "--limit", "0", fake=(fake := _Fake()))
    assert code == 0 and fake.prompts == []
    assert _rows((project / _INDEX / "photos_INDEX.md").read_text(encoding="utf-8")) == [
        line for line in _all_index(project) if _at(line, _OTHER)
    ]


def test_dry_run_writes_no_usecase_index(project, monkeypatch):
    code, _ = _patrol(project, monkeypatch, "--dry-run")
    assert code == 0 and not (project / _INDEX / "contract_INDEX.md").exists()


def _old_page(project: Path) -> None:
    """分けていたころに patrol が書いた contract の続きのページ（生成の印つき）。"""
    (project / _INDEX / "contract_INDEX_2.md").write_text(
        "---\ngenerated_by: doggies doberman\nusecase: contract\nhits: 2\npage: 2\n---\n\n- 2_Data/古い/\n",
        encoding="utf-8",
    )


def test_ac3_many_hits_go_into_one_file_and_old_pages_are_left_alone(project, monkeypatch):
    """#11 AC-3: ユースケースの目次も分けない。以前の続きのページは消さない（#20）。"""
    for n in range(300):
        folder = project / "2_Data" / f"20260101_契約書の写し{n:03d}"
        folder.mkdir()
        (folder / "memo.md").write_text("x", encoding="utf-8")
    _patrol(project, monkeypatch, "--limit", "1000")
    _old_page(project)
    code, _ = _patrol(project, monkeypatch)
    names = sorted(p.name for p in (project / _INDEX).glob("contract_INDEX*.md"))
    assert code == 0 and names == ["contract_INDEX.md", "contract_INDEX_2.md"]
    text = (project / _INDEX / "contract_INDEX.md").read_bytes()
    assert len(text) > 32_000 and len(_rows(text.decode())) >= 300
    assert not [e for e in _events(project) if e["event"] == "usecase_index_removed"]


def test_ac8_no_hits_still_writes_the_index(project, monkeypatch):
    _define(project, "none", "---\ndescription: 無い物\ntype: 論点\nthings:\n  - {name: 存在しない言葉}\n---\n")
    _patrol(project, monkeypatch)
    text = (project / _INDEX / "none_INDEX.md").read_text(encoding="utf-8")
    assert "\nhits: 0\n" in text and "## 存在しない言葉\n\n当たりは 0 件。\n" in text and _rows(text) == []


def test_ac9_a_rejected_definition_keeps_its_index_and_logs_only_names(project, monkeypatch):
    _patrol(project, monkeypatch)
    secret = "秘密の取引先名"
    _define(project, "contract", _DEFINITION.replace("description:", f"note: {secret}\ndescription:"))
    _define(project, "photos", "---\ndescription: 写真\ntype: 論点\nthings:\n  - {name: 風景}\n---\n")
    before = (project / _INDEX / "contract_INDEX.md").read_bytes()
    code, payload = _patrol(project, monkeypatch)
    assert code == 0
    assert (project / _INDEX / "contract_INDEX.md").read_bytes() == before
    assert (project / _INDEX / "photos_INDEX.md").is_file()
    rejected = [e for e in _events(project) if e["event"] == "usecase_definition_rejected"]
    assert [(e["usecase"], e["reason"], e["keyword"], e["location"]) for e in rejected] == [
        ("contract", "schema", "additionalProperties", "note")
    ]
    raw = (_run(project) / "events.jsonl").read_text(encoding="utf-8")
    assert secret not in raw and "契約の条件" not in raw and "覚書" not in raw
    report = doctor.inspect_run(project, _run(project))
    assert "usecase_definition_rejected" in report["failures"]
    assert {e["event"] for e in _events(project)} <= set(doctor._VOCABULARY)


def test_rejections_are_shown_to_the_user(project, monkeypatch):
    _define(project, "bad", "---\ndescription: d\nfind:\n  - target: data\n    none: [甲]\n---\n")
    monkeypatch.setattr(data_tags, "resolve", _Fake().resolve)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data"])
    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert "ユースケースの目次 .doggies/index/contract_INDEX.md: 当たった 2 件（書き込みました）" in lines
    assert (
        "ユースケースの定義 .doggies/doberman/definitions/usecases/bad.md を使えません: find（古い形の定義です。"
        "今は find の条件ではなく、type と things（物の名前と当てる言葉）で書きます。"
        "消すか、Doberman の会話で作り直してください）。この目次は変えていません。"
    ) in lines


def test_ac10_removed_definition_removes_only_marked_indexes(project, monkeypatch):
    _patrol(project, monkeypatch)
    (project / _INDEX / "mine_INDEX.md").write_text("# 人が書いた\n", encoding="utf-8")
    (project / _INDEX / "notes.md").write_text("メモ\n", encoding="utf-8")
    data_pages = {p.name: p.read_bytes() for p in (project / _INDEX / "data").iterdir()}
    (project / _USECASES / "contract.md").unlink()
    code, payload = _patrol(project, monkeypatch)
    assert code == 0 and not (project / _INDEX / "contract_INDEX.md").exists()
    assert _usecases(payload)["removed"] == [".doggies/index/contract_INDEX.md"]
    assert (project / _INDEX / "mine_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"
    assert (project / _INDEX / "notes.md").is_file()
    assert {p.name: p.read_bytes() for p in (project / _INDEX / "data").iterdir()} == data_pages


def test_ac10_an_unmarked_file_with_the_same_name_is_not_overwritten(project, monkeypatch):
    (project / _INDEX).mkdir(parents=True)
    (project / _INDEX / "contract_INDEX.md").write_text("# 人が書いた\n", encoding="utf-8")
    code, payload = _patrol(project, monkeypatch)
    assert code == 0 and _usecases(payload)["definitions"][0]["outcome"] == "refused_unmarked"
    assert (project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"
    (project / _USECASES / "contract.md").unlink()
    _patrol(project, monkeypatch)
    assert (project / _INDEX / "contract_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"


def test_ac11_names_and_counts_are_rejected_by_reason(project, monkeypatch):
    _define(project, "契約", _DEFINITION)
    for number in range(20):
        _define(project, f"u{number:02d}", "---\ndescription: d\ntype: 論点\nthings:\n  - {name: 甲}\n---\n")
    code, payload = _patrol(project, monkeypatch)
    reasons = {entry["usecase"]: entry.get("reason") for entry in _usecases(payload)["definitions"]}
    assert code == 0 and reasons["契約"] == "invalid_name" and reasons["u19"] == "too_many"
    assert sum(entry["outcome"] != "rejected" for entry in _usecases(payload)["definitions"]) == 20
    invalid = [
        e for e in _events(project) if e["event"] == "usecase_definition_rejected" and e["reason"] == "invalid_name"
    ]
    assert [e["usecase"] for e in invalid] == [None]


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_unreadable_definitions_folder_removes_nothing(project, monkeypatch, tmp_path_factory):
    _patrol(project, monkeypatch)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (project / _USECASES / "contract.md").rename(elsewhere / "contract.md")
    (project / _USECASES).rmdir()
    (project / _USECASES).symlink_to(elsewhere, target_is_directory=True)
    (elsewhere / "contract.md").unlink()
    code, payload = _patrol(project, monkeypatch)
    assert code == 0 and _usecases(payload)["outcome"] == "unreadable"
    assert (project / _INDEX / "contract_INDEX.md").is_file()


def test_ac12_reframe_reads_the_usecase_index_first():
    """先に探し方ごとの目次の題を見て、足りなければデータ・議事録・作業の一覧を検索する（#3572）。

    言い回しではなくパスと順序だけを照合する（#3713。Husky は ``test_husky_chat_prompt_rules.py``、#3681）。
    """
    text = (Path(__file__).resolve().parents[2] / "core/dogs/doberman/reframe.md").read_text(encoding="utf-8")
    first = text.index("`*_INDEX.md`")
    assert first < text.index("`^# `", first) < text.index("`.doggies/index/data/ALL_INDEX.md`")  # #3719
    for target in ("data", "minutes", "work"):
        assert first < text.index(f"`.doggies/index/{target}/ALL_INDEX.md`"), target
    assert "definitions/usecases" not in text


def test_one_search_lists_the_title_of_every_usecase_index(project, monkeypatch):
    """指示文の読み方（直下の ``*_INDEX.md`` を ``^# `` で検索）で、各目次の名前と題がそろう（#3719）。

    以前の続きのページ（残っていても）と配下の ``ALL_INDEX.md`` は入らない。
    """
    _define(project, "memo", _DEFINITION.replace("契約の条件を確かめるときに見る物", "資料の写しを探す物"))
    _patrol(project, monkeypatch)
    _old_page(project)
    assert (project / _INDEX / "contract_INDEX_2.md").is_file() and (project / _INDEX / "data/ALL_INDEX.md").is_file()
    found = sorted(
        (page.name, line)
        for page in (project / _INDEX).glob("*_INDEX.md")
        for line in page.read_text(encoding="utf-8").splitlines()
        if line.startswith("# ")
    )
    assert found == [
        ("contract_INDEX.md", "# 契約の条件を確かめるときに見る物"),
        ("memo_INDEX.md", "# 資料の写しを探す物"),
    ]
