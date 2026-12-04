"""``commands/project.py`` の unit test（#1214/#1215）。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.commands import project as cmd
from doggies.commands import project_settings as ps
from doggies.models.settings import ProjectType, Settings
from doggies.services import project_registry as pr
from tests.commands.conftest import squash as _squash


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _make_project(base: Path, name: str) -> Path:
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    return proj


_STANDARD_FOLDERS = {
    "0_KeyContext",
    "1_Communication",
    "2_Data",
    "3_Work",
    "8_SubProjects",
    "9_FinalOutput",
}


# #3381 AC-1: ``3_Work/Routine/`` はルーチンの定義の置き場で、プロジェクトを用意する時点で作られる。
_STANDARD_SUBFOLDERS = {"1_Communication/Materials", "1_Communication/Minutes", "3_Work/Routine"}
_OLD_STANDARD_FOLDERS = {"1_Meeting", "3_Knowledge", "4_Work", "3_KnowledgeSource", "8_PeopleDevelopment"}


def _tree(project: Path) -> set[str]:
    """``project`` 直下と、その 1 段下のフォルダ（project 相対・``/`` 区切り）。"""
    top = {d.name for d in project.iterdir() if d.is_dir()}
    sub = {f"{d.name}/{s.name}" for d in project.iterdir() if d.is_dir() for s in d.iterdir() if s.is_dir()}
    return top | sub


def _run_init_quietly(path: Path) -> int:
    """``run_init`` の 2 つの質問（type / org）を既定のまま答えて実行する。"""
    with patch("doggies.commands.project.Prompt.ask", side_effect=["", ""]):
        return cmd.run_init(str(path))


def _make_plain_dir(base: Path, name: str) -> Path:
    """doggies と無関係に作られた既存フォルダ（marker 無し・既存コンテンツ入り）。"""
    plain = base / name
    (plain / "既存サブフォルダ").mkdir(parents=True)
    (plain / "既存資料.txt").write_text("client data", encoding="utf-8")
    (plain / "既存サブフォルダ" / "nested.md").write_text("# nested", encoding="utf-8")
    return plain


def _payload(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip())


def _patch_cp932_stdio(monkeypatch) -> tuple[io.BytesIO, io.BytesIO, io.TextIOWrapper, io.TextIOWrapper]:
    stdout_bytes = io.BytesIO()
    stderr_bytes = io.BytesIO()
    stdout = io.TextIOWrapper(stdout_bytes, encoding="cp932", write_through=True)
    stderr = io.TextIOWrapper(stderr_bytes, encoding="cp932", write_through=True)
    monkeypatch.setattr(cmd.sys, "stdout", stdout)
    monkeypatch.setattr(cmd.sys, "stderr", stderr)
    return stdout_bytes, stderr_bytes, stdout, stderr


class TestRunList:
    def test_list_returns_registry_contents(self, tmp_path, capsys):
        """AC-4: レジストリの内容を projects_listed で返す。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        rc = cmd.run_list(json_output=True)
        assert rc == 0
        env = _payload(capsys)
        assert env["event"] == "projects_listed"
        assert {p["name"] for p in env["payload"]["projects"]} == {"client_a"}

    def test_list_empty_registry(self, tmp_path, capsys):
        cmd.run_list(json_output=True)
        assert _payload(capsys)["payload"]["projects"] == []

    def test_list_does_not_call_os_walk(self, tmp_path, monkeypatch, capsys):
        """AC-4: list はレジストリ read のみで os.walk しない（#1317 で一括 import ごと撤去）。"""
        import os

        pr.add_project(_make_project(tmp_path, "client_a"))

        def _boom(*_a, **_k):
            raise AssertionError("list はレジストリ read のみ。os.walk 列挙を呼んではならない")

        monkeypatch.setattr(os, "walk", _boom)
        cmd.run_list(json_output=True)  # 例外が出なければ os.walk 経路を通っていない
        assert {p["name"] for p in _payload(capsys)["payload"]["projects"]} == {"client_a"}

    def test_json_mode_emits_japanese_project_as_utf8_bytes(self, tmp_path, monkeypatch):
        """``--json`` wireはWindows localeでも日本語path/nameをUTF-8で保持する。"""
        proj = _make_project(tmp_path, "日本語案件")
        pr.add_project(proj)
        stdout_bytes, _stderr_bytes, stdout, stderr = _patch_cp932_stdio(monkeypatch)

        assert cmd.run_list(json_output=True) == 0
        stdout.flush()
        stderr.flush()

        envelope = json.loads(stdout_bytes.getvalue().decode("utf-8"))
        project = envelope["payload"]["projects"][0]
        assert project["path"] == str(proj.resolve())
        assert project["name"] == "日本語案件"
        assert stdout.encoding == "utf-8"
        assert stderr.encoding == "utf-8"

    def test_text_mode_preserves_existing_stdio_encoding(self, monkeypatch):
        """非``--json``は端末向けstdio encodingを変更しない。"""
        _stdout_bytes, _stderr_bytes, stdout, stderr = _patch_cp932_stdio(monkeypatch)

        assert cmd.run_list(json_output=False) == 0

        assert stdout.encoding == "cp932"
        assert stderr.encoding == "cp932"


