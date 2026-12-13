"""Diagnose current chat lifecycle and historical failures without model or journal reads."""

from __future__ import annotations

import inspect
import json
import re

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.husky import doctor
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_symlink


def _run(project, *, events=(), summary=None):
    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        log.event_sync("chat_start", stage="chat")
        for event, payload in events:
            log.event_sync(event, stage="chat", **payload)
        run = log.dir
    if summary is not None:
        document = json.loads((run / "summary.json").read_text())
        (run / "summary.json").write_text(json.dumps({**document, **summary}))
    return run


def test_normal_chat_without_gate_or_journal_is_healthy_and_does_not_call_model(tmp_path, monkeypatch):
    run = _run(tmp_path)
    assert doctor.inspect_run(tmp_path, run) == {"run": run.name, "status": "completed"}

    def unexpected_model(*_args, **_kwargs):
        pytest.fail("doctor must not open a model backend")

    monkeypatch.setattr("doggies.commands.husky.chat.resolve_backend", unexpected_model)
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    assert response.exit_code == 0, response.output
    assert json.loads(response.output)["runs"] == [{"run": run.name, "status": "completed"}]
    summary = next((tmp_path / ".doggies/logs/husky").glob("*-doctor/summary.json"))
    assert json.loads(summary.read_text())["check_type"] == "chat_run"


