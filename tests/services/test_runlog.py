"""Tests for the RunLog structured-logging foundation (Issue #124)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import warnings
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.paths import LOGS_DIR
from doggies.services import build_identity
from doggies.services import runlog as runlog_module
from doggies.services.runlog import HANDOFF_ENV, RunLog, current_runlog, merge_handoffs, record_or_handoff


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_directory_layout_is_dog_and_timestamp(tmp_path: Path) -> None:
    started = datetime(2026, 4, 22, 10, 15, 23)
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="task-42", started_at=started)

    expected = tmp_path / LOGS_DIR / "husky" / "20260422-101523-task-42"
    assert runlog.dir == expected
    assert runlog.events_path == expected / "events.jsonl"
    assert runlog.summary_path == expected / "summary.json"
    assert runlog.claude_debug_path == expected / "claude-debug.log"


def test_run_id_ls_sorts_chronologically(tmp_path: Path) -> None:
    # 先頭 15 文字固定幅なので文字列比較で時系列順になる — ls -t なしでも揃う。
    early = RunLog(cwd=tmp_path, dog="husky", run_kind="task-1", started_at=datetime(2026, 4, 22, 10, 0, 0))
    late = RunLog(cwd=tmp_path, dog="husky", run_kind="task-2", started_at=datetime(2026, 4, 22, 10, 5, 0))
    assert early.run_id < late.run_id


def test_same_second_same_kind_gets_its_own_directory(tmp_path: Path) -> None:
    """同じ秒・同じ run_kind の run は別のディレクトリに書く（summary.json を上書きしない。#2313）。"""
    started = datetime(2026, 9, 30, 12, 0, 0)
    first = RunLog(cwd=tmp_path, dog="hello", run_kind="ask", started_at=started)
    second = RunLog(cwd=tmp_path, dog="hello", run_kind="ask", started_at=started)
    third = RunLog(cwd=tmp_path, dog="hello", run_kind="ask", started_at=started)
    with first, second, third:
        first.write_summary(n=1)
        second.write_summary(n=2)
        third.write_summary(n=3)
    assert [r.run_id for r in (first, second, third)] == [
        "20260930-120000-ask",
        "20260930-120000-ask-2",
        "20260930-120000-ask-3",
    ]
    assert [json.loads(r.summary_path.read_text())["n"] for r in (first, second, third)] == [1, 2, 3]
    assert json.loads(second.summary_path.read_text())["run_id"] == "20260930-120000-ask-2"


def test_context_manager_sets_and_resets_current_runlog(tmp_path: Path) -> None:
    assert current_runlog() is None
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
        assert current_runlog() is runlog
    assert current_runlog() is None


def test_event_sync_writes_jsonl_with_core_schema(tmp_path: Path) -> None:
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
        runlog.event_sync("plan_start", stage="plan", model="opus")
        runlog.event_sync(
            "tool_result",
            stage="worker",
            level="error",
            tool_use_id="toolu_abc",
            is_error=True,
            content_preview="403 Forbidden",
        )

    events = _read_jsonl(runlog.events_path)
    assert len(events) == 2

    first = events[0]
    assert set(first.keys()) == {"ts", "level", "stage", "event", "payload"}
    assert first["level"] == "info"
    assert first["stage"] == "plan"
    assert first["event"] == "plan_start"
    assert first["payload"] == {"model": "opus"}

    second = events[1]
    assert second["level"] == "error"
    assert second["stage"] == "worker"
    assert second["event"] == "tool_result"
    assert second["payload"]["is_error"] is True
    assert second["payload"]["tool_use_id"] == "toolu_abc"


async def test_event_async_lock_serializes_parallel_writes(tmp_path: Path) -> None:
    """asyncio.gather 下の並列書き込みでも events.jsonl の 1 行完結性が壊れない."""
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:

        async def writer(idx: int) -> None:
            await runlog.event("tool_use", stage="research", tool="WebSearch", i=idx)

        await asyncio.gather(*(writer(i) for i in range(50)))

    events = _read_jsonl(runlog.events_path)
    assert len(events) == 50
    indices = sorted(e["payload"]["i"] for e in events)
    assert indices == list(range(50))