class TestRunImport:
    """``run_import``（旧 ``run_add`` を改名・登録動詞の一本化・#1317）。"""

    def test_import_registers_and_returns_full_list(self, tmp_path, capsys):
        """AC-1: import 後、projects.json に載り、projects_listed で全件返す。"""
        proj = _make_project(tmp_path, "client_a")
        rc = cmd.run_import(str(proj), json_output=True)
        assert rc == 0
        env = _payload(capsys)
        assert env["event"] == "projects_listed"
        assert {p["name"] for p in env["payload"]["projects"]} == {"client_a"}
        assert [p.path for p in pr.load_projects()] == [str(proj.resolve())]

    def test_import_nonexistent_errors_and_leaves_registry_untouched(self, tmp_path, capsys):
        """AC-1/AC-3: 存在しないパスは error + rc=1、レジストリ未変更。"""
        proj = _make_project(tmp_path, "client_a")
        cmd.run_import(str(proj), json_output=True)
        capsys.readouterr()
        before = pr.registry_path().read_text(encoding="utf-8")

        rc = cmd.run_import(str(tmp_path / "missing"), json_output=True)
        assert rc == 1
        env = _payload(capsys)
        assert env["event"] == "error"
        assert pr.registry_path().read_text(encoding="utf-8") == before

    def test_json_error_with_japanese_path_is_utf8_bytes(self, tmp_path, monkeypatch):
        """日本語pathを含むvalidation errorもUTF-8のJSON envelopeとして返す。"""
        missing = tmp_path / "日本語案件"
        stdout_bytes, _stderr_bytes, stdout, stderr = _patch_cp932_stdio(monkeypatch)

        assert cmd.run_import(str(missing), json_output=True) == 1
        stdout.flush()
        stderr.flush()

        envelope = json.loads(stdout_bytes.getvalue().decode("utf-8"))
        assert envelope["event"] == "error"
        assert str(missing.resolve()) in envelope["payload"]["message"]
        assert stdout.encoding == "utf-8"
        assert stderr.encoding == "utf-8"

    def test_import_idempotent_overwrite(self, tmp_path, capsys):
        """AC-1: 登録済み path の再 import は重複せず org_id を上書きする（冪等）。"""
        proj = _make_project(tmp_path, "client_a")
        cmd.run_import(str(proj), json_output=True)
        cmd.run_import(str(proj), org_id="acme", json_output=True)
        loaded = pr.load_projects()
        assert len(loaded) == 1
        assert loaded[0].org_id == "acme"

    def test_import_with_org_id(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "client_a")
        cmd.run_import(str(proj), org_id="acme", json_output=True)
        assert pr.org_id_for(proj) == "acme"

    def test_import_with_project_type_writes_settings(self, tmp_path, capsys):
        """--project-type は project 層 settings.json の project.type に書かれる。"""
        proj = _make_project(tmp_path, "client_a")
        rc = cmd.run_import(str(proj), project_type="software_dev", json_output=True)
        assert rc == 0
        settings = json.loads((proj / ".doggies" / "settings.json").read_text(encoding="utf-8"))
        assert settings["project"]["type"] == "software_dev"
        assert _payload(capsys)["event"] == "projects_listed"

    def test_import_without_project_type_does_not_create_settings(self, tmp_path, capsys):
        """省略時は settings.json を作らない（登録済みプロジェクトの type を上書きしない）。"""
        proj = _make_project(tmp_path, "client_a")
        cmd.run_import(str(proj), json_output=True)
        assert not (proj / ".doggies" / "settings.json").exists()

    def test_import_with_project_type_preserves_other_settings(self, tmp_path, capsys):
        """既存 settings.json の他フィールドを消さずに type だけ更新する。"""
        proj = _make_project(tmp_path, "client_a")
        doggies_dir = proj / ".doggies"
        doggies_dir.mkdir()
        (doggies_dir / "settings.json").write_text(
            json.dumps({"project": {"slack": {"channel": {"id": "C123"}}, "type": "strategy"}}),
            encoding="utf-8",
        )
        rc = cmd.run_import(str(proj), project_type="software_dev", json_output=True)
        assert rc == 0
        settings = json.loads((doggies_dir / "settings.json").read_text(encoding="utf-8"))
        assert settings["project"]["type"] == "software_dev"
        assert settings["project"]["slack"]["channel"]["id"] == "C123"


