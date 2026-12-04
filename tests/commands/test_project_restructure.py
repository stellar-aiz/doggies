"""``project import --restructure`` の機構テスト（#1906）。

**LLM の分類品質は検証対象ではない**（Issue #1906「検証方針」）。backend は
``ScriptedBackend`` に差し替え、検証するのは機構そのもの — プランを立てるだけで何も
動かないか / 承認された項目だけが動くか / 衝突と分類不能が報告に残るか / どの経路でも
プロジェクトの外へ出たり削除したりしないか。

全テストは既定で ``IN_CONTAINER_ENV=1``（＝ compute 子として走る）にしてある。confined
再実行そのものは ``TestConfinement`` が明示的に env を落として検証する。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import project as cmd
from doggies.commands import project_restructure as pr
from doggies.services.confinement import IN_CONTAINER_ENV
from tests.commands.conftest import ScriptedBackend
from tests.link_fixtures import make_dir_link, make_symlink

_STANDARD_FOLDERS = {
    "0_KeyContext",
    "1_Communication",
    "2_Data",
    "3_Work",
    "8_SubProjects",
    "9_FinalOutput",
}


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


@pytest.fixture(autouse=True)
def _as_compute_child(monkeypatch):
    """既定で「もう confined の中」にしておく（``reexec_confined`` が ``None`` を返す）。

    こうしないと各テストが実際に sandbox 子プロセスを起こそうとする。confined 再実行の
    有無自体は ``TestConfinement`` が env を落として検証する。
    """
    monkeypatch.setenv(IN_CONTAINER_ENV, "1")


def _make_messy_dir(base: Path, name: str = "client") -> Path:
    """標準フォルダを持たず、雑多な既存コンテンツだけがあるフォルダ。"""
    messy = base / name
    messy.mkdir(parents=True)
    (messy / "決算書.pdf").write_bytes(b"%PDF-1.4\n\x00binary")
    (messy / "20260801_定例.md").write_text("# 定例\n議事メモ\n", encoding="utf-8")
    (messy / "memo.bin").write_bytes(b"\x00\x01\x02\x03")
    return messy


def _plan_json(*items: dict) -> str:
    return json.dumps({"items": list(items)}, ensure_ascii=False)


def _item(source: str, destination: str, confidence: float = 0.9, reason: str = "理由") -> dict:
    return {"source": source, "destination": destination, "confidence": confidence, "reason": reason}


def _scripted(monkeypatch, *responses: str) -> ScriptedBackend:
    """``project_restructure.resolve`` を scripted backend に差し替え、その backend を返す。"""
    backend = ScriptedBackend(list(responses))

    def fake_resolve(spec, *, ctx, backend_name="claude"):
        return backend

    monkeypatch.setattr(pr, "resolve", fake_resolve)
    return backend


def _no_llm(monkeypatch) -> None:
    """LLM が呼ばれたら即座に失敗させる（apply 相が turn を使わないことの番人）。"""

    def explode(*args, **kwargs):
        raise AssertionError("apply 相で LLM backend が resolve された")

    monkeypatch.setattr(pr, "resolve", explode)


def _events(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.strip().splitlines() if line.strip()]


def _event(capsys, name: str) -> dict:
    events = _events(capsys)
    matched = [e for e in events if e["event"] == name]
    assert matched, f"{name} が出ていない: {[e['event'] for e in events]}"
    return matched[0]


class TestPlanPhase:
    def test_dry_run_emits_plan_and_moves_nothing(self, tmp_path, capsys, monkeypatch):
        """AC-1: プラン JSON を emit し、ファイルを一切動かさない。"""
        messy = _make_messy_dir(tmp_path)
        _scripted(
            monkeypatch,
            _plan_json(
                _item("決算書.pdf", "2_Data", 0.9, "財務の生データ"),
                _item("20260801_定例.md", "1_Communication", 0.95, "会議の議事メモ"),
                _item("memo.bin", "", 0.1, "内容を判別できない"),
            ),
        )

        rc = cmd.run_import(str(messy), restructure=True, json_output=True)

        assert rc == 0
        payload = _event(capsys, "restructure_planned")["payload"]
        assert {i["source"] for i in payload["items"]} == {"決算書.pdf", "20260801_定例.md"}
        assert payload["items"][0]["destination"] in _STANDARD_FOLDERS
        assert all("reason" in i for i in payload["items"])
        assert [u["source"] for u in payload["unclassified"]] == ["memo.bin"]
        # 何も動いていない
        assert (messy / "決算書.pdf").is_file()
        assert (messy / "20260801_定例.md").is_file()
        assert (messy / "memo.bin").is_file()
        assert not (messy / "2_Data" / "決算書.pdf").exists()
        assert not (messy / "1_Communication" / "20260801_定例.md").exists()

    def test_dry_run_flag_is_equivalent_to_bare_restructure(self, tmp_path, capsys, monkeypatch):
        """``--dry-run`` は既定挙動の明示指定であり、挙動を変えない（AC-1）。"""
        messy = _make_messy_dir(tmp_path)
        _scripted(monkeypatch, _plan_json(_item("決算書.pdf", "2_Data")))

        result = CliRunner().invoke(
            cli, ["project", "import", "--json", "--restructure", "--dry-run", "--", str(messy)]
        )

        assert result.exit_code == 0, result.output
        assert "restructure_planned" in result.output
        assert (messy / "決算書.pdf").is_file()

    def test_plan_is_persisted_for_the_apply_phase(self, tmp_path, capsys, monkeypatch):
        """プランは sidecar に残る（承認と適用が別プロセスをまたぐため）。"""
        messy = _make_messy_dir(tmp_path)
        _scripted(monkeypatch, _plan_json(_item("決算書.pdf", "2_Data")))

        cmd.run_import(str(messy), restructure=True, json_output=True)
        capsys.readouterr()

        saved = json.loads(pr.plan_path(messy).read_text(encoding="utf-8"))
        assert saved["items"][0]["source"] == "決算書.pdf"

    def test_empty_project_writes_empty_plan_without_calling_llm(self, tmp_path, capsys, monkeypatch):
        """整理対象が無いなら LLM を呼ばずに空プランを確定させる。"""
        plain = tmp_path / "empty"
        plain.mkdir()
        _no_llm(monkeypatch)

        rc = cmd.run_import(str(plain), restructure=True, json_output=True)

        assert rc == 0
        payload = _event(capsys, "restructure_planned")["payload"]
        assert payload["items"] == [] and payload["unclassified"] == []

    def test_invalid_llm_output_soft_fails_without_plan(self, tmp_path, capsys, monkeypatch):
        """壊れた出力からプランを捏造しない。sidecar も書かず rc=1 でファイルは不変。"""
        messy = _make_messy_dir(tmp_path)
        _scripted(monkeypatch, "整理できませんでした（JSON ではない）")

        rc = cmd.run_import(str(messy), restructure=True, json_output=True)

        assert rc == 1
        assert _event(capsys, "error")["payload"]["message"] == "整理プランを生成できませんでした"
        assert not pr.plan_path(messy).exists()
        assert (messy / "決算書.pdf").is_file()

    def test_prompt_carries_folder_descriptions_and_entries(self, tmp_path, capsys, monkeypatch):
        """判定材料（標準フォルダの説明と未整理エントリ）は prompt にインラインで載る。"""
        messy = _make_messy_dir(tmp_path)
        backend = _scripted(monkeypatch, _plan_json(_item("決算書.pdf", "2_Data")))

        cmd.run_import(str(messy), restructure=True, json_output=True)
        capsys.readouterr()

        prompt = backend.turn_prompts[0]
        assert "2_Data" in prompt and "生データファイル" in prompt
        assert "決算書.pdf" in prompt and "20260801_定例.md" in prompt
        assert "議事メモ" in prompt  # テキストは冒頭抜粋が載る
        assert "%PDF" not in prompt  # バイナリは抜粋しない


class TestApplyPhase:
    def _planned(self, tmp_path, monkeypatch, *items: dict) -> Path:
        messy = _make_messy_dir(tmp_path)
        _scripted(monkeypatch, _plan_json(*items))
        assert cmd.run_import(str(messy), restructure=True, json_output=True) == 0
        return messy

    def test_only_moves_selected_items(self, tmp_path, capsys, monkeypatch):
        """AC-2: 承認済み項目だけが標準フォルダへ移動する。"""
        messy = self._planned(
            tmp_path,
            monkeypatch,
            _item("決算書.pdf", "2_Data"),
            _item("20260801_定例.md", "1_Communication"),
        )
        capsys.readouterr()
        _no_llm(monkeypatch)

        rc = cmd.run_import(str(messy), restructure=True, only=("決算書.pdf",), json_output=True)

        assert rc == 0
        assert (messy / "2_Data" / "決算書.pdf").is_file()
        assert not (messy / "決算書.pdf").exists()
        # 承認しなかった項目は元の場所のまま
        assert (messy / "20260801_定例.md").is_file()
        assert not (messy / "1_Communication" / "20260801_定例.md").exists()

        payload = _event(capsys, "restructure_applied")["payload"]
        assert [m["source"] for m in payload["moved"]] == ["決算書.pdf"]
        assert payload["moved"][0]["moved_to"] == "2_Data/決算書.pdf"
        assert [(s["source"], s["cause"]) for s in payload["skipped"]] == [("20260801_定例.md", pr.SKIP_NOT_SELECTED)]

    def test_apply_reuses_the_approved_plan_without_calling_llm(self, tmp_path, capsys, monkeypatch):
        """AC-2: 適用相は保存済みプランを読むだけ（承認したものと適用したものが一致する）。"""
        messy = self._planned(tmp_path, monkeypatch, _item("決算書.pdf", "2_Data"))
        capsys.readouterr()
        _no_llm(monkeypatch)

        assert cmd.run_import(str(messy), restructure=True, only=("決算書.pdf",), json_output=True) == 0
        assert (messy / "2_Data" / "決算書.pdf").is_file()

    def test_moves_a_directory_entry(self, tmp_path, capsys, monkeypatch):
        messy = _make_messy_dir(tmp_path)
        (messy / "受領資料").mkdir()
        (messy / "受領資料" / "a.csv").write_text("a,b\n", encoding="utf-8")
        _scripted(monkeypatch, _plan_json(_item("受領資料", "2_Data")))
        assert cmd.run_import(str(messy), restructure=True, json_output=True) == 0
        capsys.readouterr()
        _no_llm(monkeypatch)

        assert cmd.run_import(str(messy), restructure=True, only=("受領資料",), json_output=True) == 0

        assert (messy / "2_Data" / "受領資料" / "a.csv").is_file()

    def test_collision_is_skipped_and_existing_file_untouched(self, tmp_path, capsys, monkeypatch):
        """AC-3: 移動先の同名ファイルは上書きされず、skipped として報告に残る。"""
        messy = self._planned(tmp_path, monkeypatch, _item("決算書.pdf", "2_Data"))
        capsys.readouterr()
        existing = messy / "2_Data" / "決算書.pdf"
        existing.write_text("先住のファイル", encoding="utf-8")
        _no_llm(monkeypatch)

        rc = cmd.run_import(str(messy), restructure=True, only=("決算書.pdf",), json_output=True)

        assert rc == 0
        assert existing.read_text(encoding="utf-8") == "先住のファイル"  # 上書きされていない
        assert (messy / "決算書.pdf").is_file()  # 元も消えていない
        payload = _event(capsys, "restructure_applied")["payload"]
        assert payload["moved"] == []
        assert [(s["source"], s["cause"]) for s in payload["skipped"]] == [("決算書.pdf", pr.SKIP_COLLISION)]

    def test_low_confidence_is_unclassified_and_never_moved(self, tmp_path, capsys, monkeypatch):
        """AC-4: 低 confidence は移動対象にならず unclassified として報告される。"""
        messy = self._planned(tmp_path, monkeypatch, _item("memo.bin", "2_Data", 0.2, "判別できない"))
        capsys.readouterr()
        _no_llm(monkeypatch)

        # 承認しようとしても動かない（据え置きは承認より強い）。
        rc = cmd.run_import(str(messy), restructure=True, only=("memo.bin",), json_output=True)

        assert rc == 0
        assert (messy / "memo.bin").is_file()
        assert not (messy / "2_Data" / "memo.bin").exists()
        payload = _event(capsys, "restructure_applied")["payload"]
        assert payload["moved"] == [] and payload["skipped"] == []
        assert [(u["source"], u["cause"]) for u in payload["unclassified"]] == [("memo.bin", pr.CAUSE_LOW_CONFIDENCE)]

    def test_source_missing_at_apply_time_is_skipped(self, tmp_path, capsys, monkeypatch):
        """プラン作成後に消えた項目は skipped(missing) として残る。"""
        messy = self._planned(tmp_path, monkeypatch, _item("決算書.pdf", "2_Data"))
        capsys.readouterr()
        (messy / "決算書.pdf").unlink()
        _no_llm(monkeypatch)

        assert cmd.run_import(str(messy), restructure=True, only=("決算書.pdf",), json_output=True) == 0

        payload = _event(capsys, "restructure_applied")["payload"]
        assert [(s["source"], s["cause"]) for s in payload["skipped"]] == [("決算書.pdf", pr.SKIP_MISSING)]

    def test_only_without_a_saved_plan_errors(self, tmp_path, capsys, monkeypatch):
        messy = _make_messy_dir(tmp_path)
        _no_llm(monkeypatch)

        rc = cmd.run_import(str(messy), restructure=True, only=("決算書.pdf",), json_output=True)

        assert rc == 1
        assert "整理プランがありません" in _event(capsys, "error")["payload"]["message"]
        assert (messy / "決算書.pdf").is_file()


class TestPathSafety:
    """AC-6: プロジェクト外への移動とファイル削除が、どの経路でも起きない。"""

    @pytest.mark.parametrize(
        "destination",
        ["../../etc", "/tmp", "2_Data/../..", "2_Data/2026", "..", "", "Unknown_Folder", "0_charter"],
    )
    def test_destination_must_match_a_standard_folder_name(self, tmp_path, destination):
        project = tmp_path / "proj"
        project.mkdir()
        assert pr.resolve_destination(project, "決算書.pdf", destination) is None

    @pytest.mark.parametrize(
        "source",
        ["../secret.txt", "/etc/passwd", "a/b.txt", "..", ".", "", "sub\\file.txt"],
    )
    def test_source_must_be_a_bare_child_name(self, tmp_path, source):
        project = tmp_path / "proj"
        (project / "2_Data").mkdir(parents=True)
        assert pr.resolve_destination(project, source, "2_Data") is None

    def test_symlink_pointing_outside_the_project_is_rejected(self, tmp_path):
        project = tmp_path / "proj"
        (project / "2_Data").mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("秘密", encoding="utf-8")
        make_symlink(project / "link.txt", outside)

        assert pr.resolve_destination(project, "link.txt", "2_Data") is None

    def test_standard_folder_symlinked_outside_is_rejected(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        make_dir_link(project / "2_Data", elsewhere)
        (project / "決算書.pdf").write_text("x", encoding="utf-8")

        assert pr.resolve_destination(project, "決算書.pdf", "2_Data") is None

    def test_resolved_destination_stays_inside_the_project(self, tmp_path):
        project = tmp_path / "proj"
        (project / "2_Data").mkdir(parents=True)
        (project / "決算書.pdf").write_text("x", encoding="utf-8")

        dest = pr.resolve_destination(project, "決算書.pdf", "2_Data")

        assert dest is not None
        assert dest == (project / "2_Data" / "決算書.pdf").resolve()
        assert dest.is_relative_to(project.resolve())

    def test_escaping_plan_items_are_reported_not_applied(self, tmp_path, capsys, monkeypatch):
        """プロジェクト外を狙うプラン項目は unclassified(unsafe_path) になり、承認しても動かない。"""
        messy = _make_messy_dir(tmp_path)
        outside = tmp_path / "outside.txt"
        outside.write_text("秘密", encoding="utf-8")
        make_symlink(messy / "link.txt", outside)
        _scripted(
            monkeypatch,
            _plan_json(
                _item("../決算書.pdf", "2_Data"),
                _item("決算書.pdf", "../../etc"),
                _item("link.txt", "2_Data"),
            ),
        )
        assert cmd.run_import(str(messy), restructure=True, json_output=True) == 0
        capsys.readouterr()
        _no_llm(monkeypatch)

        cmd.run_import(
            str(messy),
            restructure=True,
            only=("../決算書.pdf", "決算書.pdf", "link.txt"),
            json_output=True,
        )

        payload = _event(capsys, "restructure_applied")["payload"]
        assert payload["moved"] == []
        causes = {u["source"]: u["cause"] for u in payload["unclassified"]}
        assert causes["../決算書.pdf"] == pr.CAUSE_UNSAFE_PATH
        assert causes["決算書.pdf"] == pr.CAUSE_UNKNOWN_DESTINATION
        assert causes["link.txt"] == pr.CAUSE_UNSAFE_PATH
        assert outside.read_text(encoding="utf-8") == "秘密"
        assert not (tmp_path / "2_Data").exists()

    def test_apply_never_deletes_anything(self, tmp_path, capsys, monkeypatch):
        """削除系 API がどの経路でも呼ばれない（呼ばれたら爆発する番人）。"""
        messy = _make_messy_dir(tmp_path)
        _scripted(
            monkeypatch,
            _plan_json(
                _item("決算書.pdf", "2_Data"),
                _item("20260801_定例.md", "1_Communication"),
                _item("memo.bin", "", 0.1),
            ),
        )
        assert cmd.run_import(str(messy), restructure=True, json_output=True) == 0
        capsys.readouterr()
        _no_llm(monkeypatch)
        collision = messy / "1_Communication" / "20260801_定例.md"
        collision.write_text("先住", encoding="utf-8")

        def explode(*args, **kwargs):
            raise AssertionError("削除系 API が呼ばれた")

        monkeypatch.setattr(Path, "unlink", explode)
        monkeypatch.setattr(Path, "rmdir", explode)
        monkeypatch.setattr(shutil, "rmtree", explode)

        rc = cmd.run_import(
            str(messy),
            restructure=True,
            only=("決算書.pdf", "20260801_定例.md", "memo.bin"),
            json_output=True,
        )

        assert rc == 0
        assert (messy / "2_Data" / "決算書.pdf").is_file()
        assert collision.read_text(encoding="utf-8") == "先住"
        assert (messy / "memo.bin").is_file()


class TestConfinement:
    """LLM を回す相は OS ネイティブ confinement を通る（#1492）。"""

    def test_host_path_reexecs_confined(self, tmp_path, monkeypatch):
        from doggies.services import confinement

        monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
        project = _make_messy_dir(tmp_path)
        _no_llm(monkeypatch)  # host 経路では LLM を回さない
        calls: list[dict] = []

        def fake_reexec(argv, **kwargs):
            calls.append({"argv": argv, **kwargs})
            return 0

        monkeypatch.setattr(confinement, "reexec_confined", fake_reexec)

        assert pr.run_plan(project, backend_name="claude") == 0
        assert calls[0]["argv"] == [
            "project",
            "restructure-plan",
            confinement.PROJECT_PLACEHOLDER,
            "--backend",
            "claude",
        ]
        assert calls[0]["project_dir"] == project

    def test_nothing_to_restructure_does_not_spawn_a_child(self, tmp_path, monkeypatch):
        """整理対象 0 件なら sandbox 子も LLM も起こさない（空プランを即確定）。"""
        from doggies.services import confinement

        monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
        project = tmp_path / "proj"
        project.mkdir()
        _no_llm(monkeypatch)

        def explode(*args, **kwargs):
            raise AssertionError("整理対象が無いのに confined 子を起こした")

        monkeypatch.setattr(confinement, "reexec_confined", explode)

        assert pr.run_plan(project, backend_name="claude") == 0
        assert pr.load_plan(project) == []

    def test_confined_child_computes_in_process(self, tmp_path, monkeypatch):
        """``IN_CONTAINER_ENV`` が立っていれば再実行せず自分でプランを作る（無限再帰しない）。"""
        messy = _make_messy_dir(tmp_path)
        monkeypatch.setenv(IN_CONTAINER_ENV, "1")
        _scripted(monkeypatch, _plan_json(_item("決算書.pdf", "2_Data")))

        assert pr.run_plan(messy, backend_name="claude") == 0
        assert pr.load_plan(messy) is not None


