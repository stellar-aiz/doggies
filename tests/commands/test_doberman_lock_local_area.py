"""Windows では Doberman の会話・提案・context・Patrol のロックを project の外（利用者の端末内の領域）に置く（#204）。

#201 の共通処理（``session_lock._lock_place``）を Doberman の行で使う。ここでは、(1) どの取得経路も project に
ロックを作らないこと、(2) 同じ対象の排他は保ち、別の会話・別 project は妨げないこと、(3) 保持プロセスが
異常終了しても手動で消さずに取り直せること、(4) 端末内の領域を使えないときは project に代わりを作らず、
保護対象を変えずに断り、理由を RunLog に残すこと、を固定する。

Windows の切り替えを差し込んで全 OS で走らせる（project の実体の引き方だけを差し替える）。Windows では
本物の Known Folder の代わりに conftest の一時フォルダ、本物の project の実体とバイト範囲ロックを使う。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from doggies.commands import conversation_folders, session_lock
from doggies.commands.doberman import context_files, context_proposals, conversations, doctor, patrol_all
from doggies.commands.doberman.chat_lock import SessionBusy, SessionLockError, acquire_chat_lock
from doggies.services.runlog import RunLog
from tests.commands.conftest import read_runlog_events

KEY = "sk1-" + "c" * 32
OTHER = "sk1-" + "d" * 32
LOCAL_RELDIR = Path("doggies") / "session-locks"


def _posix_identity(project: Path) -> tuple[int, str]:
    return os.open(project, os.O_RDONLY), hashlib.sha256(os.path.realpath(project).encode()).hexdigest()[:32]


@pytest.fixture
def local(tmp_path, monkeypatch):
    """Windows の切り替えを有効にし、端末内の領域を tmp に置く。"""
    area = tmp_path / "local-area"
    area.mkdir()
    monkeypatch.setattr(session_lock, "_local_app_data", lambda: str(area))
    if os.name != "nt":
        monkeypatch.setattr(session_lock, "_uses_local_area", lambda: True)
        monkeypatch.setattr(session_lock, "_project_identity", _posix_identity)
    return area


def _project(tmp_path: Path, name: str = "project") -> Path:
    project = tmp_path / name
    project.mkdir()
    return project


def _locks(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*.lock"))


def _identity(project: Path) -> str:
    fd, name = session_lock._project_identity(project)
    os.close(fd)
    return name


def _area_of(local: Path, project: Path) -> Path:
    return local / LOCAL_RELDIR / _identity(project) / "doberman"


def _lock_events(log_dir: Path) -> list[dict]:
    payloads = [event.get("payload", {}) for event in read_runlog_events(log_dir)]
    return [p for p in payloads if p.get("component") == "session_lock"]


def test_every_lock_sits_in_the_local_area(tmp_path, local):
    """AC-7 の機械の部分: 会話・提案・context・Patrol のどれを持っても project にロックを作らない。"""
    project = _project(tmp_path)
    with (
        acquire_chat_lock(project, KEY),
        acquire_chat_lock(project, context_proposals.PROPOSAL_LOCK_KEY),
        session_lock.acquire_context_lock(project),
        session_lock.acquire_patrol_lock(project),
    ):
        assert _locks(project) == []
    names = {p.name for p in _area_of(local, project).iterdir()}
    assert names == {f"{KEY}.lock", f"{context_proposals.PROPOSAL_LOCK_KEY}.lock", "context-files.lock", "patrol.lock"}


def test_running_conversation_refuses_delete_but_not_another_conversation(tmp_path, local):
    """AC-1: 会話の処理中は、削除・会話用フォルダの片付け・doctor が同じ鍵を見て断り、別会話は始められる。"""
    project = _project(tmp_path)
    with acquire_chat_lock(project, KEY):
        with pytest.raises(SessionBusy):
            conversations.delete(project, KEY)
        with pytest.raises(SessionBusy):
            conversation_folders.acquire_lock("doberman", project, KEY)
        entries = [{"event": "chat_started", "payload": {"chat_key": KEY}}]
        assert doctor._chat_liveness(project, tmp_path / "run", entries)["result"] == "running"
        with acquire_chat_lock(project, OTHER):
            pass
    assert conversations.delete(project, KEY) == 0
    assert _locks(project) == []


def test_proposal_lock_refuses_a_competing_update_until_released(tmp_path, local):
    """AC-2: 提案の固定キーを持つ間は同じ提案の更新（見送り）を断り、解放後は通る。"""
    project = _project(tmp_path)
    with RunLog(cwd=tmp_path / "logs", dog="doberman", run_kind="lock-test"):
        with acquire_chat_lock(project, context_proposals.PROPOSAL_LOCK_KEY):
            assert context_proposals.dismiss(project, KEY, "")["outcome"] == "busy"
        assert context_proposals.dismiss(project, KEY, "")["outcome"] != "busy"
    assert _locks(project) == []


def test_context_replace_keeps_the_earlier_update(tmp_path, local):
    """AC-3: context の比較から置換までをロックで守り、同じ版からの後発の変更で先行の更新を上書きしない。"""
    project = _project(tmp_path)
    (project / "0_KeyContext").mkdir()
    (project / "0_KeyContext" / "charter.md").write_text("base\n", encoding="utf-8")
    version = context_files.operate(project, command="read", path="charter.md")["version"]
    with session_lock.acquire_context_lock(project):
        busy = context_files.operate(project, command="write", path="charter.md", expected=version, text="held\n")
    assert busy["ok"] is False
    first = context_files.operate(project, command="write", path="charter.md", expected=version, text="first\n")
    assert first["ok"] is True
    second = context_files.operate(project, command="write", path="charter.md", expected=version, text="second\n")
    assert second["ok"] is False
    assert (project / "0_KeyContext" / "charter.md").read_text(encoding="utf-8") == "first\n"
    assert _locks(project) == []


def test_patrol_is_exclusive_per_project(tmp_path, local):
    """AC-4: 同じ project の Patrol だけが二重起動を断られ、別 project は動く。"""
    a, b = _project(tmp_path, "a"), _project(tmp_path, "b")
    with session_lock.acquire_patrol_lock(a):
        with pytest.raises(SessionBusy):
            session_lock.acquire_patrol_lock(a)
        assert patrol_all.run_all(str(a), backend_name="claude", json_output=True) == 0
        with session_lock.acquire_patrol_lock(b):
            pass
    assert _locks(a) == [] and _locks(b) == []


_HOLDER = textwrap.dedent(
    """
    import hashlib, os, sys, time
    from pathlib import Path
    from doggies.commands import session_lock

    area, project, kind = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    session_lock._local_app_data = lambda: area
    if os.name != "nt":
        session_lock._uses_local_area = lambda: True
        session_lock._project_identity = lambda p: (
            os.open(p, os.O_RDONLY), hashlib.sha256(os.path.realpath(p).encode()).hexdigest()[:32]
        )
    if kind == "patrol":
        lock = session_lock.acquire_patrol_lock(project)
    elif kind == "context":
        lock = session_lock.acquire_context_lock(project)
    else:
        lock = session_lock.acquire_session_lock(project, kind, dog="doberman")
    print("acquired", flush=True)
    time.sleep(120)
    """
)


@pytest.mark.parametrize("kind", ["patrol", "context", KEY, context_proposals.PROPOSAL_LOCK_KEY])
def test_killed_holder_releases_without_manual_cleanup(tmp_path, local, kind):
    """AC-5（と AC-2 の別プロセス）: 別プロセスが持つ間は断られ、異常終了後は消さずに取り直せる。"""
    project = _project(tmp_path)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(local), str(project), kind], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "acquired"

        def take():
            if kind == "patrol":
                return session_lock.acquire_patrol_lock(project)
            if kind == "context":
                return session_lock.acquire_context_lock(project)
            return acquire_chat_lock(project, kind)

        with pytest.raises(SessionBusy):
            take()
        if kind == context_proposals.PROPOSAL_LOCK_KEY:
            with RunLog(cwd=tmp_path / "logs", dog="doberman", run_kind="lock-test"):
                assert context_proposals.dismiss(project, KEY, "")["outcome"] == "busy"
    finally:
        holder.kill()
        holder.wait(30)
    with take():
        pass
    assert _locks(project) == []


@pytest.mark.parametrize("kind", ["chat", "proposal", "context", "patrol"])
def test_denied_local_area_refuses_without_touching_the_project(tmp_path, local, monkeypatch, kind):
    """AC-6: 端末内の領域に書けなければ断り、project に代わりのロックを作らず、理由を RunLog に名前で残す。"""
    project = _project(tmp_path)
    original_mkdir = session_lock._mkdir_pinned

    def deny(root, current, part, dir_fd):
        if part == "session-locks":
            raise PermissionError(13, "Access is denied", str(current))
        return original_mkdir(root, current, part, dir_fd)

    monkeypatch.setattr(session_lock, "_mkdir_pinned", deny)
    take = {
        "chat": lambda: acquire_chat_lock(project, KEY),
        "proposal": lambda: acquire_chat_lock(project, context_proposals.PROPOSAL_LOCK_KEY),
        "context": lambda: session_lock.acquire_context_lock(project),
        "patrol": lambda: session_lock.acquire_patrol_lock(project),
    }[kind]
    with RunLog(cwd=tmp_path / "logs", dog="doberman", run_kind="lock-test") as log:
        with pytest.raises(SessionLockError, match="lock_io_failure:PermissionError"):
            take()
    assert sorted(p.name for p in project.iterdir()) == []
    refused = [e for e in _lock_events(log.dir) if e.get("reason") == "lock_refused"]
    assert refused and refused[0]["location"] == "local_area" and refused[0]["error_type"] == "PermissionError"


def test_unavailable_local_area_keeps_the_context_unchanged(tmp_path, local, monkeypatch):
    """AC-6: 端末内の領域が分からなければ context の更新を断り、内容もロックも変えない。"""
    project = _project(tmp_path)
    (project / "0_KeyContext").mkdir()
    (project / "0_KeyContext" / "charter.md").write_text("base\n", encoding="utf-8")
    version = context_files.operate(project, command="read", path="charter.md")["version"]
    monkeypatch.setattr(session_lock, "_local_app_data", lambda: "")
    with RunLog(cwd=tmp_path / "logs", dog="doberman", run_kind="lock-test") as log:
        result = context_files.operate(project, command="write", path="charter.md", expected=version, text="new\n")
    assert result == {"ok": False, "reason": "local_area_unavailable"}
    assert (project / "0_KeyContext" / "charter.md").read_text(encoding="utf-8") == "base\n"
    assert _locks(project) == []
    refused = [e for e in _lock_events(log.dir) if e.get("reason") == "lock_refused"]
    assert refused[0]["location"] == "local_area" and refused[0]["cause"] == "local_area_unavailable"


def test_patrol_keeps_its_project_location_off_windows(tmp_path):
    """切り替えない OS では、Patrol と context のロックは今までどおり project のそれぞれの置き場。"""
    if os.name == "nt":
        pytest.skip("Windows では常に端末内の領域")
    project = _project(tmp_path)
    with session_lock.acquire_patrol_lock(project), session_lock.acquire_context_lock(project):
        pass
    assert _locks(project) == [
        ".doggies/chat/doberman/session-locks/context-files.lock",
        ".doggies/doberman/patrol.lock",
    ]