class TestRunImportEnsure:
    """``run_import(ensure=True)``（marker 無しフォルダの取り込み・#1905）。"""

    def test_ensure_creates_standard_folders_and_registers(self, tmp_path, capsys):
        """AC-1: marker 無しフォルダでも標準フォルダ 6 種が生え、レジストリに載る。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        rc = cmd.run_import(str(plain), ensure=True, json_output=True)
        assert rc == 0
        assert {d.name for d in plain.iterdir() if d.is_dir()} >= _STANDARD_FOLDERS
        assert _payload(capsys)["event"] == "projects_listed"
        assert [p.path for p in pr.load_projects()] == [str(plain.resolve())]

    def test_ensure_and_init_fill_missing_folders_without_touching_charter(self, tmp_path):
        """#3162 AC-12: ``0_KeyContext`` だけの既存フォルダへ ensure / init しても、中身は変わらず新構成が揃う。"""
        for name, run in (
            ("by_ensure", lambda path: cmd.run_import(str(path), ensure=True, json_output=True)),
            ("by_init", lambda path: _run_init_quietly(path)),
        ):
            project = tmp_path / name
            (project / "0_KeyContext").mkdir(parents=True)
            (project / "0_KeyContext" / "charter.md").write_text("憲章\n", encoding="utf-8")

            assert run(project) == 0

            assert _tree(project) == _STANDARD_FOLDERS | _STANDARD_SUBFOLDERS
            assert (project / "0_KeyContext" / "charter.md").read_text(encoding="utf-8") == "憲章\n"

    def test_ensure_does_not_touch_existing_content(self, tmp_path, capsys):
        """AC-2: 事前に置いた既存ファイル・既存フォルダは内容も配置も変わらない。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        assert cmd.run_import(str(plain), ensure=True, json_output=True) == 0
        assert (plain / "既存資料.txt").read_text(encoding="utf-8") == "client data"
        assert (plain / "既存サブフォルダ" / "nested.md").read_text(encoding="utf-8") == "# nested"

    def test_ensure_keeps_existing_standard_folder_contents(self, tmp_path, capsys):
        """AC-2: 既に在る標準フォルダの中身も ``exist_ok`` で温存される。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        (plain / "2_Data").mkdir()
        (plain / "2_Data" / "20260101_raw.csv").write_text("a,b", encoding="utf-8")
        assert cmd.run_import(str(plain), ensure=True, json_output=True) == 0
        assert (plain / "2_Data" / "20260101_raw.csv").read_text(encoding="utf-8") == "a,b"

    def test_without_ensure_rejects_marker_less_dir(self, tmp_path, capsys):
        """AC-3: ``--ensure`` 無しは従来どおり拒否し、フォルダもレジストリも変えない（#1214 AC-3）。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        rc = cmd.run_import(str(plain), json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"
        assert {d.name for d in plain.iterdir() if d.is_dir()} == {"既存サブフォルダ"}
        assert pr.load_projects() == []

    def test_ensure_with_project_type_writes_settings(self, tmp_path, capsys):
        """AC-4: ``--ensure`` 経路でも ``--project-type`` が settings.json に書かれる。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        rc = cmd.run_import(str(plain), project_type="strategy", ensure=True, json_output=True)
        assert rc == 0
        settings = json.loads((plain / ".doggies" / "settings.json").read_text(encoding="utf-8"))
        assert settings["project"]["type"] == "strategy"

    def test_ensure_is_idempotent_and_preserves_favorite(self, tmp_path, capsys):
        """AC-5: 標準フォルダ済み・登録済み・favorite 付きへの再実行が冪等。"""
        plain = _make_plain_dir(tmp_path, "client_x")
        assert cmd.run_import(str(plain), ensure=True, json_output=True) == 0
        pr.set_favorite(plain, True)
        capsys.readouterr()

        assert cmd.run_import(str(plain), ensure=True, json_output=True) == 0
        loaded = pr.load_projects()
        assert len(loaded) == 1
        assert loaded[0].favorite is True
        assert {d.name for d in plain.iterdir() if d.is_dir()} >= _STANDARD_FOLDERS

    def test_ensure_nonexistent_dir_errors_without_creating_it(self, tmp_path, capsys):
        """``--ensure`` でも存在しないパスはエラー。フォルダを作らない（``create`` の責務）。"""
        missing = tmp_path / "missing"
        rc = cmd.run_import(str(missing), ensure=True, json_output=True)
        assert rc == 1
        env = _payload(capsys)
        assert env["event"] == "error"
        assert str(missing.resolve()) in env["payload"]["message"]
        assert not missing.exists()
        assert pr.load_projects() == []


