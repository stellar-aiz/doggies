"""実行中の events.jsonl を端末内に置き、終わってから案件へ 1 回だけ配置する（Issue #540）。"""

from __future__ import annotations

import importlib
import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from doggies.commands.doberman import doctor as doberman_doctor
from doggies.commands.husky import doctor as husky_doctor
from doggies.commands.shepherd import doctor_facts, listen
from doggies.services import runlog as runlog_module
from doggies.services import runlog_spool
from doggies.services.confinement import IN_CONTAINER_ENV
from doggies.services.runlog import RunLog, events_file
from doggies.services.runlog_recovery import close_session, open_session, recover_events

posix_only = pytest.mark.skipif(os.name == "nt", reason="リンクと SIGKILL は POSIX の検査")


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.fixture
def project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def names(path: Path) -> list[str]:
    return [row["event"] for row in rows(path)]


def leftovers(home: Path) -> list[Path]:
    return sorted((home / ".doggies/runlogs").rglob("*.jsonl"))


def abandoned(project: Path, *events: str, dog: str = "shepherd", kind: str = "listen") -> RunLog:
    """書き手が落ちて作業分だけが残った run。落ちたプロセスと同じく、配置せずにロックだけを外す。"""
    log = RunLog(cwd=project, dog=dog, run_kind=kind)
    log.write_summary(status="running")
    for event in events:
        log.event_sync(event)
    assert log._spool_fd is not None
    os.close(log._spool_fd)
    log._release_dir()
    return log


@pytest.mark.parametrize(("dog", "kind"), [("shepherd", "listen"), ("husky", "chat"), ("doberman", "patrol")])
def test_project_gets_events_once_at_the_end(project, home, monkeypatch, dog, kind) -> None:
    """AC-1: 実行中は案件の events.jsonl へ書かず、終了時に 1 回だけ配置する。"""
    writes: list[str] = []
    placements: list[str] = []
    real_open, real_replace = os.open, RunLog._replace

    def spy_open(path, flags, *args, **kwargs):
        if Path(path).name.startswith("events.jsonl") and flags & (os.O_WRONLY | os.O_RDWR):
            writes.append(Path(path).name)
        return real_open(path, flags, *args, **kwargs)

    def spy_replace(self, src, dst):
        placements.append(dst.name)
        return real_replace(self, src, dst)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(RunLog, "_replace", spy_replace)
    with RunLog(cwd=project, dog=dog, run_kind=kind) as log:
        for n in range(500):
            log.event_sync("tick", n=n)
        assert writes == [] and "events.jsonl" not in placements
        assert sorted(p.name for p in log.dir.iterdir()) == ["summary.json"]
    assert writes == ["events.jsonl.tmp"]
    assert placements.count("events.jsonl") == 1
    assert [row["payload"]["n"] for row in rows(log.dir / "events.jsonl")] == list(range(500))
    assert sorted(p.name for p in log.dir.iterdir()) == ["events.jsonl", "summary.json"]
    assert leftovers(home) == []


def test_failed_run_is_placed_and_read_by_the_doctors(project, home) -> None:
    """AC-2: 例外で終わっても同じ件数・順序・内容で残り、doctor が読める。"""
    with pytest.raises(RuntimeError), RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        log.event_sync("一つ目", value="日本語")
        raise RuntimeError("boom")
    assert names(log.dir / "events.jsonl") == ["一つ目", "run_failed"]
    assert rows(log.dir / "events.jsonl")[0]["payload"] == {"value": "日本語"}
    assert len(husky_doctor.read_events(project, log.dir)) == 2
    assert len(doberman_doctor._read_events(project, log.dir)) == 2
    assert len(doctor_facts._read_run(log.dir).events) == 2
    assert leftovers(home) == []


def test_events_after_the_end_are_appended_to_the_placed_file(project) -> None:
    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        log.event_sync("during")
    log.event_sync("late")
    assert names(log.dir / "events.jsonl") == ["during", "late"]


