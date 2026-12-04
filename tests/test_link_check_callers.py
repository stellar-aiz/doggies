"""``paths.is_link`` に寄せたリンクの検査の呼び出し元（#3563）。

調べられなければリンクとして扱い（辿らない・外す・拒む・写さない）、``link_check_failed`` を残す。無いパス・
短いパスのリンク・普通のフォルダの扱いは今までどおり。``lstat`` の失敗は差し替えと実物（権限・長い名前・
ループ）の両方で作る。実 Windows のジャンクションは末尾のテスト（Windows CI）。
"""

from __future__ import annotations

import base64
import errno
import json
import logging
import os
import sys
from pathlib import Path

import click
import pytest

from doggies.commands.connector import _same_source_entry
from doggies.commands.husky import resume_journal
from doggies.commands.list_tree import _build_tree
from doggies.commands.shepherd.listen_ipc import CHAT_READY_FILENAME, request_listen_chat
from doggies.commands.shepherd.minutes_rename import MinutesRenameError, rename_minutes
from doggies.domain.shepherd.minutes import iter_minutes
from doggies.services import tool_relay
from doggies.services.connector_store import inspect_entry
from doggies.services.llm.backend import BackendFailure, resume_files
from doggies.services.llm.backend.codex import _scoped_mcp_client_config
from doggies.services.runlog import RunLog

from tests.link_fixtures import fail_lstat, make_dir_link, make_symlink

_ERRORS = [
    PermissionError(errno.EACCES, "denied"),
    OSError(errno.ENAMETOOLONG, "name too long"),
    OSError(errno.ELOOP, "loop"),
    ValueError("embedded null byte"),
]
_IDS = ["permission", "name_too_long", "loop", "value_error"]
_OS_ERRORS = _ERRORS[:3]
_SID = "12345678-1234-1234-1234-123456789abc"


def _events(run: Path) -> list[dict]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _checks_failed(run: Path) -> list[str]:
    return [row["payload"]["path"] for row in _events(run) if row["event"] == "link_check_failed"]


def _names(nodes: list[dict]) -> list[str]:
    return [node["name"] for node in nodes]


def _tree(project: Path) -> list[dict]:
    return _build_tree(project, 0, minutes_root=project / "1_Communication" / "Minutes", boundary=project.resolve())


def _find(nodes: list[dict], *names: str) -> dict:
    node: dict = {"children": nodes}
    for name in names:
        [node] = [child for child in node["children"] if child["name"] == name]
    return node


# --- list-tree ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_list_tree_does_not_descend_or_show_what_it_cannot_check(tmp_path, monkeypatch, caplog, error):
    project = tmp_path / "project"
    archived = project / "1_Communication" / "Minutes" / "2025"
    archived.mkdir(parents=True)
    (archived / "a.md").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("x", encoding="utf-8")
    make_dir_link(project / "linked", outside)
    fail_lstat(monkeypatch, error, archived, project / "linked")
    with caplog.at_level(logging.WARNING, logger="doggies.paths"):
        tree = _tree(project)
    # 調べられない議事録の枝は降りない。実体が中か外かを resolve で確かめられなければ、返しもしない
    # （POSIX の resolve は同じ lstat で失敗する。Windows の resolve は lstat を使わないので、返して降りない）
    assert [child["children"] for child in _find(tree, "1_Communication", "Minutes")["children"]] in ([], [[]])
    assert "linked" not in _names(tree)  # 外を指すリンク: 返さない
    assert "#3302" in caplog.text  # RunLog の外（list-tree は RunLog を開かない）では logging


def test_list_tree_results_for_plain_links_and_missing_are_unchanged(tmp_path):
    project = tmp_path / "project"
    archived = project / "1_Communication" / "Minutes" / "2025"
    archived.mkdir(parents=True)
    (archived / "a.md").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    make_dir_link(project / "linked", outside)
    inner = project / "2_Data"
    inner.mkdir()
    make_dir_link(project / "1_Communication" / "Minutes" / "linked-inside", inner)
    tree = _tree(project)
    assert _names(_find(tree, "1_Communication", "Minutes", "2025")["children"]) == ["a.md"]
    assert "linked" not in _names(tree)
    assert _find(tree, "1_Communication", "Minutes", "linked-inside")["children"] == []
    assert _tree(tmp_path / "missing") == []