class TestRunImportRestructureContract:
    """``run_import(restructure=True)`` が ``import`` 本体と結ぶ契約（#1906）。

    整理そのものの検証（プラン / 適用 / 安全則）は ``test_project_restructure.py`` が持つ。
    ここで見るのは「``--restructure`` が ``--ensure`` を含意する」ことと、素の ``import``
    が一切変わっていないことだけ。
    """

    def test_restructure_implies_ensure(self, tmp_path, capsys, monkeypatch):
        """AC-5: ``--restructure`` 単独でも標準フォルダが ensure され、レジストリに載る。"""
        from doggies.commands import project_restructure
        from doggies.services.confinement import IN_CONTAINER_ENV

        # 整理対象が無ければ LLM は呼ばれない（空プランで確定する）。confined 再実行だけは
        # 起こさないよう、compute 子として走っていることにする。
        monkeypatch.setenv(IN_CONTAINER_ENV, "1")
        plain = tmp_path / "client_x"
        plain.mkdir()

        rc = cmd.run_import(str(plain), restructure=True, json_output=True)

        assert rc == 0
        assert {d.name for d in plain.iterdir() if d.is_dir()} >= _STANDARD_FOLDERS
        assert [p.path for p in pr.load_projects()] == [str(plain.resolve())]
        assert project_restructure.load_plan(plain) == []

    def test_restructure_nonexistent_dir_errors_without_creating_it(self, tmp_path, capsys):
        """ensure 含意なので、存在しないパスは ensure と同じくエラーで止まる。"""
        missing = tmp_path / "missing"
        assert cmd.run_import(str(missing), restructure=True, json_output=True) == 1
        assert _payload(capsys)["event"] == "error"
        assert not missing.exists()

    def test_plain_import_emits_only_projects_listed(self, tmp_path, capsys):
        """回帰: ``--restructure`` 無しの import は追加イベントを出さない（#1910 の挙動を保つ）。"""
        proj = _make_project(tmp_path, "client_a")
        assert cmd.run_import(str(proj), json_output=True) == 0
        lines = capsys.readouterr().out.strip().splitlines()
        assert [json.loads(line)["event"] for line in lines] == ["projects_listed"]