def test_write_summary_merges_extra_across_calls(tmp_path: Path) -> None:
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
        runlog.write_summary(worker_attempts=2)
        runlog.write_summary(approved=True, total_cost_usd=0.52)

    data = json.loads(runlog.summary_path.read_text())
    assert data["dog"] == "husky"
    assert data["run_kind"] == "task-1"
    assert data["worker_attempts"] == 2
    assert data["approved"] is True
    assert data["total_cost_usd"] == 0.52
    assert data["status"] == "completed"
    assert "started_at" in data
    assert "ended_at" in data


def test_write_summary_is_atomic_leaves_no_tmp_file(tmp_path: Path) -> None:
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
        runlog.write_summary(foo="bar")

    # .tmp が残っていないこと（replace されているはず）
    tmp_candidate = runlog.summary_path.with_suffix(".json.tmp")
    assert not tmp_candidate.exists()
    assert runlog.summary_path.exists()


def test_exit_records_failed_status_on_exception(tmp_path: Path) -> None:
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="task-1")
    with pytest.raises(RuntimeError):
        with runlog:
            raise RuntimeError("boom")

    data = json.loads(runlog.summary_path.read_text())
    assert data["status"] == "failed"


def test_exit_records_exception_type_and_message_in_summary(tmp_path: Path) -> None:
    """[AC-8] 例外で抜けた run は summary.json に型名とメッセージを残す (#1565)。

    ``error`` ではなく ``error_type`` / ``error_message`` なのは、呼び出し側が raise 前に
    書いたより具体的な ``error`` を上書きしないため（``commands/shepherd/listen.py`` の音源失敗
    経路は真因を ``error`` に書いてから ``SystemExit(1)`` を投げる）。
    """
    runlog = RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen-worker")
    with pytest.raises(PermissionError):
        with runlog:
            runlog.event_sync("listen_worker_start", stage="listen")
            raise PermissionError(1, "Operation not permitted")

    data = json.loads(runlog.summary_path.read_text())
    assert data["error_type"] == "PermissionError"
    assert "Operation not permitted" in data["error_message"]


def test_exit_appends_failure_event_so_events_never_end_at_start(tmp_path: Path) -> None:
    """[AC-9] ``*_start`` 直後に死んでも events.jsonl に失敗行が 1 行残る (#1565)。

    本 Issue の原因（起動直後の PermissionError）は events.jsonl が ``*_start`` 1 行で終わり、
    理由がどこにも残らなかったために Docker の稼働確認という無関係な誤診を招いた。
    """
    runlog = RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen-worker")
    with pytest.raises(PermissionError):
        with runlog:
            runlog.event_sync("listen_worker_start", stage="listen")
            raise PermissionError(1, "Operation not permitted")

    events = _read_jsonl(runlog.events_path)
    assert [e["event"] for e in events] == ["listen_worker_start", "run_failed"]
    assert events[-1]["level"] == "error"
    assert events[-1]["payload"]["kind"] == "PermissionError"


def test_exit_writes_no_failure_event_on_success(tmp_path: Path) -> None:
    """正常終了では ``run_failed`` を書かない（失敗行の存在が失敗のシグナルであること）。"""
    with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
        runlog.event_sync("plan_start", stage="plan")

    assert [e["event"] for e in _read_jsonl(runlog.events_path)] == ["plan_start"]
    data = json.loads(runlog.summary_path.read_text())
    assert data["status"] == "completed"
    assert "error_type" not in data


def test_mark_failed_fails_the_run_without_an_exception(tmp_path: Path) -> None:
    """``mark_failed`` が積まれた run は例外が無くても "completed" を名乗らない（#1568）."""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting-minutes") as runlog:
        runlog.mark_failed("skill_unresolved", skill="meeting-minutes", stage="post-meeting")

    data = json.loads(runlog.summary_path.read_text())
    assert data["status"] == "failed"
    assert data["failed_reasons"] == [
        {"reason": "skill_unresolved", "skill": "meeting-minutes", "stage": "post-meeting"}
    ]
    # 例外は起きていないので #1565 の例外由来キーは付かない（統合した __exit__ の分岐）。
    assert "error_type" not in data


