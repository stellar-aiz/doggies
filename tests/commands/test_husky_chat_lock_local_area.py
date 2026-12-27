"""Windows では Husky の会話のロックを project の外（利用者の端末内の領域）に置く（#201）。

Box Drive などの同期クライアントは、持たれ続けるロックファイルを上げられずに通知を出し続ける。
ここでは、(1) Husky の全取得経路が project にロックを作らないこと、(2) 別会話・別 project を妨げないこと、
(3)（欠番。他の犬のロックも #204・#203 で移した）、(4) 端末内の領域や project の実体を引けないときは
project に代わりを作らずに断り、理由を RunLog に残すこと、(5) 子の許可資源が増えないこと、
(6) Windows では同じ project を別の綴り・別名ドライブで開いても同じロックになること、を固定する。

(1)〜(4) は Windows の切り替えを差し込んで全 OS で走らせる（project の実体の引き方だけを差し替える）。
(6) と、(7) ロックを持つ間は project とその親の名前を変えられないこと、(8) 環境変数が違うプロセスも
同じ端末内の領域に着くことは、Windows でしか確かめられない。
"""

from __future__ import annotations

import hashlib
import multiprocessing
import os
import string
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.commands import saved_conversations, session_lock
from doggies.commands.session_lock import acquire_session_lock, SessionBusy, SessionLockError
from doggies.services.runlog import RunLog
from tests.commands.conftest import read_runlog_events

KEY = "sk1-" + "c" * 32
OTHER = "sk1-" + "d" * 32
LOCAL_RELDIR = Path("doggies") / "session-locks"
# HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)。符号付きのまま（winerror は C long）。
_NOT_FOUND = 0x80070002 - 2**32


@pytest.fixture
def local(tmp_path, monkeypatch):
    """Windows の切り替えを有効にし、端末内の領域を tmp に置く。project の実体は realpath で代用する。"""
    area = tmp_path / "local-area"
    area.mkdir()
    monkeypatch.setattr(session_lock, "_local_app_data", lambda: str(area))
    if os.name != "nt":
        monkeypatch.setattr(session_lock, "_uses_local_area", lambda: True)
        monkeypatch.setattr(session_lock, "_project_identity", _posix_identity)
    return area


# 開いた project のフォルダ（Windows 以外での代用）。ロックが解放まで持ち、解放で閉じることを確かめる。
_opened: list[int] = []


def _posix_identity(project: Path) -> tuple[int, str]:
    fd = os.open(project, os.O_RDONLY)
    _opened.append(fd)
    return fd, hashlib.sha256(os.path.realpath(project).encode()).hexdigest()[:32]


def _identity(project: Path) -> str:
    fd, name = session_lock._project_identity(project)
    os.close(fd)
    return name


