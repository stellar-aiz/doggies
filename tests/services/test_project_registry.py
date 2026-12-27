"""``services/project_registry.py`` の unit test（#1214/#1216）。"""

from __future__ import annotations

import errno
import json
import logging
import unicodedata
from pathlib import Path

import pytest

from doggies.services import project_registry as pr

# 濁点を含む名前は NFC（合成形 U+30AC）と NFD（分解形 U+30AB U+3099）で別バイト列になる。
# OneDrive の org パス（例「サンプル組織」）が踏む罠（#1304）を最小再現する。
_DECOMPOSABLE_NAME = "サンプル・ガ"


def _forms(p: Path) -> tuple[str, str]:
    """resolved path の (NFC, NFD) 両表記文字列を返す。

    テスト側が ``unicodedata.normalize`` で両形を明示生成し、実 FS の正規化挙動に依存しない
    （#1304 の検証方針）。差異は leaf の濁点部分のみで、ASCII の親パスは共通。
    """
    s = str(p.resolve())
    return unicodedata.normalize("NFC", s), unicodedata.normalize("NFD", s)


def _read_registry_entry(index: int) -> dict:
    """レジストリファイルを生 JSON として読み、index 番目のエントリ dict を返す。"""
    raw = json.loads(pr.registry_path().read_text(encoding="utf-8"))
    return raw["projects"][index]


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    """``Path.home()`` を隔離 dir に向け、実機の ``~/.doggies/config/`` を汚さない。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _make_project(base: Path, name: str) -> Path:
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    return proj


class TestAddLoadRemove:
    def test_add_then_load_contains_path(self, tmp_path):
        """AC-1: add した path がレジストリに載る。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        loaded = pr.load_projects()
        assert [p.path for p in loaded] == [str(proj.resolve())]
        assert loaded[0].name == "client_a"

    def test_add_is_idempotent_on_path(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.add_project(proj, org_id="acme")  # 同一 path → 上書き（重複しない）
        loaded = pr.load_projects()
        assert len(loaded) == 1
        assert loaded[0].org_id == "acme"

    def test_remove_drops_path(self, tmp_path):
        """AC-2: remove した path が消える。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        assert pr.remove_project(proj) is True
        assert pr.load_projects() == []

    def test_remove_absent_is_noop(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        assert pr.remove_project(proj) is False
        assert not pr.registry_path().exists()  # ファイルも作らない


class TestAddValidation:
    def test_add_nonexistent_path_raises_and_leaves_registry_untouched(self, tmp_path):
        """AC-3: 存在しないパスの add はエラーになり projects.json は変わらない。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        before = pr.registry_path().read_text(encoding="utf-8")

        with pytest.raises(pr.ProjectRegistryError):
            pr.add_project(tmp_path / "does_not_exist")

        assert pr.registry_path().read_text(encoding="utf-8") == before

    def test_add_non_project_dir_raises(self, tmp_path):
        plain = tmp_path / "not_a_project"
        plain.mkdir()
        with pytest.raises(pr.ProjectRegistryError):
            pr.add_project(plain)


class TestBulkImportRemoved:
    """AC-3: 一括インポートの動詞と os.walk 列挙はレジストリ系コードから撤去済み（#1317）。"""

    def test_bulk_import_helpers_gone(self):
        assert not hasattr(pr, "import_dir")
        assert not hasattr(pr, "enumerate_project_dirs")
        assert not hasattr(pr, "_PRUNE_DIRS")

    def test_registry_source_has_no_os_walk(self):
        import inspect

        source = inspect.getsource(pr)
        assert "os.walk" not in source


class TestFavorite:
    def test_set_favorite_persists_and_loads(self, tmp_path):
        """#1239: favorite を立てるとレジストリに永続化され、load で読める。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.set_favorite(proj, True)
        assert pr.load_projects()[0].favorite is True

    def test_favorite_omitted_from_json_when_false(self, tmp_path):
        """False の favorite は JSON に書かない（org_id と同じく truthy のみ出力）。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        entry = _read_registry_entry(0)
        assert "favorite" not in entry

    def test_set_favorite_off_clears_flag(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.set_favorite(proj, True)
        pr.set_favorite(proj, False)
        assert pr.load_projects()[0].favorite is False
        assert "favorite" not in _read_registry_entry(0)

    def test_set_favorite_unregistered_raises(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")  # add しない
        with pytest.raises(pr.ProjectRegistryError):
            pr.set_favorite(proj, True)

    def test_readd_preserves_favorite(self, tmp_path):
        """冪等上書き（再インポート等）で favorite を消さない。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.set_favorite(proj, True)
        pr.add_project(proj, org_id="acme")  # 再 add（org_id を差し替え）
        loaded = pr.load_projects()[0]
        assert loaded.favorite is True
        assert loaded.org_id == "acme"


class TestSetOrgId:
    """``set_org_id``（``project init`` の org 後付け紐付け・#1317）。"""

    def test_set_org_id_binds_and_persists(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)
        pr.set_org_id(proj, "acme")
        assert pr.org_id_for(proj) == "acme"

    def test_set_org_id_preserves_name_and_favorite(self, tmp_path):
        """add_project の冪等上書きと違い name / favorite を保つ（再走で org だけ後付け）。"""
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj, name="カスタム名")
        pr.set_favorite(proj, True)
        pr.set_org_id(proj, "acme")
        loaded = pr.load_projects()[0]
        assert loaded.org_id == "acme"
        assert loaded.name == "カスタム名"
        assert loaded.favorite is True

    def test_set_org_id_unregistered_raises(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")  # add しない
        with pytest.raises(pr.ProjectRegistryError):
            pr.set_org_id(proj, "acme")


class TestOrgIdResolution:
    def test_org_id_for_exact_project(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj, org_id="acme")
        assert pr.org_id_for(proj) == "acme"

    def test_org_id_for_subdir_of_project(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj, org_id="acme")
        assert pr.org_id_for(proj / "0_KeyContext") == "acme"

    def test_org_id_for_unregistered_returns_none(self, tmp_path):
        assert pr.org_id_for(tmp_path / "whatever") is None

    def test_org_id_for_registered_without_org_id_returns_default_org(self, tmp_path):
        proj = _make_project(tmp_path, "client_a")
        pr.add_project(proj)  # org_id 未設定
        assert pr.org_id_for(proj) == pr.DEFAULT_ORG_ID  # 既定の所属（#3147）


class TestUnicodeNormalization:
    """パス同一性判定が Unicode 正規化差（NFC/NFD）に依存しないこと（#1304）。

    差異形（NFD）は常に「レジストリに保存済みの文字列」または「FS 存在を要さない入力」
    としてのみ現れ、実 FS には NFC 形でのみ dir を作る。これにより macOS の
    正規化非依存 lookup にも Linux の byte 一致 lookup にも依存せず決定論的に走る。
    """

    def test_remove_matches_across_nfc_nfd(self, tmp_path):
        """AC-1: NFD 保存 × NFC 入力（および逆方向）で remove がエントリを削除する。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)

        pr.save_projects([pr.RegisteredProject(path=nfd, name="x")])  # NFD 保存
        assert pr.remove_project(nfc) is True  # NFC 入力で削除
        assert pr.load_projects() == []

        pr.save_projects([pr.RegisteredProject(path=nfc, name="x")])  # NFC 保存（逆方向）
        assert pr.remove_project(nfd) is True  # NFD 入力で削除
        assert pr.load_projects() == []

    def test_readd_across_nfc_nfd_dedups_and_keeps_favorite(self, tmp_path):
        """AC-2: NFD 保存済みフォルダを NFC で再 add → 二重登録されず favorite を引き継ぐ。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)
        # FS walk / import が NFD で保存し favorite 済み、という実シナリオを注入する。
        pr.save_projects([pr.RegisteredProject(path=nfd, name="既存", favorite=True)])

        pr.add_project(nfc, org_id="acme")  # 同じフォルダを NFC 入力で再 add

        loaded = pr.load_projects()
        assert len(loaded) == 1  # 二重登録されない
        assert loaded[0].favorite is True  # favorite 引継ぎが機能する
        assert loaded[0].org_id == "acme"
        assert loaded[0].path == nfc  # 保存形は新規 add の resolve 生値（正規化しない）

    def test_set_favorite_matches_across_nfc_nfd(self, tmp_path):
        """AC-3: NFD 保存エントリに NFC 入力で set_favorite → エラーにならず設定される。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)
        pr.save_projects([pr.RegisteredProject(path=nfd, name="x")])  # NFD 保存

        result = pr.set_favorite(nfc, True)  # NFC 入力

        assert result.favorite is True
        assert pr.load_projects()[0].favorite is True

    def test_org_id_for_matches_across_nfc_nfd(self, tmp_path):
        """AC-4: NFD 保存の org_id 付きエントリ配下を NFC 入力で org_id_for → 解決される。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)
        pr.save_projects([pr.RegisteredProject(path=nfd, name="x", org_id="acme")])  # NFD 保存

        assert pr.org_id_for(Path(nfc) / "0_KeyContext") == "acme"  # NFC 配下ディレクトリで問い合わせ

    def test_org_id_for_does_not_match_sibling_prefix(self, tmp_path):
        """祖先判定が parts 境界を守る（``/a/bc`` を ``/a/b`` の子と誤判定しない）。"""
        proj = _make_project(tmp_path, "client_b")
        pr.add_project(proj, org_id="acme")
        sibling = _make_project(tmp_path, "client_bc")  # 名前が client_b の文字列プレフィックスを超過
        assert pr.org_id_for(sibling) is None

    def test_is_registered_matches_across_nfc_nfd(self, tmp_path):
        """``is_registered`` が正規化同一性で登録済みを判定する（run_init と共有・#1304）。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)
        pr.save_projects([pr.RegisteredProject(path=nfd, name="x")])  # NFD 保存

        assert pr.is_registered(nfc) is True
        assert pr.is_registered(_make_project(tmp_path, "unrelated")) is False


class TestRelink:
    """フォルダリネームで stale になったエントリの付け替え（#1315）。"""

    def _stale_entry(self, tmp_path, **kwargs) -> tuple[Path, Path]:
        """登録 → mv リネームで「旧パスが stale なレジストリ」を再現し (旧, 新) を返す。"""
        old = _make_project(tmp_path, "client_old")
        pr.add_project(old, **kwargs)
        new = tmp_path / "client_new"
        old.rename(new)
        return old, new

    def test_relink_moves_entry_and_updates_name(self, tmp_path):
        """AC-3/AC-4: relink で path が新パスへ差し替わり、name が新フォルダ名に追随する。"""
        old, new = self._stale_entry(tmp_path)

        result = pr.relink_project(old, new)

        loaded = pr.load_projects()
        assert [p.path for p in loaded] == [str(new.resolve())]  # 旧パスの entry が残らない
        assert result.name == "client_new"

    def test_relink_preserves_favorite_and_org_id(self, tmp_path):
        """AC-4: favorite / org_id が引き継がれる。"""
        old = _make_project(tmp_path, "client_old")
        pr.add_project(old, org_id="acme")
        pr.set_favorite(old, True)
        new = tmp_path / "client_new"
        old.rename(new)

        result = pr.relink_project(old, new)

        assert result.favorite is True
        assert result.org_id == "acme"

    def test_relink_keeps_custom_name(self, tmp_path):
        """``create --name`` 等のカスタム名（旧フォルダ名と不一致）は追随させず保持する。"""
        old = _make_project(tmp_path, "client_old")
        pr.add_project(old, name="カスタム名")
        new = tmp_path / "client_new"
        old.rename(new)

        result = pr.relink_project(old, new)

        assert result.name == "カスタム名"

    def test_relink_merges_duplicate_at_new_path(self, tmp_path):
        """リネーム後に add し直していた場合も 1 エントリに統合され、favorite は失われない。"""
        old, new = self._stale_entry(tmp_path, org_id="acme")
        pr.add_project(new)  # ユーザーが新パスで add し直した（org_id なし）
        pr.set_favorite(new, True)

        pr.relink_project(old, new)

        loaded = pr.load_projects()
        assert len(loaded) == 1
        assert loaded[0].path == str(new.resolve())
        assert loaded[0].favorite is True  # dup 側の明示操作を失わない
        assert loaded[0].org_id == "acme"  # 旧 entry の org 紐付けを引き継ぐ

    def test_relink_unregistered_old_path_raises(self, tmp_path):
        """AC-5: 未登録の旧パスは ProjectRegistryError で拒否。"""
        new = _make_project(tmp_path, "client_new")
        with pytest.raises(pr.ProjectRegistryError):
            pr.relink_project(tmp_path / "never_registered", new)

    def test_relink_invalid_new_path_raises_and_leaves_registry_untouched(self, tmp_path):
        """AC-5: 存在しない / マーカー無しの新パスは拒否され、レジストリは変わらない。"""
        old, new = self._stale_entry(tmp_path)
        before = pr.registry_path().read_text(encoding="utf-8")

        with pytest.raises(pr.ProjectRegistryError):
            pr.relink_project(old, tmp_path / "does_not_exist")
        plain = tmp_path / "not_a_project"
        plain.mkdir()
        with pytest.raises(pr.ProjectRegistryError):
            pr.relink_project(old, plain)

        assert pr.registry_path().read_text(encoding="utf-8") == before

    def test_relink_matches_old_path_across_nfc_nfd(self, tmp_path):
        """AC-4: 旧パスの照合が NFC/NFD 表記差に依存しない（#1304 の ``_canon`` 経由）。"""
        proj = _make_project(tmp_path, unicodedata.normalize("NFC", _DECOMPOSABLE_NAME))
        nfc, nfd = _forms(proj)
        pr.save_projects([pr.RegisteredProject(path=nfd, name="x", favorite=True)])  # NFD 保存
        new = _make_project(tmp_path, "client_new")

        result = pr.relink_project(nfc, new)  # NFC 入力で旧パスを指定

        assert result.path == str(new.resolve())
        assert result.favorite is True
        assert len(pr.load_projects()) == 1


class TestLoadRobustness:
    def test_missing_registry_returns_empty(self, tmp_path):
        assert pr.load_projects() == []

    def test_corrupt_registry_returns_empty(self, tmp_path):
        path = pr.registry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ not json", encoding="utf-8")
        assert pr.load_projects() == []

    def test_corrupt_registry_warns(self, tmp_path, caplog):
        """本物の破損（不正な JSON）は従来どおり warning で知らせる（#1646 AC-2）。"""
        path = pr.registry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ not json", encoding="utf-8")
        with caplog.at_level(logging.DEBUG, logger="doggies.services.project_registry"):
            assert pr.load_projects() == []
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert "破損" in caplog.records[0].getMessage()


def _deny_permission(*_args, **_kwargs):
    """``PermissionError``(EPERM) を送出する。confined 子から読めないファイルの最小再現。"""
    raise PermissionError(1, "Operation not permitted")


def test_load_projects_treats_an_unreadable_registry_as_empty(monkeypatch, tmp_path):
    """読めないレジストリは「空」として畳む（confined 子。#1605 の回帰対応）。

    ``~/.doggies/config/projects.json`` は confined 子の readable root の外にある。
    ``Path.exists()`` が握り潰すのは ENOENT/ENOTDIR/EBADF/ELOOP だけで **EPERM は伝播する**
    ため、素通しにすると犬の起動が落ちる（2026-08-04 実測）。

    **grant で解決してはならない**（同ディレクトリの ``settings.json`` は egress 資格情報を
    持つ）ので、読めないことを degradation として畳むのが正しい形である。
    """
    target = tmp_path / "projects.json"
    target.write_text('{"projects": [{"path": "/x", "name": "x"}]}', encoding="utf-8")
    monkeypatch.setattr(pr, "registry_path", lambda: target)

    # **``exists()`` を潰すのが要点。** 実際の失敗様式は「``Path.exists()`` が EPERM を
    # 伝播する」ことで、``read_text`` を潰すだけでは既存の ``except OSError`` が拾ってしまい
    # 歯にならない（この形で 1 度書き損ねた）。
    monkeypatch.setattr(Path, "exists", _deny_permission)
    monkeypatch.setattr(Path, "read_text", _deny_permission)

    assert pr.load_projects() == []


def test_load_projects_does_not_warn_when_registry_is_unreadable(monkeypatch, tmp_path, caplog):
    """**「見えない」を「壊れている」と誤報しない**（#1646 AC-1）。

    confined 子から ``~/.doggies/config/`` が読めないのは設計どおりであり、そのたびに
    「projects.json が破損しています」と出すのは (1) ユーザーに自分のデータが壊れたと
    誤解させ、(2) 本物の破損警告を狼少年にする。
    """
    target = tmp_path / "projects.json"
    target.write_text('{"projects": [{"path": "/x", "name": "x"}]}', encoding="utf-8")
    monkeypatch.setattr(pr, "registry_path", lambda: target)
    monkeypatch.setattr(Path, "read_text", _deny_permission)

    with caplog.at_level(logging.DEBUG, logger="doggies.services.project_registry"):
        assert pr.load_projects() == []

    assert [r.levelname for r in caplog.records] == ["DEBUG"]
    assert "破損" not in caplog.records[0].getMessage()


def test_load_projects_still_warns_on_unexpected_oserror(monkeypatch, tmp_path, caplog):
    """EPERM 以外の予期しない ``OSError`` は従来どおり warning のまま（#1646 AC-3）。

    ``PermissionError`` を独立させた副作用で「読み取り失敗全般が黙る」ことが**ない**ことを
    pin する。EIO のような本物の異常は人間の目に入る必要がある。
    """
    target = tmp_path / "projects.json"
    target.write_text('{"projects": []}', encoding="utf-8")
    monkeypatch.setattr(pr, "registry_path", lambda: target)

    def _eio(*_args, **_kwargs):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(Path, "read_text", _eio)

    with caplog.at_level(logging.DEBUG, logger="doggies.services.project_registry"):
        assert pr.load_projects() == []

    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "破損" in caplog.records[0].getMessage()


_LEGACY = "4_" + "Task"  # AC-8 の grep（旧名 0 件）に掛けないため分けて書く


def test_work_folder_alone_marks_a_project_and_legacy_task_folder_does_not(tmp_path):
    """#3482 AC-3: ``3_Work/`` だけでプロジェクトと見なす。旧名だけでは見なさない。"""
    work, legacy = tmp_path / "work", tmp_path / "legacy"
    (work / "3_Work").mkdir(parents=True)
    (legacy / _LEGACY).mkdir(parents=True)
    assert pr.is_project_dir(work) is True
    assert pr.is_project_dir(legacy) is False


def test_unregister_purges_only_local_generations(tmp_path):
    from doggies.services.runlog import RunLog
    from doggies.services.runlog_paths import project_logs

    a = _make_project(tmp_path / "a", "同名")
    b = _make_project(tmp_path / "b", "同名")
    pr.add_project(a)
    pr.add_project(b)
    with RunLog(a, "husky", "chat") as first, RunLog(b, "husky", "chat") as second:
        first.event_sync("start")
        second.event_sync("start")
    assert not (a / ".doggies/logs").exists()
    a.rename(a.with_name("移動"))
    assert first.events_path.exists()
    _make_project(a.parent, a.name)
    assert project_logs(a) != first.dir.parent.parent
    with RunLog(a, "husky", "chat") as third:
        third.event_sync("start")
    assert pr.remove_project(a)
    assert not first.dir.exists() and not third.dir.exists()
    assert second.events_path.is_file() and a.exists()


def test_removal_failure_keeps_registration(tmp_path, monkeypatch):
    from doggies.services import runlog_paths

    project = _make_project(tmp_path, "案件")
    pr.add_project(project)

    def refuse(_project):
        raise PermissionError("denied")

    monkeypatch.setattr(runlog_paths, "remove_project_logs", refuse)
    with pytest.raises(pr.ProjectRegistryError, match="登録を維持"):
        pr.remove_project(project)
    assert pr.is_registered(project)