def test_mark_failed_with_non_ascii_reason_writes_utf8_summary(tmp_path: Path) -> None:
    """AC-4 (#1935): summary.json は events.jsonl 同様 UTF-8 で書かれる。

    ``mark_failed`` の ``fields``（呼び出し側が渡す任意の付随情報。#1568 の実 API）に
    日本語・絵文字を積んでも、以前は ``write_summary`` の ``write_text()`` が
    encoding 未指定で ja-JP Windows のロケール（cp932）に依存し、CP932 外の文字
    （絵文字等）で ``UnicodeEncodeError`` を投げていた（``except OSError`` はこれを
    拾わないため、プロセスごと落ちていた）。encoding="utf-8" 明示後は任意の Unicode
    文字列を符号化できるので、その例外自体が発生しなくなる。
    """
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting-minutes") as runlog:
        runlog.mark_failed("skill_unresolved", skill="meeting-minutes", detail="山田🐕")

    raw = runlog.summary_path.read_bytes()
    data = json.loads(raw.decode("utf-8"))  # 厳密デコードできること自体が検証点。
    assert data["failed_reasons"] == [{"reason": "skill_unresolved", "skill": "meeting-minutes", "detail": "山田🐕"}]


def test_run_without_mark_failed_stays_completed(tmp_path: Path) -> None:
    """理由が積まれなければ従来どおり completed（呼ばない側の対照）."""
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as runlog:
        runlog.write_summary(total_cost_usd=0.5)

    data = json.loads(runlog.summary_path.read_text())
    assert data["status"] == "completed"
    assert "failed_reasons" not in data


def test_failed_reasons_accumulate_and_merge_with_extras(tmp_path: Path) -> None:
    """1 run に複数の stage session が並ぶ犬でも、前段の記録が上書きされない."""
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="sniff") as runlog:
        runlog.write_summary(total_cost_usd=1.03)
        runlog.mark_failed("skill_unresolved", skill="a-skill")
        runlog.mark_failed("gate_timeout", gate_id="availability")

    data = json.loads(runlog.summary_path.read_text())
    assert [entry["reason"] for entry in data["failed_reasons"]] == ["skill_unresolved", "gate_timeout"]
    assert data["total_cost_usd"] == 1.03


def test_event_sync_tolerates_io_failure_with_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I/O 失敗時は warn のみで例外を伝播させない（2h ラン中断防止）."""
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="task-1")
    runlog.ensure_dir()

    def boom(*_args, **_kwargs) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(runlog, "_write_event_line", boom)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        runlog.event_sync("tool_use", stage="worker", tool="WebFetch")

    assert any("RunLog.event_sync write failed" in str(w.message) for w in caught)


def test_event_sync_notifies_observer_with_record(tmp_path: Path) -> None:
    """observer（#1036）は events.jsonl に書くのと同じ record を同期的に受け取る."""
    seen: list[dict] = []
    with RunLog(cwd=tmp_path, dog="husky", run_kind="order") as runlog:
        runlog.observer = seen.append
        runlog.event_sync("tool_use", stage="order", tool="Write", input_hint="plan.md")

    assert len(seen) == 1
    assert seen[0]["event"] == "tool_use"
    assert seen[0]["payload"] == {"tool": "Write", "input_hint": "plan.md"}
    # ファイル側にも同じイベントが書かれている（observer は書き込みを置き換えない）
    events = _read_jsonl(runlog.events_path)
    assert [e["event"] for e in events] == ["tool_use"]


async def test_event_async_notifies_observer_with_record(tmp_path: Path) -> None:
    seen: list[dict] = []
    with RunLog(cwd=tmp_path, dog="husky", run_kind="order") as runlog:
        runlog.observer = seen.append
        await runlog.event("tool_use", stage="order", tool="Bash", input_hint="ls")

    assert [r["event"] for r in seen] == ["tool_use"]


def test_observer_failure_never_breaks_logging(tmp_path: Path) -> None:
    """observer 内の例外は warn に落とし、主処理（ファイル書き込み）を止めない."""
    runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="order")
    runlog.ensure_dir()

    def broken_observer(_record: dict) -> None:
        raise RuntimeError("observer down")

    runlog.observer = broken_observer

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        runlog.event_sync("tool_use", stage="order", tool="Bash", input_hint="ls")

    assert any("RunLog observer failed" in str(w.message) for w in caught)
    events = _read_jsonl(runlog.events_path)
    assert [e["event"] for e in events] == ["tool_use"]


