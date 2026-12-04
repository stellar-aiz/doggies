"""``doggies org`` の unit test（#1364）。

``Path.home()`` を ``tmp_path`` へ向け、``projects.json`` と ``orgs/*/`` を fixture で組む
（``tests/commands/test_project_settings.py`` / ``tests/commands/test_project_cli.py`` と同じ隔離）。
実 ``$HOME`` / 実 Slack には一切触れない。

fixture は**本番と同じ書き込み経路**（``add_project`` / ``Settings.to_json``）で組む。
生 dict を流し込むと保存形式とズレて「読めていないのに
テストは通る」偽陰性を作る（実際、secret は ``env.SLACK_BOT_USER_OAUTH_TOKEN`` にネストされる）。
"""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from rich.console import Console

from doggies.cli import cli
from doggies.commands import org as org_cmd
from doggies.commands.console_encoding import MARK_NG, MARK_OK, MARK_WARN
from doggies.commands import project_settings as ps
from doggies.models.settings import Settings
from doggies.services.project_registry import add_project
from tests.commands.conftest import make_project_dir as _make_project
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path: Path) -> Path:
    """``Path.home()`` を隔離 dir に向ける（レジストリ / org ストレージが実 HOME を汚さない）。"""
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: isolated))
    return isolated


@pytest.fixture(autouse=True)
def wide_console(monkeypatch) -> None:
    """rich の折り返しが長いパスを分断しないよう、検証中だけ幅を固定する（#2117）。

    **``COLUMNS`` 経由では効かない。** rich は Console を**構築した時点**で ``COLUMNS`` を読んで
    幅を焼き付け、以降 ``self._width`` が埋まっている限り環境を読み直さない。``org`` の console は
    モジュール import 時（＝ collection 時）に作られるので、実行環境に ``COLUMNS`` が既に在ると
    テスト中の ``monkeypatch.setenv`` は素通りし、80 桁で折り返した出力に対して assert すること
    になる。#2117 で全スイートを並列化したとき CI で実際に踏んだ。

    env という側チャネルではなく console そのものを差し替えれば、実行環境が ``COLUMNS`` を
    持っていようが tty だろうが結果が変わらない。
    """
    monkeypatch.setattr(org_cmd, "console", Console(highlight=False, width=500))


def _register(base: Path, name: str, org_id: str = "") -> Path:
    """project marker 付きフォルダを作り、本番の ``add_project`` でレジストリへ登録する。"""
    proj = _make_project(base, name)
    add_project(proj, name=name, org_id=org_id)
    return proj


def _write_org_settings(home: Path, org_id: str, values: dict[str, str]) -> Path:
    """org 層 settings.json を実際の保存形式（``FIELDS`` の setter + ``to_json``）で書く。"""
    settings = Settings()
    for key, value in values.items():
        ps.FIELDS[key].set(settings, value)
    path = user_config_dir(home) / "orgs" / org_id / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings.to_json(), encoding="utf-8")
    return path


def _invoke(argv: list[str]):
    return CliRunner().invoke(cli, argv)


def _row(output: str, org_id: str) -> str:
    """``org list`` の出力から ``org_id`` で始まる行を 1 本取り出す。"""
    matches = [line for line in output.splitlines() if line.startswith(org_id)]
    assert len(matches) == 1, f"{org_id!r} の行が 1 本ではありません: {output!r}"
    return matches[0]


def _fixture_two_orgs(home: Path, tmp_path: Path) -> None:
    """AC-1 の fixture: org a に 2 件・org b に 1 件・org 無し 1 件、orgs/a/settings.json のみ実在。"""
    _register(tmp_path, "a1", org_id="a")
    _register(tmp_path, "a2", org_id="a")
    _register(tmp_path, "b1", org_id="b")
    _register(tmp_path, "solo")
    _write_org_settings(home, "a", {})


class TestOrgList:
    def test_union_marks_declared_only_org(self, home: Path, tmp_path: Path) -> None:
        """AC-1: 宣言だけで org 層設定が無い org に警告が付き、org_id 無し project は既定の所属の行になる（#3147）。"""
        _fixture_two_orgs(home, tmp_path)

        result = _invoke(["org", "list"])

        assert result.exit_code == 0, result.output
        assert _row(result.output, "a").split() == ["a", "a", "2", MARK_OK]  # 警告なし
        row_b = _row(result.output, "b")
        assert row_b.split()[:4] == ["b", "b", "1", MARK_NG]
        assert f"{MARK_WARN} 宣言のみ" in row_b
        # org_id を持たない project は既定の所属の行に数え、警告を付けない（行数はヘッダ + 3 org）
        assert _row(result.output, "_default").split() == ["_default", "既定の所属", "1", MARK_NG]
        assert len([ln for ln in result.output.splitlines() if ln.strip()]) == 4
        assert "solo" not in result.output

    def test_orphan_storage_appears_with_zero_projects(self, home: Path, tmp_path: Path) -> None:
        """AC-2: 所属 project が無くストレージだけある org が孤児として一覧に出る（和集合）。"""
        _register(tmp_path, "p", org_id="a")
        _write_org_settings(home, "a", {})
        _write_org_settings(home, "c", {})

        result = _invoke(["org", "list"])

        assert result.exit_code == 0, result.output
        row_c = _row(result.output, "c")
        assert row_c.split()[:4] == ["c", "c", "0", MARK_OK]
        assert f"{MARK_WARN} 孤児" in row_c

    def test_empty_registry_and_storage(self) -> None:
        """org が 1 つも無いとき、traceback を出さず案内して exit 0 になる。"""
        result = _invoke(["org", "list"])
        assert result.exit_code == 0, result.output
        assert "org がありません" in result.output