# --- 議事録の走査・改名・会議チャット -------------------------------------------------------------------------


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_minutes_walk_prunes_a_folder_it_cannot_check(tmp_path, monkeypatch, error):
    minutes = tmp_path / "1_Communication" / "Minutes"
    (minutes / "2025").mkdir(parents=True)
    (minutes / "top.md").write_text("x", encoding="utf-8")
    (minutes / "2025" / "deep.md").write_text("x", encoding="utf-8")
    fail_lstat(monkeypatch, error, minutes / "2025")
    assert [path.name for path in iter_minutes(tmp_path)] == ["top.md"]


def test_minutes_walk_results_for_plain_and_links_are_unchanged(tmp_path):
    minutes = tmp_path / "1_Communication" / "Minutes"
    (minutes / "2025").mkdir(parents=True)
    (minutes / "2025" / "deep.md").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.md").write_text("x", encoding="utf-8")
    make_dir_link(minutes / "linked", outside)
    assert [path.name for path in iter_minutes(tmp_path)] == ["deep.md"]
    assert list(iter_minutes(tmp_path / "missing")) == []


def _minutes(project: Path) -> Path:
    minutes = project / "1_Communication" / "Minutes"
    minutes.mkdir(parents=True)
    current = minutes / "20250101_1000_old.md"
    current.write_text("x", encoding="utf-8")
    return current


@pytest.mark.parametrize("error", _OS_ERRORS, ids=_IDS[:3])  # ValueError は検査の前の resolve で上がる（今までどおり）
def test_minutes_rename_refuses_a_source_or_destination_it_cannot_check(tmp_path, monkeypatch, error):
    current = _minutes(tmp_path)
    with monkeypatch.context() as patch:
        fail_lstat(patch, error, current)
        with pytest.raises(MinutesRenameError):
            rename_minutes(tmp_path, current=current, new_name="20250101_1000_new.md")
    with monkeypatch.context() as patch:
        fail_lstat(patch, error, current.with_name("20250101_1000_new.md"))
        with pytest.raises(MinutesRenameError):
            rename_minutes(tmp_path, current=current, new_name="20250101_1000_new.md")
    assert current.read_text(encoding="utf-8") == "x"


def test_minutes_rename_to_a_missing_name_still_works(tmp_path):
    current = _minutes(tmp_path)
    result = rename_minutes(tmp_path, current=current, new_name="20250101_1000_new.md")
    assert result.new_rel == "1_Communication/Minutes/20250101_1000_new.md"
    assert not current.exists()


def _channel(project: Path) -> Path:
    session = project / ".doggies" / "sessions" / "meeting"
    session.mkdir(parents=True)
    (session / CHAT_READY_FILENAME).write_text(str(os.getpid()), encoding="utf-8")
    (session / "chat.jsonl").touch()
    return session


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_listen_chat_refuses_an_ipc_file_it_cannot_check(tmp_path, monkeypatch, error):
    session = _channel(tmp_path)
    fail_lstat(monkeypatch, error, session / "chat.jsonl")
    with pytest.raises(click.ClickException, match="チャットIPCのパスが不正です"):
        request_listen_chat(str(tmp_path), "meeting", "q")
    monkeypatch.undo()
    assert (session / "chat.jsonl").read_bytes() == b""


def test_listen_chat_appends_to_a_plain_file_and_refuses_a_link(tmp_path):
    session = _channel(tmp_path)
    request_listen_chat(str(tmp_path), "meeting", "q")
    assert json.loads((session / "chat.jsonl").read_text(encoding="utf-8"))["question"] == "q"
    outside = tmp_path / "outside.jsonl"
    outside.write_text("", encoding="utf-8")
    (session / "chat.jsonl").unlink()
    make_symlink(session / "chat.jsonl", outside)
    with pytest.raises(click.ClickException, match="チャットIPCのパスが不正です"):
        request_listen_chat(str(tmp_path), "meeting", "q")
    assert outside.read_text(encoding="utf-8") == ""


# --- provider の記録 ----------------------------------------------------------------------------------------


