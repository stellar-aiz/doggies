"""Shared fixtures for characterization tests."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from doggies.commands import chat_shutdown, session_lock
from doggies.services.llm import auth
from doggies.services.runlog_spool import SPOOL_ENV
from tests.sized_file_fixtures import make_sized_file


@pytest.fixture(scope="session", autouse=True)
def isolate_home(tmp_path_factory: pytest.TempPathFactory):
    """テスト実行中の ``$HOME`` を tmp へ隔離する（#1479）。

    ``run_verb`` 等を実呼びするテストは ``install_user_skills`` 経由で
    ``~/.claude/skills/`` を触る。install だけなら冪等で無害だったが、prune を入れた
    以降は「開発者の user scope から孤児 skill を削除する」副作用になるため、実 HOME を
    テストから遮断する。個別テストの ``monkeypatch.setenv("HOME", ...)`` は従来どおり効く。
    """
    home = tmp_path_factory.mktemp("home")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(home))
        mp.setenv("USERPROFILE", str(home))  # Windows の ``Path.home()``
        # Windows の利用者の端末内の領域（Husky・Doberman のロックの置き場。#201・#204）も tmp へ隔離する。
        # 製品は Known Folder から引き環境変数を読まないので、このプロセスでは関数を差し替え、
        # 子プロセスは tests/_site で揃える。
        local_area = home / "AppData" / "Local"
        local_area.mkdir(parents=True)
        mp.setattr(session_lock, "_local_app_data", lambda: str(local_area))
        if os.name == "nt":
            mp.setenv("DOGGIES_TEST_LOCAL_AREA", str(local_area))
            site = str(Path(__file__).parent / "_site")
            mp.setenv("PYTHONPATH", os.pathsep.join(filter(None, [site, os.environ.get("PYTHONPATH")])))
        if Path.home().resolve() != home.resolve():
            pytest.fail("test HOME isolation failed: Path.home() is not the temporary HOME")
        yield home


@pytest.fixture(autouse=True)
def conversation_exits(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """会話のプロセスの終わらせ方（``os._exit(0)``、#3298）を、呼ばれた回数を数えるだけの偽物にする。

    在プロセスのテストは、檻の子として本物の ``run_chat`` を呼ぶ。偽物にしないと ``os._exit(0)`` が
    pytest 自体を終了コード 0 で終わらせ、残りのテストが走らないまま成功に見える。本物の終わらせ方は、
    会話のプロセスを子プロセスとして起動するテスト（``drive_real_session``）が確かめる（子には効かない）。
    """
    calls: list[None] = []
    monkeypatch.setattr(chat_shutdown, "exit_after_close", lambda: calls.append(None))
    return calls


#: patch を重ねても素の実装を掴めるように、import 時点の参照を保持する（``isolate_claude_keychain``
#: が module 属性を差し替えるので、後から ``auth._read_keychain_token`` を引くと stub を掴む）。
_REAL_KEYCHAIN_READER = auth._read_keychain_token


@pytest.fixture(autouse=True)
def confined_runlog_spool(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """檻の子を演じるテストに、本番の host と同じく RunLog の作業分の置き場を渡す（Issue #540）。"""
    monkeypatch.setenv(SPOOL_ENV, str(tmp_path_factory.getbasetemp() / "runlog-spool"))


@pytest.fixture(autouse=True)
def isolate_git_env(monkeypatch: pytest.MonkeyPatch):
    """テスト実行中の ``GIT_*`` 環境変数をすべて剥がす（#2239）。

    pre-push hook は git 由来の ``GIT_DIR`` / ``GIT_WORK_TREE`` 等（linked worktree からの
    push では common dir の ``.git/worktrees/<name>`` を指す）を子プロセスへ export する。
    その配下で起動される pytest が一時ディレクトリに ``git init`` / ``git config`` を打つ
    テスト（``tests/services/test_build_identity.py`` 等）を継承したまま実行すると、
    cwd が tmp でも **本物の repo** に書き込んでしまう（実際に main checkout の
    ``.git/config`` が ``core.bare = true`` に汚染された）。

    git がテスト起動元に渡す変数の網羅一覧は無いため、個別キーの列挙ではなく ``GIT_``
    prefix 全体を落とす（``tests/scripts/test_macos_bootstrap_contract.py`` にあった同種の
    自前 scrub をここへ集約する）。
    """
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def isolate_claude_keychain(monkeypatch: pytest.MonkeyPatch):
    """テスト実行中の doggies 所有 Keychain 読取を遮断する（#2006）。

    ``child_env`` / ``_merge_env`` / ``_driver_env`` が長命トークンを Keychain から解決する
    ようになったため、confinement の launch を 1 往復させる canary も ``child_env`` を直に呼ぶ
    seam テストも、そのままでは**開発者の実 Keychain**を読む。``isolate_home``（#1479）と同じ
    趣旨で、テスト結果が「その端末にトークンが保存済みか」に依存しないようにする。

    canary は実プロセスを起こさないために ``subprocess.run`` ごと差し替えるので、reader を
    残すと ``security`` のつもりで stub の ``CompletedProcess(cmd, 0)``（``stdout`` は ``None``）を
    掴んで落ちる（PR #2014 の CI が Linux / Windows で実際に落ちた）。reader 自身を検証する
    テストは ``real_claude_keychain_reader`` で本物へ戻す。

    ``lru_cache`` と ``_recorded_runs`` もここで空にする。どちらもプロセス寿命の状態で本番では
    正しいが、テスト間で持ち越すと前のテストの値・run_id が次のテストの観測を変える。
    """
    _REAL_KEYCHAIN_READER.cache_clear()
    auth._recorded_runs.clear()
    monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")