class TestRunRemove:
    def test_remove_drops_entry(self, tmp_path, capsys):
        """AC-2: remove 後、該当 path が消える。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        rc = cmd.run_remove(str(proj), json_output=True)
        assert rc == 0
        env = _payload(capsys)
        assert env["payload"]["projects"] == []
        assert pr.load_projects() == []


class TestProjectMarker:
    def test_communication_folder_marks_a_project_but_the_old_meeting_folder_does_not(self, tmp_path):
        """#3162 AC-3: ``1_Communication/`` だけでプロジェクトと判定され、``1_Meeting/`` だけでは判定されない。"""
        new = tmp_path / "new"
        (new / "1_Communication").mkdir(parents=True)
        old = tmp_path / "old"
        (old / "1_Meeting").mkdir(parents=True)

        assert pr.is_project_dir(new) is True
        assert pr.is_project_dir(old) is False


class TestRunCreate:
    def test_create_makes_folder_and_registers(self, tmp_path, capsys):
        """AC-3 (#1215): path 自体を新規プロジェクトフォルダとして作り登録する。"""
        parent = tmp_path / "workspace"
        parent.mkdir()
        project_dir = parent / "NewProj"
        rc = cmd.run_create(str(project_dir), name="NewProj", json_output=True)
        assert rc == 0
        assert (project_dir / "0_KeyContext").is_dir()  # 標準フォルダ生成
        assert [p.name for p in pr.load_projects()] == ["NewProj"]
        env = _payload(capsys)
        assert {p["name"] for p in env["payload"]["projects"]} == {"NewProj"}

    def test_create_makes_exactly_the_standard_folders_and_subfolders(self, tmp_path):
        """#3162 AC-1・#3381 AC-1: 標準フォルダ 6 つと、``1_Communication``・``3_Work`` の下位フォルダだけが作られ、
        旧名は作られない。"""
        project_dir = tmp_path / "NewProj"
        assert cmd.run_create(str(project_dir), name="NewProj", json_output=True) == 0
        # .doggies/maintenance/ は整理方針の初期設定の置き場（#3613）
        assert _tree(project_dir) == _STANDARD_FOLDERS | _STANDARD_SUBFOLDERS | {".doggies", ".doggies/maintenance"}
        assert not any((project_dir / old).exists() for old in _OLD_STANDARD_FOLDERS)

    def test_create_defaults_name_to_folder_basename(self, tmp_path, capsys):
        """--name 省略時は path のフォルダ名をそのまま登録名にする（フォルダ名 ≒ プロジェクト名）。"""
        parent = tmp_path / "workspace"
        parent.mkdir()
        project_dir = parent / "dev_sample"
        rc = cmd.run_create(str(project_dir), json_output=True)
        assert rc == 0
        assert [p.name for p in pr.load_projects()] == ["dev_sample"]

    def test_create_rejects_existing_folder(self, tmp_path, capsys):
        parent = tmp_path / "workspace"
        (parent / "Dup").mkdir(parents=True)
        rc = cmd.run_create(str(parent / "Dup"), name="Dup", json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"
        assert pr.load_projects() == []

    def test_create_on_existing_folder_errors_instead_of_nesting(self, tmp_path, capsys):
        """既存フォルダをそのまま path に指定した場合、入れ子で作らずエラーにする。

        旧仕様（path=親フォルダ + 必須 --name）では、同じ値を両方に渡すと
        `<path>/<name>` の二重階層が生まれる footgun があった。
        """
        existing = _make_project(tmp_path, "dev_sample")
        rc = cmd.run_create(str(existing), name="dev_sample", json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"
        assert not (existing / "dev_sample").exists()

    def test_create_rejects_blank_name(self, tmp_path, capsys):
        parent = tmp_path / "workspace"
        parent.mkdir()
        rc = cmd.run_create(str(parent / "NewProj"), name="   ", json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"

    def test_create_rejects_missing_parent_dir(self, tmp_path, capsys):
        """path の直上フォルダが存在しない場合はエラー（誤タイプ等の保護）。"""
        rc = cmd.run_create(str(tmp_path / "missing" / "NewProj"), name="NewProj", json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"

    def test_create_with_project_type_writes_settings(self, tmp_path, capsys):
        parent = tmp_path / "workspace"
        parent.mkdir()
        rc = cmd.run_create(str(parent / "DevProj"), project_type="software_dev", json_output=True)
        assert rc == 0
        settings = json.loads((parent / "DevProj" / ".doggies" / "settings.json").read_text(encoding="utf-8"))
        assert settings["project"]["type"] == "software_dev"
        assert _payload(capsys)["event"] == "projects_listed"


class TestRunSetFavorite:
    def test_favorite_on_returns_full_list_with_flag(self, tmp_path, capsys):
        """AC-5: favorite ON 後、projects_listed の該当エントリに favorite:true が載る。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        rc = cmd.run_set_favorite(str(proj), favorite=True, json_output=True)
        assert rc == 0
        env = _payload(capsys)
        assert env["event"] == "projects_listed"
        entry = next(p for p in env["payload"]["projects"] if p["name"] == "client_a")
        assert entry["favorite"] is True
        assert pr.load_projects()[0].favorite is True

    def test_favorite_off_omits_flag(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.set_favorite(proj, True)
        cmd.run_set_favorite(str(proj), favorite=False, json_output=True)
        entry = next(p for p in _payload(capsys)["payload"]["projects"] if p["name"] == "client_a")
        assert "favorite" not in entry

    def test_favorite_unregistered_errors(self, tmp_path, capsys):
        proj = _make_project(tmp_path, "client_a")  # add しない
        rc = cmd.run_set_favorite(str(proj), favorite=True, json_output=True)
        assert rc == 1
        assert _payload(capsys)["event"] == "error"


class TestRunInit:
    """``run_init``（#1299）。AC 番号は Issue #1299 の受け入れ条件に対応する。"""

    def _init(self, answers: list[str], path: str | None = None):
        with patch("doggies.commands.project.Prompt.ask", side_effect=answers) as ask:
            rc = cmd.run_init(path) if path is not None else cmd.run_init()
        return rc, ask

    @staticmethod
    def _standard_folder_names() -> set[str]:
        schema = json.loads((cmd.SCHEMA_DIR / "standard_folders.json").read_text(encoding="utf-8"))
        return {f["name"] for f in schema["folders"]}

    def test_init_injects_registers_and_writes_settings(self, tmp_path):
        """AC-1: 素の既存フォルダに標準フォルダを注入し、登録・設定まで到達する。"""
        proj = tmp_path / "raw_folder"
        proj.mkdir()
        (proj / "notes.txt").write_text("hello", encoding="utf-8")

        rc, _ = self._init(["1", ""], str(proj))

        assert rc == 0
        for name in self._standard_folder_names():
            assert (proj / name).is_dir()
        assert (proj / "notes.txt").read_text(encoding="utf-8") == "hello"  # 既存物は無傷
        loaded = Settings.from_file(proj / ".doggies" / "settings.json")
        assert loaded.project.type is list(ProjectType)[0]
        assert [p.path for p in pr.load_projects()] == [str(proj.resolve())]

    def test_init_binds_org_when_answered(self, tmp_path):
        """AC-5: org 質問（2 問目）に値を入れるとレジストリの org_id に紐付く。"""
        proj = tmp_path / "raw_folder"
        proj.mkdir()

        rc, _ = self._init(["", "acme"], str(proj))

        assert rc == 0
        assert pr.org_id_for(proj) == "acme"

    def test_init_skip_org_leaves_project_unbound(self, tmp_path):
        """AC-5: org 質問を Enter スキップすると org 紐付けなしで従来どおり登録される。"""
        proj = tmp_path / "raw_folder"
        proj.mkdir()

        rc, _ = self._init(["", ""], str(proj))

        assert rc == 0
        assert [p.path for p in pr.load_projects()] == [str(proj.resolve())]
        assert pr.load_projects()[0].org_id == ""  # 紐付けなし（レジストリは空文字のまま）
        assert pr.org_id_for(proj) == pr.DEFAULT_ORG_ID  # 既定の所属に属する（#3147）

    def test_init_notices_absent_org_layer_without_blocking(self, tmp_path, capsys):
        """AC-6 (#1363): 層ファイルを持たない org を新規紐付け → 案内が出るが exit 0 で完走する。"""
        proj = tmp_path / "raw_folder"
        proj.mkdir()

        rc, _ = self._init(["", "triax"], str(proj))

        assert rc == 0  # 非ブロッキング（#608 / #1319 の流儀）
        assert pr.org_id_for(proj) == "triax"  # 紐付け自体は完了している
        flat = _squash(capsys.readouterr().out)
        assert _squash("org `triax` の設定はまだありません") in flat
        assert "connectors.<name>.<key>" in flat  # 設定コマンドの案内

    def test_init_no_notice_when_org_layer_exists(self, tmp_path, capsys):
        """AC-6 (#1363): 既に org 層ファイルを持つ org ID では案内が出ない（false positive なし）。"""
        proj = tmp_path / "raw_folder"
        proj.mkdir()
        org_dir = pr.org_storage_dir("triax")
        org_dir.mkdir(parents=True)
        (org_dir / "settings.json").write_text(
            json.dumps({"env": {"SLACK_BOT_USER_OAUTH_TOKEN": "xoxb-org"}}), encoding="utf-8"
        )

        rc, _ = self._init(["", "triax"], str(proj))

        assert rc == 0
        assert _squash("の設定はまだありません") not in _squash(capsys.readouterr().out)

    def test_init_rerun_preserves_registry_and_settings(self, tmp_path):
        """AC-2: org_id 付き登録済みプロジェクトでの再走（全プロンプト空 Enter）は何も変えない。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj, name="Client A", org_id="acme")
        pr.set_favorite(proj, True)
        ps.set_value(proj, "project.type", "strategy")
        settings_before = (proj / ".doggies" / "settings.json").read_text(encoding="utf-8")
        registry_before = pr.registry_path().read_text(encoding="utf-8")

        rc, _ = self._init(["", ""], str(proj))

        assert rc == 0
        assert (proj / ".doggies" / "settings.json").read_text(encoding="utf-8") == settings_before
        assert pr.registry_path().read_text(encoding="utf-8") == registry_before

    def test_init_skip_leaves_channel_unset(self, tmp_path):
        """AC-3: 未設定状態で全プロンプトを skip しても正常終了し、何も書かれない。"""
        proj = tmp_path / "bare"
        proj.mkdir()

        rc, _ = self._init(["", ""], str(proj))

        assert rc == 0
        assert not (proj / ".doggies" / "settings.json").exists()  # 何も設定しなければ作らない
        assert [p.path for p in pr.load_projects()] == [str(proj.resolve())]

    def test_init_invalid_menu_input_reprompts(self, tmp_path):
        """AC-4: 範囲外・非数値の入力では確定せず再プロンプトされる。"""
        proj = tmp_path / "bare"
        proj.mkdir()

        rc, ask = self._init(["99", "abc", "2", ""], str(proj))

        assert rc == 0
        loaded = Settings.from_file(proj / ".doggies" / "settings.json")
        assert loaded.project.type is list(ProjectType)[1]
        assert ask.call_count == 4  # 種別 3 回（不正 2 + 確定 1）+ org 1 回（channel の質問は #2495 で廃止）

    def test_init_defaults_to_cwd(self, tmp_path, monkeypatch):
        """AC-8: 引数なし（default="."）はカレントディレクトリを対象にする。"""
        proj = tmp_path / "here"
        proj.mkdir()
        monkeypatch.chdir(proj)

        rc, _ = self._init(["", ""])

        assert rc == 0
        assert [p.path for p in pr.load_projects()] == [str(proj.resolve())]

    def test_init_missing_dir_errors_and_guides_to_create(self, tmp_path, capsys):
        """AC-9: 存在しないパスは exit 非 0 + create 案内。フォルダもレジストリも変化しない。"""
        missing = tmp_path / "missing"
        with patch(
            "doggies.commands.project.Prompt.ask",
            side_effect=AssertionError("存在しない dir ではプロンプト前に return すべき"),
        ):
            rc = cmd.run_init(str(missing))

        assert rc == 1
        out = capsys.readouterr().out
        assert "doggies project create" in out
        assert not missing.exists()
        assert pr.load_projects() == []


def _ensure(path: Path) -> int:
    return cmd.run_import(str(path), ensure=True, json_output=True)


class TestMaintenanceSeed:
    """#3613: 空の新しいプロジェクトにだけ、整理方針の初期設定を対象別に置く。"""

    _FILES = tuple(f".doggies/maintenance/{target}/MAINTENANCE.md" for target in ("minutes", "data", "work"))

    @pytest.mark.parametrize("how", ["create", "ensure", "init"])
    def test_empty_new_project_gets_three_settings_with_method_and_examples(self, tmp_path, how):
        """AC-1: create・import --ensure・init で空の新規案件を用意すると、3 対象の設定が指定の場所にでき、
        整理方式と格納例がある。"""
        from doggies.commands.doberman import maintenance as layouts

        project = tmp_path / "NewProj"
        if how == "create":
            assert cmd.run_create(str(project), json_output=True) == 0
        else:
            project.mkdir()
            run = _run_init_quietly if how == "init" else _ensure
            assert run(project) == 0
        for relative in self._FILES:
            text = (project / relative).read_text(encoding="utf-8")
            assert "organize: month" in text
            assert "格納例" in text
        assert "2_Data/202611/20261130_売上明細/売上明細.xlsx" in (project / self._FILES[1]).read_text(encoding="utf-8")
        assert "1_Communication/Minutes/2025/202512/" in (project / self._FILES[0]).read_text(encoding="utf-8")
        assert "3_Work/202610/" in (project / self._FILES[2]).read_text(encoding="utf-8")
        for target in ("minutes", "data", "work"):
            loaded = layouts.read(project, target)
            assert loaded.outcome == "loaded"
            assert loaded.path == f".doggies/maintenance/{target}/MAINTENANCE.md"
            assert loaded.organize == "month"
        assert layouts.read(project, "data").folders == ("Reference",)

    def test_edited_settings_survive_reinit_byte_for_byte(self, tmp_path):
        """AC-3: 利用者が編集した設定は、再初期化（init・import --ensure）の後もバイト単位で同じ。"""
        project = tmp_path / "NewProj"
        assert cmd.run_create(str(project), json_output=True) == 0
        edited = project / self._FILES[1]
        edited.write_bytes(b"---\norganize: month\n---\n\xe7\xb7\xa8\xe9\x9b\x86\r\n")
        removed = project / self._FILES[0]
        removed.unlink()
        before = edited.read_bytes()

        assert _run_init_quietly(project) == 0
        assert cmd.run_import(str(project), ensure=True, json_output=True) == 0

        assert edited.read_bytes() == before
        assert not removed.exists()  # 消したものも戻さない（空でない案件には置かない）

    @pytest.mark.parametrize("how", ["ensure", "init"])
    def test_existing_project_gets_no_settings(self, tmp_path, how):
        """AC-4: 既存の案件（中身のあるフォルダ。隠しファイルだけでも）へは、ひな形を足さない。"""
        for name, prepare in (
            ("with_charter", lambda p: (p / "0_KeyContext").mkdir(parents=True)),
            ("with_hidden", lambda p: (p.mkdir(), (p / ".DS_Store").write_bytes(b"x"))),
        ):
            project = tmp_path / how / name
            project.parent.mkdir(parents=True, exist_ok=True)
            prepare(project)
            run = _run_init_quietly if how == "init" else _ensure
            assert run(project) == 0
            assert not (project / ".doggies" / "maintenance").exists()