class TestCliGuards:
    def test_dry_run_requires_restructure(self, tmp_path):
        result = CliRunner().invoke(cli, ["project", "import", "--dry-run", "--", str(tmp_path)])
        assert result.exit_code == 2
        assert "--restructure と併せて" in result.output

    def test_only_requires_restructure(self, tmp_path):
        result = CliRunner().invoke(cli, ["project", "import", "--only", "a.md", "--", str(tmp_path)])
        assert result.exit_code == 2
        assert "--restructure と併せて" in result.output

    def test_dry_run_and_only_are_mutually_exclusive(self, tmp_path):
        result = CliRunner().invoke(
            cli, ["project", "import", "--restructure", "--dry-run", "--only", "a.md", "--", str(tmp_path)]
        )
        assert result.exit_code == 2
        assert "同時に指定できません" in result.output


class TestScan:
    def test_standard_folders_and_dotfiles_are_not_candidates(self, tmp_path):
        project = tmp_path / "proj"
        for name in _STANDARD_FOLDERS:
            (project / name).mkdir(parents=True)
        (project / ".doggies").mkdir()
        (project / ".git").mkdir()
        (project / "決算書.pdf").write_text("x", encoding="utf-8")
        (project / "受領資料").mkdir()

        names = [p.name for p in pr.scan_loose_entries(project)]

        assert names == ["受領資料", "決算書.pdf"]

    def test_old_standard_folder_names_are_loose_candidates(self, tmp_path):
        """#3162 AC-6: 旧名のフォルダは標準フォルダではなく、整理の候補になる。"""
        project = tmp_path / "proj"
        for name in _STANDARD_FOLDERS:
            (project / name).mkdir(parents=True)
        (project / "1_Meeting").mkdir()
        (project / "3_Knowledge").mkdir()  # #3612: 利用者の既存フォルダは整理しない。

        names = [p.name for p in pr.scan_loose_entries(project)]

        assert names == ["1_Meeting"]
        assert pr.resolve_destination(project, "3_Knowledge", "2_Data") is None

    def test_scan_does_not_recurse_into_subfolders(self, tmp_path):
        project = tmp_path / "proj"
        (project / "受領資料" / "深い").mkdir(parents=True)
        (project / "受領資料" / "深い" / "a.md").write_text("x", encoding="utf-8")

        assert [p.name for p in pr.scan_loose_entries(project)] == ["受領資料"]
