"""``doggies roster import``（名簿のフォルダから案件の ``0_KeyContext/team.md`` を作る・#3621）の CLI 試験。

``Path.home()`` と ``HOME`` を tmp に向け、利用者の ``~/.doggies/`` に触れない。名簿のフォルダは案件の外に置く。
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.services import project_registry as pr
from doggies.services import roster
from doggies.services.project_memory import MEMORY_DIR
from tests.link_fixtures import make_dir_link, make_symlink

MEMBERS = (
    '---\ndescription: "自社の概要と人物"\n---\n\n# 株式会社サンプル\n\nAI 戦略コンサルティングの会社。\n\n'
    "## 青木 一\n\n代表。\n\n### 経歴\n\n- 製造業\n\n## 石川 二葉\n\nマネージャー。\n"
)
PARTNER = (
    "# ミナト\n\n協業先。\n\n## 佐藤 花子\n\nパートナー。\n\n## 鈴木 一郎\n\nプリンシパル。\n\n"
    "## 高橋 五月\n\nアナリスト。\n"
)
FREE = "# 業務委託の方々\n\n- 田中 次郎 — 調査担当\n"
P = "partners/ミナト"


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


@pytest.fixture
def people(tmp_path: Path) -> Path:
    folder = tmp_path / "portal" / "people"
    (folder / "partners").mkdir(parents=True)
    (folder / "members.md").write_text(MEMBERS, encoding="utf-8")
    (folder / "partners" / "ミナト.md").write_text(PARTNER, encoding="utf-8")
    (folder / "partners" / "subcontracts.md").write_text(FREE, encoding="utf-8")
    return folder


@pytest.fixture
def project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "0_KeyContext").mkdir(parents=True)
    (proj / "0_KeyContext" / "charter.md").write_text("# 憲章\n", encoding="utf-8")
    pr.add_project(proj)
    return proj.resolve()


def _run(project: Path, people: Path, *args: str):
    result = CliRunner().invoke(
        cli, ["roster", "import", str(people), "--dir", str(project), "--json", *args], catch_exceptions=False
    )
    payload = next(
        json.loads(line)["payload"] for line in result.output.splitlines() if '"event": "roster_imported"' in line
    )
    return result.exit_code, payload


def _team(project: Path) -> str:
    return (project / "0_KeyContext" / "team.md").read_text(encoding="utf-8")


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def _selected(payload: dict) -> dict[str, list[str] | bool]:
    return {
        b["unit"]: [p["name"] for p in b["people"] if p["selected"]] if b["people"] else b["selected"]
        for b in payload["bundles"]
    }


def test_roster_is_a_top_level_group_with_import_only() -> None:
    """名簿の動詞は `roster import` だけ（一覧は --dry-run が兼ねる）。"""
    group = cli.commands["roster"]
    assert isinstance(group, click.Group) and set(group.commands) == {"import"}


def test_first_import_creates_team_with_everyone(project: Path, people: Path) -> None:
    """AC-1 / AC-7 / AC-10: team.md が無ければ全員で作る。名簿には書かず、共有メモリにも書かない。"""
    before = _snapshot(people)
    code, payload = _run(project, people)
    assert (code, payload["state"], payload["result"]) == (0, "absent", "created")
    team = _team(project)
    header = "---\nroster:\n  members:\n  - 青木 一\n  - 石川 二葉\n  partners/subcontracts: []\n  partners/ミナト:\n"
    assert team.startswith(header)  # 先頭に、選んだ束と人の記録
    assert "\n---\n\n> このファイルは、名簿から取り込んだ「こちら側」" in team
    assert "\n# 自社\n" in team and "\n# ミナト\n" in team and "\n# subcontracts\n" in team
    assert roster.read_selection(team) == {
        "members": frozenset({"青木 一", "石川 二葉"}),
        "partners/subcontracts": frozenset(),
        P: frozenset({"佐藤 花子", "鈴木 一郎", "高橋 五月"}),
    }
    assert "## 株式会社サンプル" in team and "AI 戦略コンサルティングの会社。" in team  # 概要（見出しは 1 段下がる）
    assert "### 青木 一" in team and "#### 経歴" in team and "### 高橋 五月" in team
    assert "田中 次郎 — 調査担当" in team  # ## の無い束はファイル全体
    assert "description:" not in team  # 名簿の frontmatter は写さない
    assert _snapshot(people) == before
    assert not (project / MEMORY_DIR).exists()
    assert payload["bytes"] == len(team.encode("utf-8"))


def test_only_picks_bundles_and_people(project: Path, people: Path) -> None:
    """AC-2: 束だけならその全員、`束:人` ならその人だけ。選ばなかった人と束は入らない。"""
    code, payload = _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    assert (code, payload["result"]) == (0, "created")
    team = _team(project)
    assert "### 青木 一" in team and "### 石川 二葉" in team
    assert "## ミナト" in team and "### 佐藤 花子" in team
    assert "鈴木 一郎" not in team and "高橋 五月" not in team and "田中 次郎" not in team
    assert _selected(payload) == {"members": ["青木 一", "石川 二葉"], P: ["佐藤 花子"], "partners/subcontracts": False}


def test_repeat_is_unchanged_and_keeps_previous_selection(project: Path, people: Path) -> None:
    """AC-3 / AC-5 / AC-15: 同じ操作は何も変えない。`--only` を省くと前回の人だけ。増えた人は未選択で「同じ」のまま。"""
    _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    first = _team(project)
    code, payload = _run(project, people)
    assert (code, payload["state"], payload["result"]) == (0, "same", "unchanged")
    assert _team(project) == first

    with (people / "partners" / "ミナト.md").open("a", encoding="utf-8") as stream:
        stream.write("\n## 新人 六花\n\n入社した。\n")
    code, payload = _run(project, people, "--dry-run")
    assert (code, payload["state"], payload["result"]) == (0, "same", "dry_run")
    bundle = next(b for b in payload["bundles"] if b["unit"] == P)
    assert {"name": "新人 六花", "key": f"{P}:新人 六花", "selected": False} in bundle["people"]
    assert (bundle["selected_count"], bundle["total"]) == (1, 4)
    assert payload["missing"] == []


def test_changed_roster_needs_yes(project: Path, people: Path) -> None:
    """AC-4 / AC-5 / AC-6: 名簿を直すと「違う」。--yes が無ければ置き換えず終了コード 1、--yes で前回の人のまま置換。"""
    _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    first = _team(project)
    (people / "members.md").write_text(MEMBERS.replace("代表。", "代表取締役。"), encoding="utf-8")
    assert _team(project) == first  # 名簿を直しただけでは案件は変わらない

    code, payload = _run(project, people, "--dry-run")
    assert (code, payload["state"], payload["result"]) == (0, "differs", "dry_run")
    assert _team(project) == first

    code, payload = _run(project, people)
    assert (code, payload["state"], payload["result"]) == (1, "differs", "not_replaced")
    assert _team(project) == first

    code, payload = _run(project, people, "--yes")
    assert (code, payload["result"]) == (0, "replaced")
    team = _team(project)
    assert "代表取締役。" in team and "### 佐藤 花子" in team
    assert "鈴木 一郎" not in team and "田中 次郎" not in team


def test_renamed_person_is_reported_missing_and_dropped_on_yes(project: Path, people: Path) -> None:
    """AC-16: 前回選んだ人の見出しを名簿で書き換えると、見つからない人として返り、--yes で team.md から消える。"""
    _run(project, people, "--only", f"{P}:佐藤 花子", "--only", f"{P}:鈴木 一郎")
    (people / "partners" / "ミナト.md").write_text(PARTNER.replace("## 鈴木 一郎", "## 鈴木 壱郎"), encoding="utf-8")
    code, payload = _run(project, people, "--dry-run")
    assert (code, payload["state"]) == (0, "differs")
    assert payload["missing"] == [{"unit": P, "name": "鈴木 一郎"}]
    code, payload = _run(project, people, "--yes")
    assert (code, payload["result"]) == (0, "replaced")
    assert "鈴木" not in _team(project) and "### 佐藤 花子" in _team(project)


def test_hand_edited_body_does_not_change_the_recorded_selection(project: Path, people: Path) -> None:
    """選択は先頭の記録から読む。案件側で本文の節を消しても選択は変わらず、「違う」と出て、置き換えると戻る。"""
    _run(project, people, "--only", f"{P}:佐藤 花子", "--only", f"{P}:鈴木 一郎")
    team = project / "0_KeyContext" / "team.md"
    original = team.read_text(encoding="utf-8")
    edited = original.replace("### 鈴木 一郎\n\nプリンシパル。\n", "")
    assert edited != original
    team.write_text(edited, encoding="utf-8")
    code, payload = _run(project, people, "--dry-run")
    assert payload["state"] == "differs" and _selected(payload)[P] == ["佐藤 花子", "鈴木 一郎"]
    assert payload["missing"] == []
    code, payload = _run(project, people, "--yes")
    assert (code, payload["result"]) == (0, "replaced") and team.read_text(encoding="utf-8") == original


def test_removed_bundle_is_reported_missing(project: Path, people: Path) -> None:
    """前回選んだ束が名簿から消えたら、束ごと見つからない扱いにして、--yes のときだけ外す。"""
    _run(project, people)
    (people / "partners" / "subcontracts.md").unlink()
    code, payload = _run(project, people, "--dry-run")
    assert payload["state"] == "differs" and payload["missing"] == [{"unit": "partners/subcontracts", "name": None}]
    assert "田中 次郎" in _team(project)


def test_duplicate_heading_makes_only_that_bundle_unreadable(project: Path, people: Path) -> None:
    """AC-17: 同じ束に同じ見出しが 2 つあれば、その束だけ読めない扱いになり、ほかは取り込める。"""
    (people / "partners" / "ミナト.md").write_text(PARTNER + "\n## 佐藤 花子\n\n別人。\n", encoding="utf-8")
    code, payload = _run(project, people)
    assert (code, payload["result"]) == (0, "created")
    broken = next(b for b in payload["bundles"] if b["unit"] == P)
    assert broken["error"] == "duplicate_heading" and broken["selected"] is False and broken["people"] == []
    assert "ミナト" not in _team(project) and "### 青木 一" in _team(project)
    code, payload = _run(project, people, "--only", P)
    assert (code, payload["result"], payload["reason"]) == (1, "failed", "duplicate_heading")


@pytest.mark.parametrize(
    ("only", "reason"),
    [
        ("partners/無い", "unit_not_found"),
        (f"{P}:誰か", "person_not_found"),
        ("partners/subcontracts:田中", "person_not_found"),
        ("部門/営業", "invalid_unit"),
        (f"{P}:", "invalid_unit"),
    ],
)
def test_only_must_point_at_the_roster(project: Path, people: Path, only: str, reason: str) -> None:
    code, payload = _run(project, people, "--only", only)
    assert (code, payload["result"], payload["reason"]) == (1, "failed", reason)
    assert not (project / "0_KeyContext" / "team.md").exists()


def test_rejects_folders_that_are_not_rosters(project: Path, people: Path, tmp_path: Path) -> None:
    """AC-8: 名簿の無いフォルダ・リンクのフォルダ・登録されていない案件は、team.md を書かずに理由付きで失敗する。"""
    empty = tmp_path / "empty"
    empty.mkdir()
    link = tmp_path / "link"
    make_dir_link(link, people)
    for folder, reason in (
        (empty, "roster_not_found"),
        (tmp_path / "nowhere", "roster_not_found"),
        (link, "symlink_rejected"),
    ):
        code, payload = _run(project, folder)
        assert (code, payload["result"], payload["reason"]) == (1, "failed", reason)
    stray = tmp_path / "stray"
    stray.mkdir()
    code, payload = _run(stray, people)
    assert (code, payload["reason"]) == (1, "project_not_registered")
    assert not (stray / "0_KeyContext").exists() and not (stray / ".doggies").exists()
    assert not (project / "0_KeyContext" / "team.md").exists()


def test_roster_through_a_linked_ancestor_is_read(project: Path, people: Path, tmp_path: Path) -> None:
    """同期フォルダへ別名のリンクを張る使い方（祖先がリンク）は通す。"""
    alias = tmp_path / "alias"
    make_dir_link(alias, people.parent)
    code, payload = _run(project, alias / "people")
    assert (code, payload["result"]) == (0, "created")


def test_too_large_team_is_not_written(project: Path, people: Path) -> None:
    """AC-8: team.md の上限を超える選択は書かない。"""
    (people / "partners" / "subcontracts.md").write_text("あ" * (roster.MAX_TEAM_BYTES // 3 + 1), encoding="utf-8")
    code, payload = _run(project, people)
    assert (code, payload["result"], payload["reason"]) == (1, "failed", "team_too_large")
    assert not (project / "0_KeyContext" / "team.md").exists()


def test_linked_or_unreadable_units_are_reported(project: Path, people: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("# 外\n", encoding="utf-8")
    make_symlink(people / "partners" / "link.md", outside)
    (people / "partners" / "sjis.md").write_bytes("自社".encode("shift_jis"))
    (people / "partners" / "._ミナト.md").write_text("x", encoding="utf-8")  # 同期が置く隠しファイルは名簿ではない
    code, payload = _run(project, people)
    errors = {b["unit"]: b.get("error") for b in payload["bundles"]}
    assert code == 0 and errors["partners/link"] == "symlink_rejected" and errors["partners/sjis"] == "invalid_encoding"
    assert not any("._" in unit for unit in errors)
    assert "外" not in _team(project)


def test_team_not_written_by_import_has_no_previous_selection(project: Path, people: Path) -> None:
    """取り込みが作っていない team.md は「違う」。前回の選択は無いので、全員が対象になる。"""
    team = project / "0_KeyContext" / "team.md"
    foreign = "---\nroster: 手で書いた\n---\n# 自社（members）\n\n手で書いたメモ。\n### 誰か\n"
    team.write_text(foreign, encoding="utf-8")
    code, payload = _run(project, people)
    assert (code, payload["state"], payload["result"]) == (1, "differs", "not_replaced")
    assert _selected(payload)["members"] == ["青木 一", "石川 二葉"] and payload["missing"] == []
    assert "手で書いたメモ" in team.read_text(encoding="utf-8")


def test_team_file_must_be_a_plain_file(project: Path, people: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("外\n", encoding="utf-8")
    make_symlink(project / "0_KeyContext" / "team.md", outside)
    code, payload = _run(project, people, "--yes")
    assert (code, payload["reason"]) == (1, "symlink_rejected")
    assert outside.read_text(encoding="utf-8") == "外\n"


def test_selection_round_trips_through_awkward_text(project: Path, tmp_path: Path) -> None:
    """team.md は同じ名簿と選択からいつも同じバイト列になり、作った team.md から選択を読み戻せる。"""
    folder = tmp_path / "awkward"
    (folder / "partners").mkdir(parents=True)
    nfd = unicodedata.normalize("NFD", "ガバナンス")
    members = "\ufeff# 自社\r\n\r\n```md\r\n## フェンスの中は人ではない\r\n```\r\n\r\n"
    members += "## 青木: 一 ##\r\n本文\r\n### 小見出し\r\n"
    (folder / "members.md").write_bytes(members.encode("utf-8"))
    (folder / "partners" / f"{nfd}.md").write_text(
        "## 最後の人\n\n```\n閉じていないフェンス\n## これも本文\n", encoding="utf-8"
    )
    (folder / "partners" / "自社.md").write_text("## 同じ呼び名の束\n\nx\n", encoding="utf-8")
    code, payload = _run(
        project, folder, "--only", "members:青木: 一", "--only", "partners/ガバナンス", "--only", "partners/自社"
    )
    assert (code, payload["result"]) == (0, "created")
    team = _team(project)
    assert "\r" not in team and "﻿" not in team
    assert "### 青木: 一\n" in team and "#### 小見出し" in team and "## フェンスの中は人ではない" in team
    assert roster.read_selection(team) == {
        "members": frozenset({"青木: 一"}),
        "partners/ガバナンス": frozenset({"最後の人"}),
        "partners/自社": frozenset({"同じ呼び名の束"}),
    }
    code, payload = _run(project, folder)
    assert (code, payload["state"], payload["result"]) == (0, "same", "unchanged")


def test_bundle_names_may_contain_parentheses(project: Path, people: Path) -> None:
    """束の名前に括弧は使える（選択は見出しではなく先頭の記録から読む）。先頭が `_` の名前は使えない。"""
    (people / "partners" / "株式会社A（旧B）.md").write_text("## 森 七海\n\n担当。\n", encoding="utf-8")
    (people / "partners" / "_下書き.md").write_text("x\n", encoding="utf-8")
    code, payload = _run(project, people, "--only", "partners/株式会社A（旧B）:森 七海")
    assert (code, payload["result"]) == (0, "created") and "\n# 株式会社A（旧B）\n" in _team(project)
    assert next(b for b in payload["bundles"] if b["unit"] == "partners/_下書き")["error"] == "invalid_name"
    code, payload = _run(project, people)
    assert (code, payload["state"]) == (0, "same")
    assert _selected(payload)["partners/株式会社A（旧B）"] == ["森 七海"]


def test_runlog_names_bundles_but_not_people_or_text(project: Path, people: Path) -> None:
    """AC-11: RunLog に名簿のフォルダ・束の名前・結果・バイト数があり、人の名前と本文が無い。"""
    _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    logs = list((project_logs(project) / "project").glob("*roster-import*/*"))
    text = "\n".join(p.read_text(encoding="utf-8") for p in logs if p.is_file())
    assert "roster_import" in text and '"created"' in text and P in text
    event = next(json.loads(line) for line in text.splitlines() if '"roster_import"' in line and '"bundles"' in line)
    fields = event.get("payload", event)
    assert {"unit": P, "selected": 1, "total": 3, "error": None} in fields["bundles"] and fields["bytes"] > 0
    assert fields["roster_dir"] == str(people)  # 文字列の探索だと、JSON が区切りを二重にする Windows で見つからない
    for secret in ("佐藤", "青木", "代表", "AI 戦略"):
        assert secret not in text


def test_text_output_lists_people_and_state(project: Path, people: Path) -> None:
    result = CliRunner().invoke(
        cli, ["roster", "import", str(people), "--dir", str(project), "--dry-run"], catch_exceptions=False
    )
    assert result.exit_code == 0
    assert (
        "members  2 / 2 人" in result.output
        and "[x] 青木 一" in result.output
        and "team.md はまだありません" in result.output
    )


def test_previously_selected_bundle_that_is_unreadable_is_not_dropped(project: Path, people: Path) -> None:
    """前回選んだ束がいま読めないときは、見つからない扱いにせず、置き換えない。名簿を直せば元の選択のまま戻る。"""
    _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    first = _team(project)
    partner = people / "partners" / "ミナト.md"
    partner.write_text(PARTNER + "\n## 佐藤 花子\n\n書き間違い。\n", encoding="utf-8")
    for args in (("--dry-run",), ("--yes",)):
        code, payload = _run(project, people, *args)
        assert (code, payload["result"], payload["reason"]) == (1, "failed", "selected_bundle_unreadable")
        assert (
            payload["missing"] == []
            and next(b for b in payload["bundles"] if b["unit"] == P)["error"] == "duplicate_heading"
        )
    assert _team(project) == first
    partner.write_text(PARTNER, encoding="utf-8")
    code, payload = _run(project, people)
    assert (code, payload["state"], _selected(payload)[P]) == (0, "same", ["佐藤 花子"])


def test_unreadable_bundle_can_be_left_out_by_choosing_explicitly(project: Path, people: Path) -> None:
    _run(project, people, "--only", "members", "--only", f"{P}:佐藤 花子")
    (people / "partners" / "ミナト.md").write_text(PARTNER + "\n## 佐藤 花子\n", encoding="utf-8")
    code, payload = _run(project, people, "--yes", "--only", "members")
    assert (code, payload["result"]) == (0, "replaced") and "ミナト" not in _team(project)


def test_people_added_to_a_bundle_imported_as_a_whole_are_not_selected(project: Path, people: Path) -> None:
    """見出しの無い束を束ごと取り込んだ後で名簿に見出しができても、その人たちは自動では入らない。"""
    _run(project, people, "--only", "members", "--only", "partners/subcontracts")
    assert "田中 次郎" in _team(project)
    (people / "partners" / "subcontracts.md").write_text(
        "# 業務委託\n\n## 田中 次郎\n\n調査。\n\n## 山本 四季\n\n資料。\n", encoding="utf-8"
    )
    code, payload = _run(project, people, "--dry-run")
    bundle = next(b for b in payload["bundles"] if b["unit"] == "partners/subcontracts")
    assert (payload["state"], bundle["selected"], bundle["selected_count"], bundle["total"]) == ("differs", False, 0, 2)
    assert payload["missing"] == [] and _selected(payload)["members"] == ["青木 一", "石川 二葉"]


def test_file_that_cannot_be_opened_is_one_unreadable_bundle(project: Path, people: Path, monkeypatch) -> None:
    """開けないファイルが 1 つあっても、その束だけ読めない扱いになり、ほかは取り込める。"""
    real = roster._read

    def locked(path: Path, *args):
        if path.name == "ミナト.md":
            raise PermissionError(13, "locked")
        return real(path, *args)

    monkeypatch.setattr(roster, "_read", locked)
    code, payload = _run(project, people)
    assert (code, payload["result"]) == (0, "created")
    assert next(b for b in payload["bundles"] if b["unit"] == P)["error"] == "PermissionError"
    assert "### 青木 一" in _team(project) and "ミナト" not in _team(project)


def test_first_import_with_no_readable_bundle_says_so(project: Path, tmp_path: Path) -> None:
    folder = tmp_path / "sjis"
    folder.mkdir()
    (folder / "members.md").write_bytes("自社".encode("shift_jis"))
    code, payload = _run(project, folder)
    assert (code, payload["result"], payload["reason"]) == (1, "failed", "no_readable_bundle")
    assert payload["bundles"][0]["error"] == "invalid_encoding"


def test_empty_frontmatter_is_not_copied(project: Path, tmp_path: Path) -> None:
    folder = tmp_path / "empty-header"
    folder.mkdir()
    (folder / "members.md").write_text("---\n---\n# 題\n\n概要。\n\n## 青木 一\n\n代表。\n", encoding="utf-8")
    code, payload = _run(project, folder)
    assert (code, payload["result"], payload["bundles"][0]["description"]) == (0, "created", "題")
    body = _team(project).split("\n---\n", 1)[1]
    assert "---" not in body and "## 題" in body