class TestOrgShow:
    def test_shows_projects_storage_and_settings(self, home: Path, tmp_path: Path) -> None:
        """AC-3: 所属 project の name / path・ストレージ実在・設定 key を表示する。"""
        proj1 = _register(tmp_path, "client_a", org_id="a")
        proj2 = _register(tmp_path, "client_b", org_id="a")
        # 非 secret な設定 key を 1 つ入れる（`sharepoint_base_url` は Settings.to_dict が
        # 書き戻さない既知の非対称があるため fixture には使わない。PR の越境・残置判断参照）。
        _write_org_settings(home, "a", {"myself.email": "me@example.com"})

        result = _invoke(["org", "show", "a"])

        assert result.exit_code == 0, result.output
        assert "org: a" in result.output
        assert f"storage: {user_config_dir(home) / 'orgs' / 'a'}" in result.output
        assert "（未作成）" not in result.output
        assert f"- client_a ({proj1})" in result.output
        assert f"- client_b ({proj2})" in result.output
        assert "myself.email = me@example.com" in result.output

    def test_declared_only_org_reports_missing_storage(self, tmp_path: Path) -> None:
        """AC-3: ストレージ未作成の org は「未作成」と user 層フォールバック警告を出す。"""
        proj = _register(tmp_path, "maple-bowl", org_id="triax")

        result = _invoke(["org", "show", "triax"])

        assert result.exit_code == 0, result.output
        assert "（未作成）" in result.output
        assert f"- maple-bowl ({proj})" in result.output
        assert "settings: なし" in result.output
        assert "user 層へフォールバック" in result.output

    def test_secret_values_are_masked(self, home: Path, tmp_path: Path) -> None:
        """AC-4: secret の値（connector が org 層に宣言した token。#2495）がマスクされ、平文が出力に現れない。"""
        from tests.services import fake_connector
        from tests.services.fake_connector import setting

        fake_connector.install(home / ".doggies" / "connectors", "chat", {"token": setting("org", secret=True)})
        token = "xoxb-1234567890-super-secret-abcd"
        _register(tmp_path, "p", org_id="a")
        path = user_config_dir(home) / "orgs" / "a" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"connectors": {"chat": {"token": token}}}), encoding="utf-8")

        result = _invoke(["org", "show", "a"])

        assert result.exit_code == 0, result.output
        assert token not in result.output
        assert "connectors.chat.token = ***abcd" in result.output

    def test_broken_settings_json_degrades_without_traceback(self, home: Path, tmp_path: Path) -> None:
        """壊れた org 層 settings.json は点検を落とさず、読み取り失敗として報告される。"""
        _register(tmp_path, "p", org_id="a")
        _write_org_settings(home, "a", {}).write_text("{ not json", encoding="utf-8")

        result = _invoke(["org", "show", "a"])

        assert result.exit_code == 0, result.output
        assert "Traceback" not in result.output
        assert "settings: 読み取り失敗" in result.output

    def test_orphan_with_untouched_settings_file_reports_no_settings(self, home: Path, tmp_path: Path) -> None:
        """ファイルはあるが既定値のままの org は「settings: なし」（警告は孤児側にだけ付く）。"""
        _register(tmp_path, "p", org_id="a")
        _write_org_settings(home, "c", {})

        result = _invoke(["org", "show", "c"])

        assert result.exit_code == 0, result.output
        assert "whisper.system_audio" not in result.output  # 未設定 key を並べない
        assert "settings: なし" in result.output
        assert "user 層へフォールバック" not in result.output  # 所属 project が無いので宣言のみではない
        assert f"{MARK_WARN} 孤児" in result.output

    def test_unknown_org_exits_one_without_traceback(self, tmp_path: Path) -> None:
        """AC-5: 未知の org id は案内メッセージ + exit 1（traceback を出さない）。"""
        _register(tmp_path, "p", org_id="a")

        result = _invoke(["org", "show", "nope"])

        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Traceback" not in result.output
        assert "org が見つかりません: nope" in result.output