def _is_open(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


def _project(tmp_path: Path, name: str = "project") -> Path:
    project = tmp_path / name
    project.mkdir()
    return project


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _lock_events(log_dir: Path) -> list[dict]:
    payloads = [event.get("payload", {}) for event in read_runlog_events(log_dir)]
    return [p for p in payloads if p.get("component") == "session_lock"]


def test_every_husky_acquisition_path_leaves_the_project_untouched(tmp_path, local):
    """AC-1: 会話・会話用フォルダの片付け・削除のどの経路でも、project にロックを作らない。"""
    project = _project(tmp_path)
    with acquire_session_lock(project, KEY, dog="husky"):
        assert _files(project) == []
        # RunLog は project の外に置く（project に何も作らないことを見る）
        with RunLog(cwd=tmp_path, dog="husky", run_kind="delete-chat") as log, pytest.raises(SessionBusy):
            saved_conversations.delete_chat(log, project, "husky", KEY)
    assert _files(project) == []
    identity = _identity(project)
    assert (local / LOCAL_RELDIR / identity / "husky" / f"{KEY}.lock").is_file()


def test_release_lets_the_next_owner_take_it(tmp_path, local):
    """AC-2 / AC-4: 持ち主が手放せば、手動で消さずに取り直せる（ファイルは残る）。"""
    project = _project(tmp_path)
    lock = acquire_session_lock(project, KEY, dog="husky")
    with pytest.raises(SessionBusy):
        acquire_session_lock(project, KEY, dog="husky")
    lock.release()
    with acquire_session_lock(project, KEY, dog="husky"):
        pass


def test_other_conversation_and_other_project_do_not_block(tmp_path, local):
    """AC-3: 別会話・別 project の同じ鍵は互いに妨げない。"""
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    with (
        acquire_session_lock(a, KEY, dog="husky"),
        acquire_session_lock(a, OTHER, dog="husky"),
        acquire_session_lock(b, KEY, dog="husky"),
    ):
        pass
    assert len(list((local / LOCAL_RELDIR).iterdir())) == 2


@pytest.mark.parametrize("value", [None, "", "relative\\path"])
def test_unusable_local_area_is_refused_without_a_project_fallback(tmp_path, local, monkeypatch, value):
    """AC-9: 端末内の領域が分からなければ断り、project に代わりを作らない。理由は RunLog に名前で残る。

    ``None`` は OS が Known Folder を返さなかった場合。
    """
    project = _project(tmp_path)

    def known_folder() -> str:
        if value is None:
            raise OSError(None, "SHGetKnownFolderPath failed", None, _NOT_FOUND)
        return value

    monkeypatch.setattr(session_lock, "_local_app_data", known_folder)
    with RunLog(cwd=tmp_path / "logs", dog="husky", run_kind="lock-test") as log:
        with pytest.raises(SessionLockError, match="local_area_unavailable"):
            acquire_session_lock(project, KEY, dog="husky")
    assert _files(project) == []
    refused = [e for e in _lock_events(log.dir) if e.get("reason") == "lock_refused"]
    assert refused and refused[0]["location"] == "local_area"
    assert refused[0]["cause"] == "local_area_unavailable"
    if value is None:
        # Windows では winerror から型が決まる（0x80070002 は FileNotFoundError）。
        expected = OSError(None, "SHGetKnownFolderPath failed", None, _NOT_FOUND)
        assert refused[0]["error_type"] == type(expected).__name__
        # OSError が winerror を持つのは Windows だけ。
        assert refused[0]["winerror"] == (_NOT_FOUND if os.name == "nt" else None)


def test_denied_local_area_is_refused_without_a_project_fallback(tmp_path, local, monkeypatch):
    """AC-9: 端末内の領域に書けなければ断り、project に代わりを作らない。拒否されたフォルダは名前で残る。"""
    project = _project(tmp_path)
    original_mkdir = session_lock._mkdir_pinned

    def deny(root, current, part, dir_fd):
        if part == "session-locks":
            raise PermissionError(13, "Access is denied", str(current))
        return original_mkdir(root, current, part, dir_fd)

    monkeypatch.setattr(session_lock, "_mkdir_pinned", deny)
    with RunLog(cwd=tmp_path / "logs", dog="husky", run_kind="lock-test") as log:
        with pytest.raises(SessionLockError, match="lock_io_failure:PermissionError"):
            acquire_session_lock(project, KEY, dog="husky")
    assert _files(project) == []
    refused = [e for e in _lock_events(log.dir) if e.get("reason") == "lock_refused"]
    assert refused and refused[0]["location"] == "local_area"
    assert refused[0]["error_type"] == "PermissionError"


def test_unresolvable_project_identity_is_refused(tmp_path, local, monkeypatch):
    """AC-9: project の実体を引けなければ断る（パスの綴りで代用しない）。"""
    project = _project(tmp_path)

    def fail(_project):
        raise OSError(5, "denied")

    monkeypatch.setattr(session_lock, "_project_identity", fail)
    with RunLog(cwd=tmp_path / "logs", dog="husky", run_kind="lock-test") as log:
        with pytest.raises(SessionLockError, match="project_identity_unavailable"):
            acquire_session_lock(project, KEY, dog="husky")
    assert _files(project) == [] and _files(local) == []
    refused = [e for e in _lock_events(log.dir) if e.get("reason") == "lock_refused"]
    assert refused[0]["cause"] == "project_identity_unavailable" and refused[0]["error_type"] == "OSError"


def test_project_handle_is_held_until_release(tmp_path, local):
    """AC-11: 開いた project のフォルダはロックと一緒に持ち、解放・取得失敗・存在確認のどれでも閉じる。"""
    if os.name == "nt":
        pytest.skip("Windows では実際の名前の変更で確かめる（下の AC-11）")
    project = _project(tmp_path)
    _opened.clear()
    lock = acquire_session_lock(project, KEY, dog="husky")
    held = _opened[-1]
    assert _is_open(held)
    with pytest.raises(SessionBusy):
        acquire_session_lock(project, KEY, dog="husky")
    assert not _is_open(_opened[-1]) and _is_open(held)
    lock.release()
    assert not _is_open(held)


def test_child_grants_do_not_include_the_local_area(tmp_path, local):
    """AC-6: 子の許可資源は project・会話の一時領域・案件の実行ログに限り、端末内のロックの置き場は増えない。"""
    from doggies.services.confinement import windows_tool_gate

    project, session_tmp = _project(tmp_path), _project(tmp_path, "session-tmp")
    plan = windows_tool_gate.plan(project=project, session_tmp=session_tmp)
    from doggies.services.runlog_paths import project_logs

    assert plan.write_roots == (project.resolve(), session_tmp.resolve(), project_logs(project).resolve())
    area = local.resolve()
    granted = [*plan.read_roots, *plan.write_roots]
    assert not any(root == area or area in root.parents for root in granted)


# --- Windows: 同じ project を別の綴りで開いても同じロックになる ----------------------------------------

windows = pytest.mark.skipif(os.name != "nt", reason="project の実体の引き方は Windows のもの")


@windows
def test_identity_ignores_spelling(tmp_path):
    project = _project(tmp_path, "Project")
    identity = _identity(project)
    assert _identity(Path(str(project).upper())) == identity
    assert _identity(Path(str(project) + "\\.")) == identity
    assert _identity(_project(tmp_path, "other")) != identity


@windows
@pytest.mark.parametrize("renamed", ["project", "parent"])
def test_project_and_its_parent_cannot_be_renamed_while_held(tmp_path, renamed):
    """AC-11: ロックを持つ間は project もその親も名前を変えられず、同じ会話は取れないまま。"""
    project = _project(_project(tmp_path, "parent"))
    target = project if renamed == "project" else project.parent
    with acquire_session_lock(project, KEY, dog="husky"):
        with pytest.raises(OSError):
            target.rename(target.with_name(target.name + "-renamed"))
        with pytest.raises(SessionBusy):
            acquire_session_lock(project, KEY, dog="husky")
    target.rename(target.with_name(target.name + "-renamed"))


def _known_folder_in_child(**env: str) -> str:
    """テストの差し替え（tests/_site）を外した子プロセスが引く Local AppData。"""
    child_env = {k: v for k, v in os.environ.items() if k != "DOGGIES_TEST_LOCAL_AREA"} | env
    script = "from doggies.commands import session_lock; print(session_lock._local_app_data())"
    result = subprocess.run([sys.executable, "-c", script], env=child_env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@windows
def test_local_area_does_not_follow_the_environment(tmp_path):
    """AC-12: 同じ OS ユーザーなら、LOCALAPPDATA や USERPROFILE が違うプロセスも同じ端末内の領域に着く。"""
    other = _project(tmp_path, "other-local")
    plain = _known_folder_in_child()
    assert os.path.isabs(plain)
    assert _known_folder_in_child(LOCALAPPDATA=str(other), USERPROFILE=str(tmp_path)) == plain


@pytest.fixture
def substituted(tmp_path):
    """``tmp_path`` を空いているドライブ文字に割り当てる（AC-5 の別名ドライブ）。"""
    for letter in reversed(string.ascii_uppercase[3:]):
        drive = f"{letter}:"
        if os.path.exists(f"{drive}\\"):
            continue
        if subprocess.run(["subst", drive, str(tmp_path)], capture_output=True).returncode == 0:
            break
    else:
        pytest.skip("subst で割り当てられるドライブ文字が無い")
    yield Path(f"{drive}\\")
    subprocess.run(["subst", drive, "/D"], capture_output=True)


def _holder(directory, key, pipe):
    try:
        with acquire_session_lock(Path(directory), key, dog="husky"):
            pipe.send("acquired")
            pipe.recv()
    except Exception as exc:
        pipe.send(type(exc).__name__)
    finally:
        pipe.close()


@windows
def test_alias_drive_is_the_same_conversation(tmp_path, substituted):
    """AC-5: 通常のパスで持たれている会話は、別名ドライブから開いても取れない（別プロセス）。"""
    project = _project(tmp_path)
    aliased = substituted / "project"
    assert _identity(aliased) == _identity(project)
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_holder, args=(str(project), KEY, child))
    process.start()
    child.close()
    try:
        assert parent.poll(15) and parent.recv() == "acquired"
        with pytest.raises(SessionBusy):
            acquire_session_lock(aliased, KEY, dog="husky")
    finally:
        parent.send("release")
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(15)
        parent.close()
    with acquire_session_lock(aliased, KEY, dog="husky"):
        pass
    assert _files(project) == []
