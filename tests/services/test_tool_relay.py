"""``services/tool_relay``（#2451）: host の待ち受けと、檻の中からの依頼。

session tmp は犬（LLM）が書ける場所なので、host が symlink を辿らない・上書きしないことも検査する。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from doggies.services import tool_relay

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="symlink と dir_fd は POSIX の検査")


def _wait_for(path: Path, *, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert path.exists(), f"{path} が {seconds} 秒以内に現れない"


def _echo_runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
    tool_relay.write_result(
        request_dir, {"version": 1, "id": request["id"], "ok": True, "message": "hi", "outputs": {"x": 1}}
    )


def test_marker_absent_refuses_without_writing(tmp_path: Path) -> None:
    """[LOGIC] AC-4: ``.relay`` が無ければ request を書かずに relay_not_available。"""
    rid = tool_relay.new_request_id()
    result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid}, timeout=0.5)
    assert result is None and refused is not None and refused["reason"] == "relay_not_available"
    assert not (tmp_path / "tools" / rid).exists()
    assert tool_relay.relay_marker(tmp_path) is None


def test_server_answers_a_request(tmp_path: Path) -> None:
    """[LOGIC] AC-1: host が request を見つけて runner を呼び、犬側が結果を受け取る。目印には host の pid。"""
    seen: list[dict] = []

    def runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
        seen.append(request)
        _echo_runner(request_dir, request)

    rid = tool_relay.new_request_id()
    with tool_relay.RelayServer(tmp_path, runner=runner) as server:
        marker = tool_relay.relay_marker(tmp_path)
        assert marker is not None and marker["pid"] == os.getpid()
        result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid, "args": ["a"]}, timeout=5)
        assert (tmp_path / "tools" / rid / "relay_result.json").is_file()
    assert refused is None and result is not None and result["ok"] is True and result["outputs"] == {"x": 1}
    assert seen == [{"id": rid, "args": ["a"]}] and server.errors == []
    assert not (tmp_path / "tools" / ".relay").exists()
    # 答え済みの request の dir は停止時に片付ける（host の RunLog に写しがある）。
    assert not (tmp_path / "tools" / rid).exists()


def test_server_refusal_reaches_the_cage(tmp_path: Path) -> None:
    """[LOGIC] AC-2: runner が refused.json を書けば犬側は refused を受け取る。"""

    def runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
        tool_relay.write_refused(request_dir, request["id"], "approval_required", "allow が要る")

    rid = tool_relay.new_request_id()
    with tool_relay.RelayServer(tmp_path, runner=runner):
        result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid}, timeout=5)
    assert result is None and refused == {"id": rid, "reason": "approval_required", "message": "allow が要る"}


def test_runner_exception_becomes_relay_error(tmp_path: Path) -> None:
    def runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
        raise RuntimeError("boom")

    with tool_relay.RelayServer(tmp_path, runner=runner) as server:
        _result, refused = tool_relay.request_via_relay(tmp_path, {"id": tool_relay.new_request_id()}, timeout=5)
    assert refused is not None and refused["reason"] == "relay_error" and "boom" in refused["message"]
    assert server.errors and "boom" in server.errors[0]


def test_timeout_when_nobody_answers(tmp_path: Path) -> None:
    """[LOGIC] AC-4: 待ち受けはあるが答えが無い → relay_timeout。"""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / ".relay").write_text("{}", encoding="utf-8")
    rid = tool_relay.new_request_id()
    result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid}, timeout=0.6)
    assert result is None and refused is not None and refused["reason"] == "relay_timeout"
    assert json.loads((tmp_path / "tools" / rid / "request.json").read_text(encoding="utf-8"))["id"] == rid


def test_stale_marker_is_replaced_on_start(tmp_path: Path) -> None:
    """前の host が落として残した目印は、次の host が置き直す。"""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / ".relay").write_text('{"pid": 1}', encoding="utf-8")
    with tool_relay.RelayServer(tmp_path, runner=_echo_runner):
        marker = tool_relay.relay_marker(tmp_path)
        assert marker is not None and marker["pid"] == os.getpid()


def test_request_with_wrong_id_or_shape_is_refused_as_invalid(tmp_path: Path) -> None:
    """dir 名と id が違う・object でない request.json は request_invalid（犬が読める形で返す）。"""
    rid = tool_relay.new_request_id()
    with tool_relay.RelayServer(tmp_path, runner=_echo_runner) as server:
        result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid, "args": []}, timeout=5)
        assert result is not None
        bad = tool_relay.new_request_id()
        (tmp_path / "tools" / bad).mkdir()
        (tmp_path / "tools" / bad / "request.json").write_text('{"id": "other"}', encoding="utf-8")
        _wait_for(tmp_path / "tools" / bad / "refused.json")
        data = json.loads((tmp_path / "tools" / bad / "refused.json").read_text(encoding="utf-8"))
    assert data["reason"] == "request_invalid" and server.errors


def test_dirs_that_are_not_request_ids_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "tools" / "not-a-request").mkdir(parents=True)
    (tmp_path / "tools" / "not-a-request" / "request.json").write_text("{}", encoding="utf-8")
    with tool_relay.RelayServer(tmp_path, runner=_echo_runner) as server:
        pass
    assert server.errors == [] and (tmp_path / "tools" / "not-a-request").is_dir()


@posix_only
def test_relay_dir_symlink_planted_by_the_cage_is_refused(tmp_path: Path) -> None:
    """``tools/`` が symlink（犬が置いた）なら待ち受けを起こさない。link 先には何も書かない。"""
    victim = tmp_path / "victim"
    victim.mkdir()
    (tmp_path / "tools").symlink_to(victim)
    with pytest.raises(tool_relay.RelayUnavailable) as exc:
        tool_relay.RelayServer(tmp_path, runner=_echo_runner).start()
    assert exc.value.reason == "relay_dir_not_trusted"
    assert list(victim.iterdir()) == []


@posix_only
def test_relay_dir_writable_by_other_users_is_refused(tmp_path: Path) -> None:
    """共有 /tmp の下で他の利用者も書ける mode の ``tools/`` には乗らない。"""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools").chmod(0o777)
    with pytest.raises(tool_relay.RelayUnavailable) as exc:
        tool_relay.RelayServer(tmp_path, runner=_echo_runner).start()
    assert exc.value.reason == "relay_dir_not_trusted" and "mode" in str(exc.value)
    (tmp_path / "tools").chmod(0o775)  # umask 002 の端末（group 書き込み可）は許す
    with tool_relay.RelayServer(tmp_path, runner=_echo_runner):
        pass


@posix_only
def test_host_write_replaces_planted_symlinks_instead_of_following(tmp_path: Path) -> None:
    """``relay_result.json`` とその一時名に symlink が置かれていても、host は link 先に書かず link を置き換える。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    request_dir = tmp_path / "tools" / tool_relay.new_request_id()
    request_dir.mkdir(parents=True)
    (request_dir / ".relay_result.json.tmp").symlink_to(secret)
    (request_dir / "relay_result.json").symlink_to(secret)
    handle = tool_relay.RequestDir.open(request_dir)
    try:
        tool_relay.write_result(handle, {"ok": True})
    finally:
        handle.close()
    assert secret.read_text(encoding="utf-8") == "keep"
    assert not (request_dir / "relay_result.json").is_symlink()
    assert json.loads((request_dir / "relay_result.json").read_text(encoding="utf-8")) == {"ok": True}