@posix_only
def test_killed_process_is_diagnosable_then_recovered_once(project, home) -> None:
    """AC-3: SIGKILL された実行を診断でき、次の実行が 1 回だけ回収する。実行中は触らない。"""
    script = textwrap.dedent("""
        import sys, time
        from pathlib import Path
        from doggies.services.runlog import RunLog
        with RunLog(cwd=Path(sys.argv[1]), dog="shepherd", run_kind="listen") as log:
            for n in range(100):
                log.event_sync("tick", n=n)
            print(log.dir, flush=True)
            time.sleep(60)
    """)
    env = {k: v for k, v in os.environ.items() if k != IN_CONTAINER_ENV}
    child = subprocess.Popen([sys.executable, "-c", script, str(project)], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert child.stdout is not None
        run_dir = Path(child.stdout.readline().strip())
        # 実行中: 回収の対象にならず、doctor は途中までを読める。
        assert recover_events(project) == {}
        assert len(doctor_facts._read_run(run_dir).events) == 100
    finally:
        child.send_signal(signal.SIGKILL)
        child.wait()
    assert not (run_dir / "events.jsonl").exists()
    assert len(doctor_facts._read_run(run_dir).events) == 100

    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        pass
    assert [row["payload"]["n"] for row in rows(run_dir / "events.jsonl")] == list(range(100))
    [event] = [row for row in rows(log.dir / "events.jsonl") if row["event"] == "runlog_events_recovered"]
    assert event["payload"]["recovered"] == [f"shepherd/{run_dir.name}"]
    before = (run_dir / "events.jsonl").read_bytes()
    assert recover_events(project) == {}
    assert (run_dir / "events.jsonl").read_bytes() == before
    assert leftovers(home) == []


def test_failed_placement_keeps_the_spool_and_retries(project, home, monkeypatch) -> None:
    """AC-3: 配置に失敗したら作業分を残し、理由と大きさを summary に書き、次の実行で配置する。"""
    real = RunLog._replace

    def broken(self, src, dst):
        if dst.name == "events.jsonl":
            raise PermissionError(13, "denied")
        real(self, src, dst)

    monkeypatch.setattr(RunLog, "_replace", broken)
    monkeypatch.setattr(runlog_module, "_REPLACE_RETRY_DELAYS", ())
    with pytest.warns(UserWarning, match="placement failed"), RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        log.event_sync("kept")
    log.event_sync("late")
    unplaced = json.loads(log.summary_path.read_text(encoding="utf-8"))["events_unplaced"]
    assert unplaced["reason"] == "PermissionError" and unplaced["bytes"] > 0
    assert [e["event"] for e in husky_doctor.read_events(project, log.dir)] == ["kept", "late"]
    [kept] = recover_events(project)["kept"]
    assert (kept["run"], kept["reason"]) == (f"husky/{log.run_id}", "PermissionError")
    assert kept["path"].startswith("~/.doggies/runlogs/")

    monkeypatch.setattr(RunLog, "_replace", real)
    assert recover_events(project)["recovered_count"] == 1
    assert names(log.dir / "events.jsonl") == ["kept", "late"]
    assert leftovers(home) == []


def test_different_existing_file_is_never_changed(project, home) -> None:
    """AC-3: 案件に別の内容があれば、どちらも変えずに残す。"""
    log = abandoned(project, "mine")
    (log.dir / "events.jsonl").write_text('{"event": "other"}\n', encoding="utf-8")
    for _ in range(2):
        [kept] = recover_events(project)["kept"]
        assert kept["reason"] == "existing_differs"
    assert names(log.dir / "events.jsonl") == ["other"]
    assert len(leftovers(home)) == 1


def test_placed_but_not_removed_spool_is_not_duplicated(project, home) -> None:
    """配置の直後に落ちても、次の回収は配置済みと確かめて作業分だけを消す（後から足した行も保つ）。"""
    log = abandoned(project, "one")
    placed = log.dir / "events.jsonl"
    placed.write_bytes(leftovers(home)[0].read_bytes() + b'{"event": "late"}\n')
    assert recover_events(project)["recovered_count"] == 1
    assert names(placed) == ["one", "late"]
    assert leftovers(home) == []


def test_same_run_name_in_two_projects_never_mixes(tmp_path, home) -> None:
    """AC-4: 同じ実行名でも、別の案件の記録を読んだり配置したりしない。"""
    a, b = tmp_path / "a", tmp_path / "b"
    logs = {}
    for project in (a, b):
        project.mkdir()
        logs[project] = abandoned(project, f"from-{project.name}")
    twin = b / logs[a].dir.relative_to(a)
    twin.mkdir(parents=True, exist_ok=True)
    assert names(events_file(logs[a].dir)) == ["from-a"]
    if twin != logs[b].dir:
        assert not events_file(twin).exists()
    recover_events(a)
    assert names(logs[a].dir / "events.jsonl") == ["from-a"]
    assert not (logs[b].dir / "events.jsonl").exists()
    recover_events(b)
    assert names(logs[b].dir / "events.jsonl") == ["from-b"]


def test_unusable_local_area_falls_back_to_the_project(project, home) -> None:
    """端末内の領域を使えなければ、最初から案件へ直接書き、理由を残す。"""
    (home / ".doggies").write_text("not a directory", encoding="utf-8")
    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        log.event_sync("hello")
        assert log.events_path == log.dir / "events.jsonl"
    assert names(log.dir / "events.jsonl") == ["runlog_spool_unavailable", "hello"]


# --- 檻の子


@pytest.fixture
def child(project, tmp_path, monkeypatch):
    """host が起動した檻の子が、配置せずに落ちた状態を作る。session tmp を返す。"""
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    env = open_session(project, session_tmp)

    def crash(*events: str, kind: str = "listen-worker") -> RunLog:
        with monkeypatch.context() as inside:
            inside.setenv(IN_CONTAINER_ENV, "1")
            for key, value in env.items():
                inside.setenv(key, value)
            return abandoned(project, *events, kind=kind)

    return session_tmp, crash


def test_child_writes_only_inside_its_session_tmp(project, home, child) -> None:
    session_tmp, crash = child
    log = crash("in-child")
    assert log._spool is not None and log._spool.is_relative_to(session_tmp)
    assert leftovers(home) == []
    # host ごと落ちても、控えた場所から読めて、次の実行で回収できる。
    assert names(events_file(log.dir)) == ["in-child"]
    assert recover_events(project)["recovered_count"] == 1
    assert names(log.dir / "events.jsonl") == ["in-child"]


def test_worker_cost_is_read_after_the_worker_was_killed(project, child) -> None:
    """AC-5: 強制終了した worker の費用を、終了直後の集計が読める。"""
    session_tmp, crash = child
    log = crash("placeholder")
    with open(events_file(log.dir), "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"event": "listen_worker_start", "payload": {"session_ts": "S"}}) + "\n")
        stream.write(json.dumps({"event": "turn_metrics", "payload": {"cost_usd": 0.25}}) + "\n")
    close_session(project, session_tmp)
    cost = listen._read_worker_cost(project, "S")
    assert cost is not None and cost.cost_usd == 0.25
    assert (log.dir / "events.jsonl").exists()
    assert list(runlog_spool.sessions(project)) == []


@posix_only
@pytest.mark.parametrize("plant", ["symlink", "hardlink", "directory", "root"])
def test_links_in_the_session_tmp_are_not_followed(project, home, tmp_path, child, plant) -> None:
    """AC-6: 子が書ける場所のリンク・別名を辿って、案件の外の内容を写したり見せたりしない。"""
    session_tmp, crash = child
    log = crash("real")
    spool = log._spool
    assert spool is not None
    outside = tmp_path / "outside" / spool.parent.name
    outside.mkdir(parents=True)
    secret = outside / spool.name
    secret.write_text('{"event": "secret"}\n', encoding="utf-8")
    spool.unlink()
    if plant == "symlink":
        spool.symlink_to(secret)
    elif plant == "hardlink":
        os.link(secret, spool)
    elif plant == "directory":
        spool.parent.rmdir()
        spool.parent.symlink_to(outside)
    else:
        spool.parent.rmdir()
        spool.parent.parent.rmdir()
        spool.parent.parent.symlink_to(outside.parent)
    assert events_file(log.dir) == log.dir / "events.jsonl"
    close_session(project, session_tmp)
    assert not (log.dir / "events.jsonl").exists()
    assert leftovers(home) == []
    assert secret.read_text(encoding="utf-8") == '{"event": "secret"}\n'


@pytest.mark.parametrize("name", ["seatbelt", "bwrap", "windows_tool_gate"])
def test_every_enforcement_hands_over_and_collects(project, home, monkeypatch, name) -> None:
    """AC-3: どの隔離方式でも、子が配置せずに落ちた分を session tmp を消す前に引き取る。"""
    module = importlib.import_module(f"doggies.services.confinement.{name}")
    if name == "windows_tool_gate":
        monkeypatch.setattr(module, "_child_env", lambda tmp, _backend: {"CLAUDE_CONFIG_DIR": str(tmp)})
        monkeypatch.setattr(module, "_bridge_child_skills", lambda *_a: {})
        monkeypatch.setattr(module.confinement, "start_auth_relay", lambda *_a, **_k: None)
    else:
        monkeypatch.setattr(module, "_ensure_available", lambda: "bwrap")
        monkeypatch.setattr(module, "_confined_env", lambda _tmp, _backend: {})
    if name == "seatbelt":
        monkeypatch.setattr(module, "_start_auth_relay", lambda *_a: None)
    seen: dict = {}

    def crash(_cmd, *, cwd, env):
        with monkeypatch.context() as inside:
            inside.setenv(IN_CONTAINER_ENV, "1")
            inside.setenv(runlog_spool.SPOOL_ENV, env[runlog_spool.SPOOL_ENV])
            seen["log"] = abandoned(cwd, "in-child", kind="chat")
            seen["spool"] = seen["log"]._spool
        return 137

    monkeypatch.setattr(module.child_stderr, "run_with_stderr_tee", crash)
    run = {"seatbelt": "run_seatbelt", "bwrap": "run_bwrap"}.get(name, "run")
    assert getattr(module, run)(["husky", "chat"], project_dir=project) == 137
    assert not seen["spool"].exists()
    assert names(seen["log"].dir / "events.jsonl") == ["in-child"]
    assert leftovers(home) == [] and list(runlog_spool.sessions(project)) == []