def _transcript(root: Path) -> Path:
    path = root / "projects" / "p" / f"{_SID}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"line\n")  # write_text は Windows で \r\n にする
    return path


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_unsaved_reason_skips_a_record_it_cannot_check_and_logs_it(tmp_path, monkeypatch, error):
    project = tmp_path / "project"
    root = tmp_path / "provider"
    record = _transcript(root)
    payload = {"path": f"projects/p/{_SID}.jsonl", "content": base64.b64encode(b"line\n").decode("ascii")}
    monkeypatch.setattr(resume_journal, "head", lambda *_args: ("turn", payload))
    assert resume_journal.unsaved_reason(project, "k", "claude", _SID, root) is None
    with RunLog(cwd=project, dog="husky", run_kind="delete-chat") as log:
        fail_lstat(monkeypatch, error, record)
        reason = resume_journal.unsaved_reason(project, "k", "claude", _SID, root)
        monkeypatch.undo()
    assert reason == "provider_transcript_missing"  # 保存済みと言わない = 会話用フォルダを消さない側
    assert len(_checks_failed(log.dir)) == 1


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_resume_files_find_skips_a_record_it_cannot_check(tmp_path, monkeypatch, error):
    root = tmp_path / "provider"
    record = _transcript(root)
    assert resume_files.find(root / "projects", f"{_SID}.jsonl") == record
    fail_lstat(monkeypatch, error, record)
    assert resume_files.find(root / "projects", f"{_SID}.jsonl") is None