@posix_only
def test_request_with_a_planted_answer_is_left_alone(tmp_path: Path) -> None:
    """答えの名前が先に在る request（犬の自作自演）は host が触らない。犬側は自分の timeout に落ちる。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    rid = tool_relay.new_request_id()
    request_dir = tmp_path / "tools" / rid
    request_dir.mkdir(parents=True)
    (request_dir / "relay_result.json").symlink_to(secret)
    seen: list[dict] = []

    def runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
        seen.append(request)

    with tool_relay.RelayServer(tmp_path, runner=runner):
        _result, refused = tool_relay.request_via_relay(tmp_path, {"id": rid}, timeout=1.5)
    assert refused is not None and refused["reason"] == "relay_timeout" and seen == []
    assert secret.read_text(encoding="utf-8") == "keep"


@posix_only
def test_host_does_not_read_a_request_that_is_a_symlink(tmp_path: Path) -> None:
    """``request.json`` が host の file への symlink なら読まずに request_invalid。"""
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"id": "x", "token": "s3cr3t"}), encoding="utf-8")
    rid = tool_relay.new_request_id()
    request_dir = tmp_path / "tools" / rid
    request_dir.mkdir(parents=True)
    (request_dir / "request.json").symlink_to(secret)
    seen: list[dict] = []

    def runner(request_dir: tool_relay.RequestDir, request: dict) -> None:
        seen.append(request)

    with tool_relay.RelayServer(tmp_path, runner=runner) as server:
        _wait_for(request_dir / "refused.json")
        data = json.loads((request_dir / "refused.json").read_text(encoding="utf-8"))
    assert data["reason"] == "request_invalid" and seen == [] and server.errors


@posix_only
def test_request_dir_symlink_is_not_a_request(tmp_path: Path) -> None:
    """``tools/{id}`` 自体が symlink なら request として扱わない（link 先に答えを書かない）。"""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "request.json").write_text(json.dumps({"id": "x"}), encoding="utf-8")
    rid = tool_relay.new_request_id()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / rid).symlink_to(victim)
    with tool_relay.RelayServer(tmp_path, runner=_echo_runner) as server:
        time.sleep(1.2)
    assert sorted(p.name for p in victim.iterdir()) == ["request.json"] and server.errors == []


def test_cage_session_tmp_from_env(monkeypatch) -> None:
    monkeypatch.setenv("TMPDIR", "/x/session")
    assert tool_relay.cage_session_tmp() == Path("/x/session")
    monkeypatch.delenv("TMPDIR")
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.delenv("TEMP", raising=False)
    assert tool_relay.cage_session_tmp() is None