class TestReadOnly:
    def test_list_and_show_do_not_touch_the_filesystem(self, home: Path, tmp_path: Path) -> None:
        """AC-6: list / show の実行前後で projects.json・orgs/ 配下が一切変化しない。"""
        _fixture_two_orgs(home, tmp_path)
        user_dir = user_config_dir(home)

        def snapshot() -> dict[str, bytes | None]:
            # dir は None、file は中身。dir/file の入れ替わりも検知できる。
            return {
                str(p.relative_to(user_dir)): p.read_bytes() if p.is_file() else None
                for p in sorted(user_dir.rglob("*"))
            }

        before = snapshot()
        assert _invoke(["org", "list"]).exit_code == 0
        assert _invoke(["org", "show", "a"]).exit_code == 0
        assert _invoke(["org", "show", "b"]).exit_code == 0  # ストレージ未作成の org を触っても作らない
        assert _invoke(["org", "show", "nope"]).exit_code == 1
        assert snapshot() == before
        # 「宣言のみ」org のストレージ dir が read で生えていないことを明示的に押さえる
        assert not (user_dir / "orgs" / "b").exists()


class TestSurface:
    def test_only_read_verbs_and_set_name_are_registered(self) -> None:
        """AC-7: org はトップレベル。読み取り 2 動詞と表示名の set-name（#3148）だけ（名簿は切り離した・#3621）。"""
        group = cli.commands.get("org")  # `doggies tool org` / `doggies project org` ではない
        assert isinstance(group, click.Group)
        assert set(group.commands) == {"list", "show", "set-name"}  # 所属の作成・削除の動詞は存在しない

        result = _invoke(["org", "--help"])

        assert result.exit_code == 0, result.output
        assert "list" in result.output and "show" in result.output

    def test_collect_orgs_is_sorted_by_org_id(self, home: Path, tmp_path: Path) -> None:
        """一覧の順序が org_id 昇順で決定論的（宣言側 / ストレージ側の混在でも安定）。"""
        _register(tmp_path, "p1", org_id="zeta")
        _register(tmp_path, "p2", org_id="beta")
        _write_org_settings(home, "alpha", {})
        assert [view.org_id for view in org_cmd.collect_orgs()] == ["alpha", "beta", "zeta"]

    def test_registry_fixture_uses_production_schema(self, home: Path, tmp_path: Path) -> None:
        """fixture が本番の書き込み経路を通っていること（レジストリ schema のドリフト検知）。"""
        _register(tmp_path, "p", org_id="acme")
        raw = json.loads((user_config_dir(home) / "projects.json").read_text(encoding="utf-8"))
        assert raw["projects"][0]["org_id"] == "acme"


class TestLeftoverMembersJson:
    def test_existing_members_json_is_neither_shown_nor_touched(self, home: Path, tmp_path: Path) -> None:
        """#3168 AC-2: 取り除いた担当者マスタの members.json があっても、表示に出ず、読みも変えもしない。"""
        proj = _register(tmp_path, "client_a", org_id="a")
        _write_org_settings(home, "a", {})
        org_file = user_config_dir(home) / "orgs" / "a" / "members.json"
        project_file = proj / ".doggies" / "members.json"
        for path in (org_file, project_file):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"members": [{"name": "N", "email": "n@example.com"}]}), encoding="utf-8")
        before = {path: path.read_bytes() for path in (org_file, project_file)}

        for argv in (["org", "list"], ["org", "show", "a"], ["project", "list"]):
            result = _invoke(argv)
            assert result.exit_code == 0, result.output
            assert "members:" not in result.output.lower() and "MEMBERS" not in result.output
            assert "n@example.com" not in result.output

        assert {path: path.read_bytes() for path in before} == before


class TestOrgListJson:
    def test_json_lists_orgs_with_default_first_even_without_projects(self, home: Path, tmp_path: Path) -> None:
        """#3166: desktop の所属の一覧。既定の所属は案件も実体も無くても常に先頭に出し、表示名は付けたものだけ。"""
        _register(tmp_path, "client", org_id="acme")
        _write_org_settings(home, "solo-org", {})  # 案件が 0 件の所属
        result = _invoke(["org", "list", "--json"])
        assert result.exit_code == 0, result.output
        record = json.loads(result.output)
        assert record["event"] == "orgs_listed"
        assert [(o["org_id"], o["is_default"], o["project_count"], o["name"]) for o in record["payload"]["orgs"]] == [
            ("_default", True, 0, None),
            ("acme", False, 1, None),
            ("solo-org", False, 0, None),
        ]
        assert "roster" not in record["payload"]["orgs"][1]  # 名簿は所属と結び付かない（#3621）