def test_codex_diagnostics_preserve_settings_and_failure_without_stderr_or_paths(tmp_path):
    run = _run(
        tmp_path,
        events=[
            (
                "codex_thread_settings",
                {
                    "operation": "thread_resume",
                    "state": "received",
                    "requested_sandbox": "workspace-write",
                    "requested_approval": "deny_all",
                    "effective_sandbox": "readOnly",
                    "effective_approval": "never",
                    "network_access": False,
                },
            ),
            (
                "codex_execution_diagnostic",
                {
                    "source": "app_server_stderr",
                    "reason": "blocked_by_policy",
                    "shell": "pwsh.exe",
                    "stderr_tail": "private command and customer path",
                    "os_error_code": 5,
                },
            ),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    diagnostics = report["codex_diagnostics"]
    assert diagnostics[0]["effective_sandbox"] == "readOnly"
    assert diagnostics[0]["network_access"] is False
    assert diagnostics[1]["reason"] == "blocked_by_policy"
    assert diagnostics[1]["os_error_code"] == 5
    assert "private" not in json.dumps(report)
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    assert response.exit_code == 1
    assert json.loads(response.output)["runs"][0]["codex_diagnostics"] == diagnostics


def test_turn_model_source_is_visible_without_private_text(tmp_path):
    run = _run(
        tmp_path,
        events=[
            (
                "turn_model",
                {
                    "provider": "codex",
                    "model": "gpt-test",
                    "source": "requested",
                    "prompt": "private",
                },
            )
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["turn_observations"] == [{"event": "turn_model", "model": "gpt-test", "source": "requested"}]
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize("backend", ["claude", "codex"])
def test_response_stream_reports_counts_and_outcome_without_text(tmp_path, backend):
    secret = "機密の回答"
    run = _run(
        tmp_path,
        events=[
            ("response_started", {"response_id": "private-id", "seq": 0, "backend": backend}),
            ("response_text_delta", {"response_id": "private-id", "seq": 1, "text": secret}),
            ("response_text_delta", {"response_id": "private-id", "seq": 2, "text": secret}),
            (
                "response_finished",
                {"response_id": "private-id", "seq": 3, "text": secret, "outcome": "completed", "reason": ""},
            ),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["response_stream"] == [{"started": True, "delta_count": 2, "finished": True, "outcome": "completed"}]
    assert secret not in json.dumps(report, ensure_ascii=False)
    assert "private-id" not in json.dumps(report)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [("stopped", "user_stop"), ("failed", "response_final_text_conflict")],
)
def test_response_stream_diagnoses_stop_and_contract_failure(tmp_path, outcome, reason):
    run = _run(
        tmp_path,
        events=[
            ("response_started", {"response_id": "private-id", "seq": 0}),
            ("response_text_delta", {"response_id": "private-id", "seq": 1, "text": "秘密"}),
            (
                "response_finished",
                {"response_id": "private-id", "seq": 2, "text": "秘密", "outcome": outcome, "reason": reason},
            ),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["response_stream"] == [
        {"started": True, "delta_count": 1, "finished": True, "outcome": outcome, "reason": reason}
    ]
    assert "秘密" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize("secret", ["機密の依頼原文とprovider応答", "private-token", "session-id-1234"])
def test_provider_failure_retains_type_but_not_raw_message(tmp_path, secret):
    run = _run(
        tmp_path,
        events=[("run_failed", {"kind": "ProviderError", "message": secret})],
        summary={"status": "failed", "error_type": "ProviderError", "error": secret, "error_message": secret},
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["error_type"] == "ProviderError"
    assert report["stops"] == [{"event": "run_failed", "kind": "ProviderError"}]
    assert secret not in json.dumps(report, ensure_ascii=False)


def test_codex_tree_stop_is_listed_with_limit_values_in_order(tmp_path):
    """Codex の token 上限停止（#2695 E3 と同じ形）が stops に起きた順で出る（#2710 AC-1）。"""
    limit = {"provider": "codex", "limit_name": "task_tokens", "configured": 6000, "observed": 15794}
    run = _run(
        tmp_path,
        events=[
            ("turn_execution_stop_requested", {**limit, "root_thread_id": "thr", "root_turn_id": "turn"}),
            ("agent_interrupt_requested", {"provider": "codex", "thread_id": "thr", "turn_id": "turn"}),
            ("agent_interrupt_acknowledged", {"provider": "codex", "thread_id": "thr", "turn_id": "turn"}),
            ("turn_execution_tree_quiescent", {**limit, "known_threads": 1, "terminal_turns": 1}),
        ],
    )
    assert doctor.inspect_run(tmp_path, run)["stops"] == [
        {"event": "turn_execution_stop_requested", **limit},
        {"event": "agent_interrupt_requested", "provider": "codex"},
        {"event": "agent_interrupt_acknowledged", "provider": "codex"},
        {"event": "turn_execution_tree_quiescent", **limit},
    ]


def test_codex_user_stop_is_progress_not_limit_stop(tmp_path):
    run = _run(
        tmp_path,
        events=[
            ("turn_execution_stop_requested", {"reason": "user_stop", "provider": "codex"}),
            ("agent_interrupt_requested", {"provider": "codex"}),
            ("agent_interrupt_acknowledged", {"provider": "codex"}),
            ("turn_execution_tree_quiescent", {"reason": "user_stop", "provider": "codex"}),
            ("turn_interrupted", {"terminal_reason": "user_stop", "provider": "codex"}),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report.get("stops", []) == []
    assert {item["event"] for item in report["user_stop"]} == {"turn_interrupted"}
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    assert response.exit_code == 0, response.output
    assert "turn_interrupted" in response.output


def test_execution_limits_and_classified_failure_are_readable(tmp_path):
    run = _run(
        tmp_path,
        events=[
            (
                "execution_limits",
                {
                    "max_turns": 200,
                    "max_cost_usd": 20.0,
                    "limits": {
                        "max_turns": {"configured": 200, "enforced_by": "none", "reason": "unsupported"},
                        "task_tokens": {
                            "configured": 200_000,
                            "enforced_by": "doggies",
                            "reason": "private provider output",
                        },
                    },
                },
            ),
            (
                "backend_failure",
                {
                    "reason": "connect_failed",
                    "phase": "thread_start",
                    "error_type": "TimeoutError",
                    "message": "private provider output",
                },
            ),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    limits = report["turn_observations"][0]
    assert limits["max_turns"] == 200 and limits["max_cost_usd"] == 20.0
    assert limits["limits"]["max_turns"]["enforced_by"] == "none"
    assert "reason" not in limits["limits"]["task_tokens"]
    assert report["stops"] == [
        {
            "event": "backend_failure",
            "reason": "connect_failed",
            "phase": "thread_start",
            "error_type": "TimeoutError",
        }
    ]
    assert "private provider output" not in json.dumps(report)


def test_response_deadline_and_cached_input_are_diagnostic_not_spend(tmp_path):
    run = _run(
        tmp_path,
        events=[
            (
                "execution_limits",
                {
                    "max_model_responses": 200,
                    "max_duration_seconds": 1800,
                    "max_cost_usd": 20,
                    "limits": {
                        "max_model_responses": {"configured": 200, "enforced_by": "doggies"},
                        "max_cost_usd": {"configured": 20, "enforced_by": "none", "reason": "usd_cost_not_reported"},
                    },
                },
            ),
            (
                "turn_usage_updated",
                {
                    "input_tokens": 220_000,
                    "cached_input_tokens": 200_000,
                    "output_tokens": None,
                    "tree_model_responses": 7,
                    "cached_input_is_part_of_input": True,
                },
            ),
            ("turn_execution_stop_requested", {"reason": "max_duration_seconds", "configured": 1800, "observed": 1801}),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    limits, usage = report["turn_observations"]
    assert limits["limits"]["max_cost_usd"]["enforced_by"] == "none"
    assert usage["cached_input_tokens"] == 200_000
    assert usage["cached_input_is_part_of_input"] is True
    assert "output_tokens" not in usage
    assert report["stops"] == [
        {
            "event": "turn_execution_stop_requested",
            "reason": "max_duration_seconds",
            "configured": 1800,
            "observed": 1801,
        }
    ]


@pytest.mark.parametrize(
    ("limit_name", "configured", "depth", "total"),
    [("subagents.max_total", 4, 1, 5), ("subagents.max_depth", 1, 2, 1)],
)
def test_codex_subagent_limit_stop_is_named_in_doctor(tmp_path, limit_name, configured, depth, total):
    """#3680 AC-5: Codex のサブエージェント上限での停止を、上限の名前つきで stops に出す。"""
    observed = total if limit_name.endswith("total") else depth
    limit = {"provider": "codex", "limit_name": limit_name, "configured": configured, "observed": observed}
    spawned = {"agent_id": "child", "parent_id": "root", "depth": depth, "total": total, "parent_depth_known": True}
    run = _run(
        tmp_path,
        events=[
            ("subagent_started", {"provider": "codex", **spawned}),
            ("turn_execution_stop_requested", {**limit, "reason": limit_name}),
            ("turn_execution_tree_quiescent", {**limit, "reason": limit_name}),
            ("turn_execution_stopped", {**limit, "reason": "budget_exhausted"}),
        ],
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["stops"] == [
        {"event": "turn_execution_stop_requested", **limit, "reason": limit_name},
        {"event": "turn_execution_tree_quiescent", **limit, "reason": limit_name},
        {"event": "turn_execution_stopped", **limit, "reason": "budget_exhausted"},
    ]
    observation = next(row for row in report["turn_observations"] if row["event"] == "subagent_started")
    assert observation["depth"] == depth and observation["total"] == total
    assert observation["parent_depth_known"] is True


def test_every_codex_stop_path_event_is_a_doctor_stop():
    """Codex の停止経路が書く語彙を足したら doctor の stops にも足す（憲章 5、#2710 の再発防止）。"""
    from doggies.services.llm.backend.codex import _CodexTreeSupervisor

    source = inspect.getsource(_CodexTreeSupervisor._stop_tree) + inspect.getsource(_CodexTreeSupervisor._interrupt)
    emitted = set(re.findall(r'self\._record\(\s*"(\w+)"', source))
    assert emitted == {
        "turn_execution_stop_requested",
        "turn_execution_tree_quiescent",
        "turn_execution_shutdown_unverified",
        "agent_interrupt_requested",
        "agent_interrupt_acknowledged",
    }
    assert emitted <= doctor._STOP_EVENTS


def test_codex_unverified_shutdown_keeps_error_type_but_not_message(tmp_path):
    """全停止を確認できずに runtime を落とした記録が stops に出る（#2710 AC-2）。"""
    run = _run(
        tmp_path,
        events=[
            (
                "turn_execution_shutdown_unverified",
                {
                    "provider": "codex",
                    "limit_name": "task_tokens",
                    "configured": 6000,
                    "observed": 15794,
                    "error_type": "TimeoutError",
                    "error": "Codex tree interrupt deadline exceeded",
                },
            )
        ],
    )
    assert doctor.inspect_run(tmp_path, run)["stops"] == [
        {
            "event": "turn_execution_shutdown_unverified",
            "provider": "codex",
            "limit_name": "task_tokens",
            "configured": 6000,
            "observed": 15794,
            "error_type": "TimeoutError",
        }
    ]


@pytest.mark.parametrize("file", ["events.jsonl", "summary.json"])
def test_corrupt_json_is_diagnosed_without_crashing(tmp_path, file):
    run = _run(tmp_path)
    (run / file).write_text("not JSON")
    assert doctor.inspect_run(tmp_path, run)["log_error"] == "husky_log_invalid_json"


@pytest.mark.parametrize("record", [[], {"payload": []}, {"payload": None}])
def test_malformed_log_record_is_not_silently_ignored(tmp_path, record):
    run = _run(tmp_path)
    (run / "events.jsonl").write_text(json.dumps(record) + "\n")
    assert doctor.inspect_run(tmp_path, run)["log_error"] == "husky_log_invalid_record"


@pytest.mark.parametrize("summary", [[], {"status": "unknown"}, {"status": None}])
def test_malformed_summary_is_not_silently_ignored(tmp_path, summary):
    run = _run(tmp_path)
    (run / "summary.json").write_text(json.dumps(summary))
    assert doctor.inspect_run(tmp_path, run)["log_error"] in ("husky_log_invalid_summary", "husky_log_invalid_status")


def test_missing_log_file_does_not_mask_existing_failure(tmp_path):
    run = _run(tmp_path, summary={"status": "failed", "error": "task_alignment_approved_proposal_missing"})
    (run / "events.jsonl").unlink()
    report = doctor.inspect_run(tmp_path, run)
    assert report["error"] == "task_alignment_approved_proposal_missing"
    assert report["log_error"] == "FileNotFoundError"


def test_log_symlink_outside_project_is_not_read(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    run = _run(project)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"status": "failed", "error": "private"}))
    (run / "summary.json").unlink()
    make_symlink(run / "summary.json", outside)
    assert doctor.inspect_run(project, run) == {"run": run.name, "log_error": "log_outside_project"}


def test_running_run_is_not_reported_as_success(tmp_path):
    run = _run(tmp_path, summary={"status": "running"})
    assert doctor.inspect_run(tmp_path, run)["error"] == "chat_run_incomplete"
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    assert response.exit_code == 1


def test_no_runs_cli_returns_failure_and_keeps_diagnostic_runlog(tmp_path):
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    assert response.exit_code == 1
    assert json.loads(response.output) == {"runs": []}
    summaries = list((tmp_path / ".doggies/logs/husky").glob("*-doctor/summary.json"))
    assert len(summaries) == 1
    assert json.loads(summaries[0].read_text())["run_count"] == 0


def test_run_suffixes_are_included_and_sorted_numerically(tmp_path, capsys):
    root = tmp_path / ".doggies/logs/husky"
    root.mkdir(parents=True)
    for suffix in ("", "-2", "-10"):
        run = root / f"20261006-150000-chat{suffix}"
        run.mkdir()
        (run / "events.jsonl").write_text("{}\n")
        (run / "summary.json").write_text('{"status":"completed"}')
    assert doctor.run_doctor(str(tmp_path), limit=2, json_output=True) == 0
    reports = json.loads(capsys.readouterr().out)["runs"]
    assert [report["run"] for report in reports] == ["20261006-150000-chat-10", "20261006-150000-chat-2"]


def test_chat_run_names_do_not_swallow_screen_or_cleanup_runs_and_old_runs_are_skipped(tmp_path, capsys):
    """#3461: ``-chat`` は ``-chat-interactive``・``-chat-cleanup`` に前方一致しない。改名前の run は読まない。"""
    root = tmp_path / ".doggies/logs/husky"
    names = ("20261006-150000-chat", "20261006-150001-chat-interactive", "20261006-150002-chat-cleanup")
    for name in (*names, "20261006-150003-" + "session"):
        run = root / name
        run.mkdir(parents=True)
        (run / "events.jsonl").write_text("{}\n")
        (run / "summary.json").write_text('{"status":"running"}')
    assert doctor._CHAT_RUN.fullmatch(names[0])
    assert not any(doctor._CHAT_RUN.fullmatch(name) for name in names[1:])
    doctor.run_doctor(str(tmp_path), limit=10, json_output=True)
    reports = {report["run"]: report for report in json.loads(capsys.readouterr().out)["runs"]}
    assert set(reports) == set(names)
    assert reports[names[0]]["error"] == "chat_run_incomplete"
    assert reports[names[1]]["error"] == reports[names[2]]["error"] == "run_incomplete"


def test_summary_names_authority_failure_instead_of_only_exception_class(tmp_path):
    run = _run(
        tmp_path,
        summary={"status": "failed", "error_type": "ConversationStateError", "error_message": "session_owner_mismatch"},
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["error"] == "session_owner_mismatch"
    assert report["error_type"] == "ConversationStateError"


def test_answer_turn_correlation_is_counted_without_task_details(tmp_path):
    """#2463: 読み飛ばした通知ターンと replay 欠落を、task の中身を出さずに回数だけ示す。"""
    skipped = {"tasks": [{"task_id": "bn1", "status": "stopped"}], "num_turns": 0, "cost_usd": 0.0}
    run = _run(
        tmp_path,
        events=[("notification_turn_skipped", skipped), ("prompt_replay_missing", {"num_turns": 2})],
    )
    assert doctor.inspect_run(tmp_path, run) == {
        "run": run.name,
        "status": "completed",
        "notification_turns_skipped": 1,
        "prompt_replays_missing": 1,
    }


def _metrics_run(project, *, turns, cost, limit_name=None, max_turns=200):
    events = [
        ("execution_limits", {"max_turns": max_turns, "max_cost_usd": 20.0}),
        ("turn_metrics", {"num_turns": turns, "cost_usd": cost}),
    ]
    if limit_name is not None:
        events.append(("turn_execution_stopped", {"reason": "budget_exhausted", "limit_name": limit_name}))
    return _run(project, events=events)


@pytest.mark.parametrize(
    "diagnostic",
    [
        {"reason": "accepted"},
        {"reason": "invalid_output", "validation_keyword": "maxLength"},
        {"reason": "timed_out"},
        {"reason": "backend_error", "error_type": "RuntimeError"},
    ],
)
def test_title_diagnostic_exposes_decision_without_private_values(tmp_path, diagnostic):
    run = _run(
        tmp_path, events=[("resource", {"component": "chat_title", **diagnostic, "title": "機密", "prompt": "機密"})]
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["chat_title"] == [diagnostic]
    assert report["status"] == "completed"
    assert "機密" not in json.dumps(report, ensure_ascii=False)


def _context_run(project, *, chat_key, tokens=None, percentage=None, compactions=0):
    events = [("resource", {"component": "chat_dispatch", "session_key": chat_key})]
    if tokens is not None:
        events.append(
            (
                "context_usage",
                {
                    "available": True,
                    "total_tokens": tokens,
                    "max_tokens": 967000,
                    "raw_max_tokens": 1000000,
                    "percentage": percentage,
                    "model": "claude-opus-5-5",
                    "auto_compact_enabled": True,
                    "auto_compact_threshold": 967000,
                    "dropped_fields": ["categories"],
                },
            )
        )
    else:
        events.append(("context_usage", {"available": False, "cause": "TimeoutError"}))
    for _ in range(compactions):
        events.append(
            ("context_compacted", {"trigger": "auto", "pre_tokens": 180000, "post_tokens": 12000, "dropped_fields": []})
        )
    return _run(project, events=events)


def test_inspect_run_reports_context_usage_and_compactions_without_private_content(tmp_path):
    """#2667 AC-3: run ごとの文脈量と圧縮の発生が数値と名前だけで出る。"""
    run = _context_run(tmp_path, chat_key="private-owner", tokens=72000, percentage=7.4, compactions=1)

    report = doctor.inspect_run(tmp_path, run)

    assert report["context_usage"] == {
        "available": True,
        "total_tokens": 72000,
        "max_tokens": 967000,
        "raw_max_tokens": 1000000,
        "percentage": 7.4,
        "auto_compact_threshold": 967000,
        "model": "claude-opus-5-5",
        "auto_compact_enabled": True,
        "dropped_fields": ["categories"],
    }
    assert report["context_compactions"] == [{"trigger": "auto", "pre_tokens": 180000, "post_tokens": 12000}]
    assert "private-owner" not in json.dumps(report)


def test_inspect_run_reports_codex_compaction_like_claude(tmp_path):
    """#168 AC-6: Codex backend が残す ``context_compacted`` も同じ形で ``context_compactions`` に出る。"""
    codex_compaction = {
        "trigger": "auto",
        "pre_tokens": 355000,
        "post_tokens": 36500,
        "duration_ms": 118000,
        "missing_fields": [],
    }
    run = _run(tmp_path, events=[("context_compacted", codex_compaction)])

    report = doctor.inspect_run(tmp_path, run)

    assert report["context_compactions"] == [
        {"trigger": "auto", "pre_tokens": 355000, "post_tokens": 36500, "duration_ms": 118000}
    ]


def test_inspect_run_names_unavailable_context_usage(tmp_path):
    run = _context_run(tmp_path, chat_key="sk")

    report = doctor.inspect_run(tmp_path, run)

    assert report["context_usage"] == {"available": False, "cause": "TimeoutError"}
    assert "context_compactions" not in report


def test_interactive_lifecycle_links_child_without_leaking_content(tmp_path):
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        for event, payload in (
            ("chat_spawned", {"pid": 123, "argv": ["private-project"], "chat_key_present": True}),
            ("chat_ready", {"resumed": True, "seconds": 0.9}),
            ("close_requested", {"via": "exit_command"}),
            ("chat_killed", {"method": "killpg", "result": "sent", "reason": "close_timeout"}),
            (
                "chat_exited",
                {
                    "exit_code": -9,
                    "child_runlog_dir": "/private-project/20261023-120000-chat",
                    "stderr_tail": "private-stderr",
                    "unparsed_lines": 2,
                },
            ),
            ("close_waited", {"seconds": 30.1}),
            ("stdin_write_failed", {"message_type": "stop", "error_type": "BrokenPipeError"}),
            ("turn_stop_requested", {"phase": "old_host"}),
            ("recovery_decided", {"result": "fresh"}),
        ):
            event_payload: dict = payload
            log.event_sync(event, stage="chat-interactive", **event_payload)
    report = doctor.inspect_run(tmp_path, log.dir)
    assert "user_stop" not in report
    steps = report["interactive"]
    assert len(steps) == 7
    assert steps[4]["exit_code"] == -9
    assert steps[4]["child_runlog_dir"] == "20261023-120000-chat"
    assert steps[5]["seconds"] == 30.1
    assert "private-" not in json.dumps(report)


def test_chat_turn_observations_do_not_sum_provider_cumulative_cost(tmp_path, capsys):
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        log.event_sync("cli_version", stage="chat", cost_scope="session_cumulative")
        for number, cost in ((1, 2.0), (2, 3.0)):
            key = "tk1-" + str(number) * 32
            log.event_sync("turn_started", stage="chat-host", turn_key=key)
            log.event_sync("turn_metrics", stage="chat", cost_usd=cost, num_turns=number)
            log.event_sync("turn_completed", stage="chat-host", turn_key=key, history_persisted=True)
        log.event_sync("resource", stage="chat", reason="chat_turn_write_failed", turn_key=key, error_type="OSError")
    assert doctor.run_doctor(str(tmp_path), json_output=True) == 0
    report = json.loads(capsys.readouterr().out)
    observations = report["runs"][0]["turn_observations"]
    assert [(o["turn_key"], o["cost_usd"]) for o in observations] == [
        ("tk1-" + "1" * 32, 2.0),
        ("tk1-" + "2" * 32, 3.0),
    ]
    assert all(o["cost_scope"] == "session_cumulative" for o in observations)
    assert "turn_distribution" not in report
    assert report["runs"][0]["chat_records"][0]["reason"] == "chat_turn_write_failed"


def test_desktop_links_collision_suffixed_chat_run(tmp_path):
    import re

    line = f"state job_id=ignored runlog={tmp_path}/.doggies/logs/husky/20261023-120000-chat-2 connection=ready"
    match = re.fullmatch(r"(state) (.*)", line)
    assert match is not None
    assert doctor._desktop_chat_step(tmp_path, match)["runlog"] == "20261023-120000-chat-2"


def test_desktop_chat_diagnostics_reads_current_conversation_log(tmp_path):
    project = tmp_path / "project"
    other = tmp_path / "other"
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "doggies-desktop.log").write_text(
        "\n".join(
            [
                f"conversation stdin dog=husky job_id={project}:abc command=prompt ok=true secret=private",
                f"conversation killed dog=husky job_id={project}:abc reason=stdin_failed result=ok",
                f"conversation exited dog=husky job_id={project}:abc status=exit status: 1",
                f"conversation stdin dog=doberman job_id={project}:abc command=prompt ok=true",
                f"conversation stdin dog=husky job_id={other}:abc command=prompt ok=true",
                f"conversation stderr dog=husky job_id={project}:abc raw=private",
            ]
        ),
        encoding="utf-8",
    )
    steps = doctor._desktop_chat_diagnostics(project, logs)
    assert [step["event"] for step in steps] == ["stdin", "killed", "exited"]
    assert steps[0]["command"] == "prompt"
    assert steps[1]["reason"] == "stdin_failed"
    assert "private" not in json.dumps(steps)


def test_chat_preflight_and_journal_timings_are_readable(tmp_path):
    """#2915 AC-7: 会話の前後でどこに何秒かかったかを、名前と数だけで読める。"""
    key = "tk1-" + "1" * 32
    records = [
        {"stage": "chat-host", "event": "chat_opened", "payload": {"session_key": "sk", "resumed": False}},
        {
            "stage": "chat-host",
            "event": "preflight_checked",
            "payload": {"check": "deck", "seconds": 0.012, "warnings": ["pptxgenjs", "bad key with spaces", 3]},
        },
        {
            "stage": "chat-host",
            "event": "preflight_checked",
            "payload": {"check": "auth", "seconds": 0.001, "warnings": []},
        },
        {"stage": "chat-host", "event": "preflight_completed", "payload": {"seconds": 0.02}},
        {
            "stage": "chat-host",
            "event": "turn_completed",
            "payload": {"turn_key": key, "journal_seconds": 0.004, "text": "private-answer"},
        },
    ]
    steps = doctor._inspect_chat(records)

    assert steps[1] == {"event": "preflight_checked", "check": "deck", "seconds": 0.012, "warnings": ["pptxgenjs"]}
    assert steps[2]["warnings"] == []
    assert steps[3] == {"event": "preflight_completed", "seconds": 0.02}
    assert steps[4]["journal_seconds"] == 0.004
    assert "private-" not in json.dumps(steps)


def test_inspect_run_reports_provider_retries_with_time_count_and_cause(tmp_path):
    """#3103 AC-13: 再試行の時刻・回数・原因の分類だけを報告する。"""
    run = _run(
        tmp_path,
        events=[
            (
                "turn_retrying",
                {
                    "cause": "no_response",
                    "provider_cause": "unknown",
                    "attempt": 2,
                    "max_attempts": 10,
                    "waited_ms": 180000,
                },
            ),
            ("turn_retrying", {"cause": "connection", "attempt": "x", "dropped_fields": ["attempt"]}),
        ],
    )

    retries = doctor.inspect_run(tmp_path, run)["retries"]

    assert [{k: v for k, v in r.items() if k != "ts"} for r in retries] == [
        {"cause": "no_response", "provider_cause": "unknown", "attempt": 2, "max_attempts": 10, "waited_ms": 180000},
        {"cause": "connection"},
    ]
    assert all(isinstance(r["ts"], str) and r["ts"] for r in retries)


def test_doctor_reports_removed_and_kept_conversation_tmp(tmp_path, monkeypatch):
    """#3364 AC-4: host の片付けの run（``chat-cleanup``）から、消した・消さなかった（理由）を読める。"""
    from doggies.commands.husky import journal, chat_delete

    conversation = tmp_path / "conversation"

    def conversation_tmp(_conversation_id):
        conversation.mkdir(exist_ok=True)
        return conversation

    monkeypatch.setattr(chat_delete.confinement, "conversation_session_tmp", conversation_tmp)
    project = tmp_path / "project"
    project.mkdir()
    removed, kept = journal.new_chat_key(), journal.new_chat_key()
    chat_delete.release_conversation_tmp(project, removed, "claude")  # 依頼を送っていない会話は消す
    journal.write_chat_record(
        project, chat_key=kept, session_id="00000000-0000-4000-8000-000000000000", title=None, backend="claude"
    )
    chat_delete.release_conversation_tmp(project, kept, "claude")  # 保存が無いので消さない

    response = CliRunner().invoke(cli, ["doctor", "husky", str(project), "--json"])
    assert response.exit_code == 0, response.output
    found = [step for run in json.loads(response.output)["runs"] for step in run.get("chat_records", [])]
    assert sorted((step["chat_key"], step["reason"], step.get("failure_reason")) for step in found) == sorted(
        [
            (removed, "conversation_tmp_removed", None),
            (kept, "conversation_tmp_kept", "resume_snapshot_missing"),
        ]
    )


def test_memory_mcp_shows_whether_the_last_turn_reached_the_memory_tool(tmp_path):
    """#3682: Codex の共有メモリの道具に接続できたかを、最後の turn の値で示す。原文の tools_error は写さない。"""
    failed = {"state": "failed", "reason": "program_not_found", "tools_error": "spawn error"}
    run = _run(
        tmp_path,
        events=[
            ("codex_memory_mcp_status", {**failed, "state": "connected", "reason": "ready"}),
            ("codex_memory_mcp_status", failed),
        ],
    )
    assert doctor.inspect_run(tmp_path, run)["memory_mcp"] == {"state": "failed", "reason": "program_not_found"}


def _mention_run(project, kind, *events, failed=False):
    with RunLog(cwd=project, dog="husky", run_kind=f"mention-{kind}") as log:
        for event, payload in events:
            log.event_sync(event, stage="mention-answer", **payload)
        if failed:
            log.mark_failed("mention_answer_failed")
        return log.dir


def test_mention_answers_are_explained_by_name_and_number(tmp_path):
    """#177: 答えを作れなかった理由・断った道具・出し直しを、本文なしで返す。"""
    run = _mention_run(
        tmp_path,
        "answer",
        ("mention_answer_rejected", {"step": "answer", "reason": "url"}),
        (
            "backend_failure",
            {"provider": "claude", "reason": "unexpected_tools", "unexpected": ["mcp__slack__post"], "missing": []},
        ),
        (
            "mention_answer",
            {
                "mention": "ca0d",
                "outcome": "failed",
                "reason": "unexpected_tools",
                "attempts": 2,
                "tool_calls": 3,
                "tool_refused": {"not_allowed": 1},
                "elapsed_ms": 900,
                "note": "本文",
            },
        ),
        failed=True,
    )
    assert doctor.inspect_run(tmp_path, run)["mentions"] == [
        {"event": "mention_answer_rejected", "step": "answer", "reason": "url"},
        {
            "event": "backend_failure",
            "reason": "unexpected_tools",
            "unexpected": ["mcp__slack__post"],
            "missing": [],
            "next": doctor._MENTION_NEXT["unexpected_tools"],
        },
        {
            "event": "mention_answer",
            "mention": "ca0d",
            "outcome": "failed",
            "reason": "unexpected_tools",
            "attempts": 2,
            "tool_calls": 3,
            "tool_refused": {"not_allowed": 1},
            "elapsed_ms": 900,
            "next": doctor._MENTION_NEXT["unexpected_tools"],
        },
    ]


def test_quiet_mention_checks_do_not_push_out_other_runs(tmp_path):
    """#177: 拾う物が無かった回は並べない（1 分ごとに呼ばれても、ほかの run が見えるように）。失敗した回は並べる。"""
    quiet = ("mention_answer_input", {"connector": "slack", "status": "ready", "found": 0, "taken": 0, "skipped": {}})
    missing = ("mention_answer_input", {"connector": "slack", "status": "no_user_id"})
    _mention_run(tmp_path, "input", quiet)
    latest = _mention_run(
        tmp_path, "input", ("mention_answer_input", {**quiet[1], "skipped": {"gave_up": 1, "answer_unreadable": 2}})
    )
    failed = _mention_run(tmp_path, "input", missing, failed=True)
    answered = _mention_run(tmp_path, "answer", ("mention_answer", {"outcome": "draft", "attempts": 1}))
    response = CliRunner().invoke(cli, ["doctor", "husky", str(tmp_path), "--json"])
    runs = {run["run"]: run for run in json.loads(response.output)["runs"]}
    assert set(runs) == {latest.name, failed.name, answered.name}
    # 何も拾わなかった理由が読めるように、最新の 1 回は並べる
    assert runs[latest.name]["mentions"][0]["skipped"] == {"gave_up": 1, "answer_unreadable": 2}
    assert runs[failed.name]["mentions"][0]["status"] == "no_user_id"


def test_desktop_mention_diagnostics_counts_quiet_checks_and_keeps_the_rest(tmp_path):
    def line(minute, outcome):
        fields = {"code": 0, "event": "husky_mentions", "mention_action": "checked", "mention_outcome": outcome}
        return f"[2026-12-13][12:0{minute}:00][INFO] desktop_lifecycle {json.dumps(fields, separators=(',', ':'))}\n"

    text = line(1, "quiet") + line(2, "quiet") + line(3, "blocked") + "unrelated\n"
    (tmp_path / "doggies-desktop.log").write_text(text, encoding="utf-8")
    found = doctor._desktop_mention_diagnostics(tmp_path)
    assert found["quiet_checks"] == 2 and "12:02" in found["last_quiet"]
    (step,) = found["steps"]
    assert step["mention_outcome"] == "blocked" and "もう一度試す" in step["next"]
    assert "unusable" not in found
    broken = line(4, "quiet").replace('"code":0', '"unusable_count":2')
    (tmp_path / "doggies-desktop.log").write_text(text + broken, encoding="utf-8")
    unusable = doctor._desktop_mention_diagnostics(tmp_path)["unusable"]
    assert unusable["count"] == 2 and "answer-mentions" in unusable["next"]
    (tmp_path / "doggies-desktop.log").write_text(text + broken + line(5, "quiet"), encoding="utf-8")
    assert "12:04" in doctor._desktop_mention_diagnostics(tmp_path)["unusable"]["at"]
    assert doctor._desktop_mention_diagnostics(tmp_path / "none") == {}