def test_resume_files_find_results_for_links_and_missing_are_unchanged(tmp_path):
    root = tmp_path / "provider"
    (root / "projects").mkdir(parents=True)
    outside = tmp_path / f"{_SID}.jsonl"
    outside.write_text("secret\n", encoding="utf-8")
    make_symlink(root / "projects" / f"{_SID}.jsonl", outside)
    assert resume_files.find(root / "projects", f"{_SID}.jsonl") is None
    assert resume_files.find(tmp_path / "missing", f"{_SID}.jsonl") is None


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_codex_scoped_home_does_not_copy_auth_it_cannot_check(tmp_path, monkeypatch, error):
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text('{"token":"fixture"}', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    scoped = Path(_scoped_mcp_client_config().env["CODEX_HOME"])
    assert (scoped / "auth.json").read_text(encoding="utf-8") == '{"token":"fixture"}'  # 今までどおり写す
    (scoped / "auth.json").unlink()
    project = tmp_path / "project"
    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        with monkeypatch.context() as patch:
            fail_lstat(patch, error, home / "auth.json")
            _scoped_mcp_client_config()  # 元を調べられない: 写さない
        assert not (scoped / "auth.json").exists()
        with monkeypatch.context() as patch:
            fail_lstat(patch, error, scoped / "auth.json")
            with pytest.raises(BackendFailure, match="unsafe scoped MCP auth"):  # 先を調べられない: 書かない
                _scoped_mcp_client_config()
    assert not (scoped / "auth.json").exists()
    assert len(_checks_failed(log.dir)) == 2


# --- connector ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", _ERRORS, ids=_IDS)
def test_connector_entry_it_cannot_check_is_rejected_and_not_matched(tmp_path, monkeypatch, caplog, error):
    root = tmp_path / "connectors"
    entry = root / "c"
    entry.mkdir(parents=True)
    fail_lstat(monkeypatch, error, entry)
    with caplog.at_level(logging.WARNING, logger="doggies.paths"):
        assert inspect_entry(entry).detail_code == "not_a_directory"
        assert _same_source_entry(root, "https://example.invalid/c.git") is None
    assert "#3302" in caplog.text


def test_connector_link_and_missing_are_rejected_as_before(tmp_path):
    target = tmp_path / "checkout"
    target.mkdir()
    make_dir_link(tmp_path / "linked", target)  # Windows はジャンクション（#3563 で拒むようになった）
    assert inspect_entry(tmp_path / "linked").detail_code == "not_a_directory"
    assert inspect_entry(tmp_path / "missing").detail_code == "not_a_directory"
    assert inspect_entry(target).detail_code != "not_a_directory"  # 普通のフォルダは discover を通る


# --- tool relay --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", _OS_ERRORS, ids=_IDS[:3])
def test_tool_relay_does_not_start_on_a_dir_it_cannot_check(tmp_path, monkeypatch, error):
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    relay = tool_relay.relay_dir(session)
    relay.mkdir(mode=0o700)
    fail_lstat(monkeypatch, error, relay)
    with pytest.raises(tool_relay.RelayUnavailable):
        tool_relay.RelayServer(session, runner=lambda *_: None).start()


def test_tool_relay_creates_a_missing_dir_and_refuses_a_link(tmp_path):
    session = tmp_path / "session"
    session.mkdir(mode=0o700)
    server = tool_relay.RelayServer(session, runner=lambda *_: None)
    server.start()
    server.stop()
    assert tool_relay.relay_dir(session).is_dir()
    other = tmp_path / "other"
    (other / "elsewhere").mkdir(parents=True, mode=0o700)
    make_dir_link(tool_relay.relay_dir(other), other / "elsewhere")
    with pytest.raises(tool_relay.RelayUnavailable):
        tool_relay.RelayServer(other, runner=lambda *_: None).start()
    assert list((other / "elsewhere").iterdir()) == []


# --- 実物の失敗（差し替えなし） -----------------------------------------------------------------------------

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX の権限・名前の長さ・ループで作る")


@_POSIX_ONLY
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root は権限で止まらない")
def test_real_permission_failure_does_not_show_outside_or_crash(tmp_path, caplog):
    """親に実行権が無いと、名前は列挙できても ``lstat`` が ``EACCES``。木を作り切り、外を返さない。"""
    project = tmp_path / "project"
    minutes = project / "1_Communication" / "Minutes"
    minutes.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    make_dir_link(minutes / "linked", outside)
    (minutes / "a.md").write_text("x", encoding="utf-8")
    minutes.chmod(0o600)
    try:
        with caplog.at_level(logging.WARNING, logger="doggies.paths"):
            tree = _tree(project)
    finally:
        minutes.chmod(0o700)
    assert "linked" not in _names(_find(tree, "1_Communication", "Minutes")["children"])
    assert "PermissionError" in caplog.text


@_POSIX_ONLY
@pytest.mark.parametrize("kind", ["name_too_long", "loop"])
def test_real_name_too_long_and_loop_are_rejected_and_recorded(tmp_path, kind):
    root = tmp_path / "connectors"
    root.mkdir()
    if kind == "name_too_long":
        entry = root / ("c" * 300)
    else:
        make_symlink(root / "loop", root / "loop")
        entry = root / "loop" / "c"
    project = tmp_path / "project"
    with RunLog(cwd=project, dog="connector", run_kind="test-c") as log:
        assert inspect_entry(entry).detail_code == "not_a_directory"
    [row] = [row for row in _events(log.dir) if row["event"] == "link_check_failed"]
    assert row["payload"]["errno"] == (errno.ENAMETOOLONG if kind == "name_too_long" else errno.ELOOP)


# --- 実 Windows（Windows CI） --------------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="ジャンクションは Windows のもの")
def test_junctions_are_links_for_the_callers_on_windows(tmp_path):
    """``is_symlink()`` だけを見ていた所（#2999 の形）が、ジャンクションをリンクとして扱う。"""
    target = tmp_path / "target"
    target.mkdir()
    (target / f"{_SID}.jsonl").write_text("secret\n", encoding="utf-8")
    junction = tmp_path / "connectors" / "c"
    junction.parent.mkdir()
    make_dir_link(junction, target)
    assert inspect_entry(junction).detail_code == "not_a_directory"
    root = tmp_path / "provider"
    (root / "projects").mkdir(parents=True)
    make_dir_link(root / "projects" / "p", target)
    try:  # ジャンクションの下の記録は拾わないか、拾っても resolve の守りで止まる
        assert resume_files.find(root / "projects", f"{_SID}.jsonl") is None
    except ValueError as exc:
        assert str(exc) == "unsafe_provider_transcript"
    session = tmp_path / "session"
    session.mkdir()
    make_dir_link(tool_relay.relay_dir(session), target)
    with pytest.raises(OSError):
        tool_relay.RequestDir.open(tool_relay.relay_dir(session))
    deep = tmp_path / ("d" * 120) / ("e" * 120)
    deep.mkdir(parents=True)
    long_junction = deep / ("j" * 30)
    make_dir_link(long_junction, target)
    assert len(str(long_junction)) > 260
    assert inspect_entry(long_junction).detail_code == "not_a_directory"