class TestBuildIdentityInSummary:
    """``summary.json`` の ``build``（#2238）。

    「どの版のコードが走ったか」を全犬の run から言えるようにする。載せ先が
    ``RunLog.__enter__`` なのは、そこが 6 犬 15 経路の唯一の RunLog 開始点だから
    （犬ごとの開始 event に足すと同じ語彙が 6 犬ぶん増える。憲章 5「新形式は最後の手段」）。
    """

    @pytest.fixture(autouse=True)
    def _clear_build_cache(self):
        build_identity.probe_build.cache_clear()
        yield
        build_identity.probe_build.cache_clear()

    @pytest.mark.parametrize(
        ("dog", "run_kind"),
        [("husky", "task-42"), ("doberman", "sniff"), ("shepherd", "listen")],
    )
    def test_every_dog_run_stamps_build(self, tmp_path: Path, dog: str, run_kind: str) -> None:
        """どの犬・どの run_kind でも ``summary.json`` に ``build`` が載る。 # [LOGIC] AC-1"""
        with RunLog(cwd=tmp_path, dog=dog, run_kind=run_kind) as runlog:
            pass

        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        assert set(summary["build"]) == {
            "doggies",
            "editable",
            "git",
            "git_error",
            "playwright",
            "browser",
            "plugins",
            "plugins_error",
        }

    def test_build_is_stamped_at_entry_not_at_exit(self, tmp_path: Path) -> None:
        """run の途中でクラッシュしても ``build`` は残る（``__enter__`` で書く）。 # [LOGIC] AC-1"""
        runlog = RunLog(cwd=tmp_path, dog="husky", run_kind="task-1")
        with pytest.raises(RuntimeError), runlog:
            summary_during_run = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
            assert summary_during_run["build"]["editable"] in (True, False)
            raise RuntimeError("boom")

        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        assert summary["status"] == "failed"
        assert "build" in summary

    def test_entry_spawns_at_most_one_subprocess_bounded_to_build_git(self, tmp_path: Path) -> None:
        """RunLog 開始で起きる subprocess は ``build.git`` の高々 1 回だけ。 # [LOGIC] AC-4

        全犬の全 run が通る点なので、ここに probe が積み上がると起動が数秒遅くなる。
        唯一の意図的な例外（editable 限定・timeout 付き・高々 1 回の git 呼び出し）が
        ``services/build_identity`` の namespace に閉じていることも合わせて固定する
        （さもないと patch 対象が変わっただけで気付かず通る）。
        """
        assert not hasattr(runlog_module, "subprocess")

        with patch.object(build_identity.subprocess, "run", wraps=build_identity.subprocess.run) as git_run:
            with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1"):
                pass

        assert git_run.call_count <= 1

    def test_non_editable_install_spawns_no_subprocess(self, tmp_path: Path) -> None:
        """配布版（editable でない）では git を一切呼ばない。 # [LOGIC] AC-4"""
        with (
            patch.object(build_identity, "_is_editable_install", return_value=False),
            patch.object(build_identity.subprocess, "run") as spy,
        ):
            with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1"):
                pass

        spy.assert_not_called()

    def test_probe_failure_leaves_build_null_and_never_aborts_the_run(self, tmp_path: Path) -> None:
        """probe が想定外に落ちても run は始まり、``build: null`` が残る。 # [LOGIC] AC-1"""
        with (
            patch.object(runlog_module, "probe_build", side_effect=RuntimeError("boom")),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            with RunLog(cwd=tmp_path, dog="husky", run_kind="task-1") as runlog:
                pass

        assert any("RunLog build probe failed" in str(w.message) for w in caught)
        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        assert summary["build"] is None
        assert summary["status"] == "completed"


def test_redact_and_record_scope_apply_to_every_record(tmp_path: Path) -> None:
    """``redact`` は event・summary の全書き込みに、record scope の fields は scope の中の record に効く（#2313）。"""
    from doggies.services.runlog import record_scope

    with RunLog(cwd=tmp_path, dog="rt", run_kind="x") as runlog:
        runlog.redact = lambda value: json.loads(json.dumps(value).replace("s3cr3t-value", "[secret:k]"))
        with record_scope({"turn_seq": 2, "label": "step-9"}, debug_name="claude-debug-t002.log"):
            runlog.event_sync("tool_result", content_preview="got s3cr3t-value")
            assert runlog.debug_path == runlog.dir / "claude-debug-t002.log"
        runlog.event_sync("after", note="s3cr3t-value")
        runlog.write_summary(note="s3cr3t-value")
        assert runlog.debug_path == runlog.claude_debug_path
    events = _read_jsonl(runlog.events_path)
    by_name = {e["event"]: e["payload"] for e in events}
    assert by_name["tool_result"] == {"turn_seq": 2, "label": "step-9", "content_preview": "got [secret:k]"}
    assert by_name["after"] == {"note": "[secret:k]"}
    assert "s3cr3t-value" not in runlog.summary_path.read_text()


def test_claude_stderr_log_is_redacted(tmp_path: Path) -> None:
    from doggies.services.llm.backend.claude import ClaudeBackend
    from tests.services.llm.backend.test_claude import _CtxStub, _spec

    with RunLog(cwd=tmp_path, dog="rt", run_kind="x") as runlog:
        runlog.redact = lambda value: value.replace("s3cr3t-value", "[secret:k]") if isinstance(value, str) else value
        sink = ClaudeBackend(spec=_spec(), ctx=_CtxStub())._stderr_sink()
        sink("env: s3cr3t-value")
    assert runlog.claude_stderr_path.read_text() == "env: [secret:k]\n"


@pytest.mark.skipif(sys.platform == "win32", reason="symlink と O_NOFOLLOW は POSIX の検査")
def test_planted_symlinks_in_the_run_dir_are_not_followed(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: 犬が run の dir に置いた symlink を host が辿って link 先に書かない。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    log = RunLog(cwd=project, dog="tool", run_kind="x")
    log._claim_dir()
    (log.dir / "events.jsonl").symlink_to(secret)
    (log.dir / "summary.json.tmp").symlink_to(secret)
    log.event_sync("hello", stage="t")
    with pytest.warns(UserWarning, match="placement failed"):
        log.publish_events()
    log.write_summary(status="running")
    assert secret.read_text(encoding="utf-8") == "keep"
    assert not (log.dir / "summary.json.tmp").exists()
    assert json.loads((log.dir / "summary.json").read_text(encoding="utf-8"))["status"] == "running"


@pytest.mark.skipif(sys.platform == "win32", reason="FIFO は POSIX の検査")
def test_planted_fifo_does_not_block_the_host(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: events.jsonl の位置に FIFO が置かれていても host は待たずに warning で続く。"""
    project = tmp_path / "project"
    project.mkdir()
    log = RunLog(cwd=project, dog="tool", run_kind="x")
    log._claim_dir()
    os.mkfifo(log.dir / "events.jsonl")
    log.event_sync("hello", stage="t")
    with pytest.warns(UserWarning, match="placement failed"):
        log.publish_events()


@pytest.mark.skipif(sys.platform == "win32", reason="symlink は POSIX の検査")
def test_symlinked_logs_dir_refuses_the_whole_run(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: ``logs/{dog}`` が symlink なら run の dir を作らず、events も summary も書かない。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / LOGS_DIR).mkdir(parents=True)
    (project / LOGS_DIR / "tool").symlink_to(outside)
    with pytest.warns(UserWarning, match="symlink"):
        log = RunLog(cwd=project, dog="tool", run_kind="x")
        log._claim_dir()
    with pytest.warns(UserWarning):
        log.event_sync("hello", stage="t")
        log.write_summary(status="running")
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="dir_fd は POSIX の検査")
def test_writes_follow_the_claimed_dir_fd_not_the_path(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: 掴んだ後に ``logs/{dog}`` を symlink に差し替えても、書き込みは元の dir に届く。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    with RunLog(cwd=project, dog="tool", run_kind="x") as log:
        real_dir = log.dir.resolve()
        dog_dir = project / LOGS_DIR / "tool"
        moved = tmp_path / "moved"
        dog_dir.rename(moved)
        dog_dir.symlink_to(outside)
        log.event_sync("after-swap", stage="t")
        log.write_summary(status="running")
    assert "after-swap" in (moved / real_dir.name / "events.jsonl").read_text(encoding="utf-8")
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="hardlink は POSIX の検査")
def test_planted_hardlink_is_not_written(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: events.jsonl の位置に host の file の別名（hardlink）が置かれていても書かない。"""
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    log = RunLog(cwd=project, dog="tool", run_kind="x")
    log._claim_dir()
    os.link(secret, log.dir / "events.jsonl")
    log.event_sync("hello", stage="t")
    with pytest.warns(UserWarning, match="nlink"):
        log.publish_events()
    assert secret.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(sys.platform == "win32", reason="dir_fd は POSIX の検査")
def test_writes_after_exit_still_refuse_a_swapped_dir(tmp_path: Path) -> None:
    """[LOGIC] AC-1（#2461）: ``with`` を出て fd を閉じた後も path に戻らず、差し替えた symlink を辿らない。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    with RunLog(cwd=project, dog="tool", run_kind="x") as log:
        pass
    dog_dir = project / LOGS_DIR / "tool"
    dog_dir.rename(tmp_path / "moved")
    dog_dir.symlink_to(outside)
    with pytest.warns(UserWarning):
        log.event_sync("late", stage="t")
        log.write_summary(status="late")
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="junction は Windows の検査")
def test_windows_junction_in_the_chain_refuses_the_run(tmp_path: Path) -> None:
    """[LOGIC] AC-1 / AC-3（#2461）: Windows で ``logs/{dog}`` が junction なら run の dir を作らず何も書かない。"""
    import importlib

    winapi = importlib.import_module("_winapi")  # CPython の Windows 専用 module（junction を作る唯一の標準の口）
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / LOGS_DIR).mkdir(parents=True)
    winapi.CreateJunction(str(outside), str(project / LOGS_DIR / "tool"))
    with pytest.warns(UserWarning):
        log = RunLog(cwd=project, dog="tool", run_kind="x")
        log._claim_dir()
        log.event_sync("hello", stage="t")
        log.write_summary(status="running")
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows の handle の検査")
def test_windows_run_dir_is_held_while_open(tmp_path: Path) -> None:
    """[LOGIC] AC-3（#2461）: Windows では ``with`` の間 run の dir の handle を持ち、rename できない。出れば書ける。"""
    project = tmp_path / "project"
    project.mkdir()
    with RunLog(cwd=project, dog="tool", run_kind="x") as log:
        log.event_sync("hello", stage="t")
        with pytest.raises(OSError):
            (project / LOGS_DIR / "tool").rename(tmp_path / "moved")
    assert "hello" in (log.dir / "events.jsonl").read_text(encoding="utf-8")
    assert json.loads((log.dir / "summary.json").read_text(encoding="utf-8"))["status"] == "completed"


@pytest.mark.parametrize(
    "dog,run_kind", [("../x", "chat"), ("husky", "a/b"), ("husky", ".."), ("", "chat"), ("husky", "")]
)
def test_dog_and_run_kind_cannot_name_a_path(tmp_path: Path, dog: str, run_kind: str) -> None:
    """[LOGIC] AC-1（#2461）: dir 名に入る ``dog`` / ``run_kind`` に path の区切りや ``..`` は使えない。"""
    with pytest.raises(ValueError, match="RunLog の"):
        RunLog(cwd=tmp_path, dog=dog, run_kind=run_kind)


def test_record_failure_closes_the_run_as_failed(tmp_path):
    """#2892: 例外で ``with`` を抜けられない呼び手も、``__exit__`` と同じ書き手で run を失敗として閉じる。"""
    import json

    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        runlog.record_failure("PostMeetingAborted", "中断")
        summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
        events = [json.loads(ln) for ln in runlog.events_path.read_text(encoding="utf-8").splitlines()]

    assert summary["status"] == "failed"
    assert summary["error_type"] == "PostMeetingAborted" and summary["error_message"] == "中断"
    assert events[-1]["event"] == "run_failed" and events[-1]["payload"] == {
        "kind": "PostMeetingAborted",
        "message": "中断",
    }


# ---------------------------------------------------------------------------
# host の記録を子の RunLog へ渡す（#3144）
# ---------------------------------------------------------------------------


def test_record_or_handoff_writes_to_the_open_runlog_and_hands_nothing_off(tmp_path: Path) -> None:
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        assert record_or_handoff("host_prepared", roots=[], seconds=0.0) == {}

    (row,) = _read_jsonl(runlog.events_path)
    assert row["event"] == "host_prepared"
    assert row["payload"] == {"roots": [], "seconds": 0.0}


def test_handoff_round_trips_into_the_first_runlog_the_child_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """host（RunLog 無し）が作った値を子の env に置くと、子の最初の RunLog に host と同じ形の行が残る。"""
    monkeypatch.delenv(HANDOFF_ENV, raising=False)
    roots = [{"root": "C:/案件", "decision": "ready", "seconds": 0.0}]
    handoff = record_or_handoff("host_prepared", roots=roots, seconds=0.0)
    assert list(handoff) == [HANDOFF_ENV]

    monkeypatch.setenv(HANDOFF_ENV, handoff[HANDOFF_ENV])
    with RunLog(cwd=tmp_path, dog="husky", run_kind="session") as first:
        assert HANDOFF_ENV not in os.environ  # 孫プロセスへ引き継がない
    with RunLog(cwd=tmp_path, dog="husky", run_kind="title") as second:
        pass

    (row,) = [json.loads(line) for line in first.events_path.read_text(encoding="utf-8").splitlines()]
    assert handoff[HANDOFF_ENV].isascii()
    assert row["ts"] == json.loads(handoff[HANDOFF_ENV])[0]["ts"]  # host が記録した時刻のまま
    assert (row["event"], row["stage"], row["level"]) == ("host_prepared", None, "info")
    assert row["payload"] == {"roots": roots, "seconds": 0.0}
    assert not second.events_path.exists() or _read_jsonl(second.events_path) == []


def test_merged_handoffs_keep_every_row_in_order_into_the_child_runlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3244: 1 つの子へ 2 件を渡しても、どちらも消えずに渡した順で書き写される。空の値は無視する。"""
    monkeypatch.delenv(HANDOFF_ENV, raising=False)
    first = record_or_handoff("host_prepared", roots=[], seconds=0.0)
    second = record_or_handoff("confined_entrypoint", enforcement="windows-tool-gate", source="runtime", path="x")
    assert merge_handoffs({}, {}) == {}

    monkeypatch.setenv(HANDOFF_ENV, merge_handoffs(first, {}, second)[HANDOFF_ENV])
    with RunLog(cwd=tmp_path, dog="husky", run_kind="session") as runlog:
        pass

    rows = _read_jsonl(runlog.events_path)
    assert [row["event"] for row in rows] == ["host_prepared", "confined_entrypoint"]


@pytest.mark.parametrize(
    "raw", ["{broken", "42", '[{"ts": "t", "event": "x"}]', '[{"ts": "t", "event": "x", "payload": 1}]', '["x"]']
)
def test_broken_handoff_is_dropped_with_a_warning_and_never_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(HANDOFF_ENV, raw)
    with pytest.warns(UserWarning, match="RunLog handoff dropped"):
        with RunLog(cwd=tmp_path, dog="husky", run_kind="session") as runlog:
            pass

    assert HANDOFF_ENV not in os.environ
    assert not runlog.events_path.exists() or _read_jsonl(runlog.events_path) == []
    assert json.loads(runlog.summary_path.read_text(encoding="utf-8"))["status"] == "completed"


def _winerr(code: int) -> PermissionError:
    exc = PermissionError(13, "locked")
    exc.winerror = code  # type: ignore[attr-defined]
    return exc


def _flaky_replace(failures: list[OSError]):
    real = RunLog._replace
    calls: list[int] = []

    def fake(self: RunLog, src: Path, dst: Path) -> None:
        calls.append(1)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        real(self, src, dst)

    return fake, calls


def test_write_summary_retries_sharing_violation_then_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#41 AC-1: winerror 32 が 2 回続いても 3 回目で置き換わり、tmp が残らない。"""
    monkeypatch.setattr(runlog_module.time, "sleep", lambda _s: None)
    runlog = RunLog(cwd=tmp_path, dog="doberman", run_kind="status")
    fake, calls = _flaky_replace([_winerr(32), _winerr(32)])
    with patch.object(RunLog, "_replace", fake):
        runlog.write_summary(status="failed")
    assert len(calls) == 3
    assert json.loads(runlog.summary_path.read_text())["status"] == "failed"
    assert not runlog.summary_path.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize(("exc", "attempts"), [(_winerr(5), 5), (OSError(28, "disk full"), 1)])
def test_write_summary_failure_is_recorded_as_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: OSError, attempts: int
) -> None:
    """#41 AC-2/3: 通らないときは例外を上げず summary_write_failed を残す。winerror 32/5 以外はやり直さない。"""
    monkeypatch.setattr(runlog_module.time, "sleep", lambda _s: None)
    runlog = RunLog(cwd=tmp_path, dog="doberman", run_kind="status")
    calls: list[int] = []

    def always_fail(self: RunLog, src: Path, dst: Path) -> None:
        calls.append(1)
        raise exc

    with patch.object(RunLog, "_replace", always_fail), pytest.warns(UserWarning):
        runlog.write_summary(status="failed")
    assert len(calls) == attempts
    events = [e for e in _read_jsonl(runlog.events_path) if e["event"] == "summary_write_failed"]
    assert len(events) == 1
    assert events[0]["payload"]["attempts"] == attempts
    assert events[0]["payload"]["winerror"] == getattr(exc, "winerror", None)