@pytest.fixture
def real_claude_keychain_reader(monkeypatch: pytest.MonkeyPatch):
    """``isolate_claude_keychain`` の遮断を外し、本物の Keychain reader を露出する（#2006）。

    使うのは reader そのもの（``security`` の出力の扱い）を検証するテストだけ。実 Keychain へ
    到達させないのは呼び出し側の責任で、``auth.subprocess.run`` を差し替えてから使う。
    """
    _REAL_KEYCHAIN_READER.cache_clear()
    monkeypatch.setattr(auth, "_read_keychain_token", _REAL_KEYCHAIN_READER)
    return _REAL_KEYCHAIN_READER


@pytest.fixture
def write_ggml_model() -> Callable[[Path, int], Path]:
    """指定バイトサイズの ggml モデルのダブルを作る（#1755）。

    「取得済み」の判定が存在＋サイズ一致になったため、ダブルも実サイズを持つ必要がある。
    sparse file にして 1.6GB でも実ディスクを消費しない。Windows の ``truncate`` は伸ばした分を
    実体で確保するので、sparse 属性を付けて末尾だけ書く（#3226、作り方は ``make_sized_file``）。
    DL が途中で切れた状態は本来のサイズより小さい値を渡して作る。
    """
    return make_sized_file


@pytest.fixture
def onnx_row(monkeypatch: pytest.MonkeyPatch):
    """ONNX のモデルの宣言 1 件と、その ONNX Runtime の行を表の先頭に差し込む（#3191 AC-4。本体に足すのは #3172）。"""
    from doggies.models import transcription as tr

    model = tr.ModelAsset(
        name="ONNX のモデル（テスト用）",
        url="https://example.invalid/onnx-test.onnx",
        file="onnx-test.onnx",
        desc="テスト用",
        size=1024,
        license="Apache-2.0",
        format="onnx",
    )
    row = tr.Recognizer("onnxruntime", "onnx-test", None, frozenset({tr.Purpose.POST_MEETING}), tr.FIXED_20)
    monkeypatch.setitem(tr.MODELS, "onnx-test", model)
    monkeypatch.setitem(tr.MODEL_BUNDLES, "onnx-test", tr.ModelBundle("haas", ("onnx-test",)))
    monkeypatch.setattr(tr, "RECOGNIZERS", (row, *tr.RECOGNIZERS))
    return row


def install_office_tool(bin_dir: Path, name: str) -> Path:
    """``bin_dir`` に実行可能な ``name``（``rhodopsin``）のスタブを置く（#2051）。

    探索は ``shutil.which`` と同じく**実行ビットまで**見るので、空ファイルを置くだけでは
    「在る」にならない。Windows では ``.exe`` でないと ``shutil.which`` が PATHEXT で拾えない。
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / (f"{name}.exe" if sys.platform == "win32" else name)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def isolated_office_tools(tmp_path, monkeypatch):
    """office ツール（``rhodopsin``）の探索点を tmp の空箱へ向ける（#2051 / #2900）。既定は「無い」。

    探索点は shim の置き場（``OFFICE_DIR`` 配下）と同梱物の置き場の 2 つ。PATH も空にして、PATH に
    同名のコマンドが在っても拾わないことを確かめられるようにする。在る側は :func:`install_office_tool` で置く。
    ``tests/services/test_husky_office.py`` と ``tests/commands/test_doctor_env.py`` が共有する。
    """
    from doggies.services import husky_office

    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(husky_office, "OFFICE_DIR", tmp_path / "office")
    # ``rhodopsin`` も doggies が供給する（#2900）。実体は ``vendor/rhodopsin/`` で、開発機に在るかは
    # ``make rhodopsin`` の有無で変わるので、置き場を tmp の空箱へ向けて既定を「無い」に揃える
    # （解決関数ではなく置き場を差し替えるので、理由 not_built / not_executable も tmp の実配置から出る）。
    monkeypatch.setattr(husky_office.paths, "rhodopsin_vendor_dir", lambda: tmp_path / "vendor" / "rhodopsin")
    return tmp_path
