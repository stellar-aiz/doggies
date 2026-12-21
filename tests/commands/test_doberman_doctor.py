"""doctor doberman: reframe などの RunLog を本文なしで診断する（#2590）。"""

from __future__ import annotations

import json

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import doctor
from doggies.services.runlog import RunLog

_SECRET = "機密の依頼と応答の本文"


def _run(project, kind, *, events=(), summary=None, fail=False):
    log = RunLog(cwd=project, dog="doberman", run_kind=kind)
    try:
        with log:
            for event, payload in events:
                log.event_sync(event, stage=kind, **payload)
            if fail:
                raise SystemExit(1)
    except SystemExit:
        pass
    run = log.dir
    if summary is not None:
        document = json.loads((run / "summary.json").read_text())
        (run / "summary.json").write_text(json.dumps({**document, **summary}))
    return run


def _doctor(project, *args):
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json", *args])
    return response.exit_code, json.loads(response.output)["runs"]


def test_completed_reframe_shows_changes_and_memory_paths_without_bodies(tmp_path):
    """AC-1"""
    run = _run(
        tmp_path,
        "reframe",
        events=[
            ("memory_operation", {"command": "view", "path": "decisions.md", "ok": True, "text": _SECRET}),
            ("memory_operation", {"command": "str_replace", "path": "people/a.md", "ok": True, "changed": True}),
            ("assistant_text", {"text": _SECRET}),
            ("key_context_changed", {"changed": True}),
        ],
    )
    code, runs = _doctor(tmp_path)
    assert code == 0
    assert runs == [
        {
            "run": run.name,
            "run_kind": "reframe",
            "started_at": runs[0]["started_at"],
            "result": "completed",
            "key_context_changed": True,
            "memory_operations": [
                {"command": "view", "path": "decisions.md", "ok": True},
                {"command": "str_replace", "path": "people/a.md", "ok": True},
            ],
            "failures": [],
        }
    ]
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)


def test_memory_search_diagnostics_show_extent_without_query_or_snippet(tmp_path):
    _run(
        tmp_path,
        "reframe",
        events=[
            (
                "memory_operation",
                {
                    "command": "search",
                    "ok": True,
                    "scanned_count": 100,
                    "scanned_bytes": 30520,
                    "matched_count": 30,
                    "returned_count": 20,
                    "returned_bytes": 4096,
                    "omitted_count": 10,
                    "invalid_metadata_count": 1,
                    "invalid_metadata_reasons": {"invalid_yaml": 1, _SECRET: 9},
                    "scan_complete": True,
                    "elapsed_ms": 12.5,
                    "query": _SECRET,
                    "description": _SECRET,
                    "snippet": _SECRET,
                },
            )
        ],
    )
    code, runs = _doctor(tmp_path)
    assert code == 0
    operation = runs[0]["memory_operations"][0]
    assert operation["scanned_count"] == 100 and operation["omitted_count"] == 10
    assert operation["scanned_bytes"] == 30520
    assert operation["invalid_metadata_count"] == 1 and operation["scan_complete"] is True
    assert operation["invalid_metadata_reasons"] == {"invalid_yaml": 1}
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)


def test_turn_error_result_is_error_with_name_and_nonzero_exit(tmp_path):
    """AC-2 / AC-10"""
    _run(
        tmp_path,
        "reframe",
        events=[("turn_error_result", {"subtype": "error_max_turns", "result": _SECRET})],
        fail=True,
    )
    code, runs = _doctor(tmp_path)
    assert code == 1
    report = runs[0]
    assert report["result"] == "error"
    assert report["error_type"] == "SystemExit"
    assert {"event": "turn_error_result", "subtype": "error_max_turns"} in report["events"]
    assert {"event": "run_failed", "kind": "SystemExit"} in report["events"]
    assert "turn_error_result" in report["failures"]
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)


def test_running_or_missing_summary_is_interrupted_with_evidence(tmp_path):
    """AC-3"""
    running = _run(tmp_path, "reframe", summary={"status": "running"})
    missing = _run(tmp_path, "reframe")
    (missing / "summary.json").unlink()
    assert doctor.inspect_run(tmp_path, running)["evidence"] == "summary_status_running"
    report = doctor.inspect_run(tmp_path, missing)
    assert report["result"] == "interrupted"
    assert report["failures"] == ["summary_missing"]


def test_no_runlog_reports_empty_and_fails(tmp_path):
    """AC-5"""
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path)])
    assert response.exit_code == 1
    assert "ドーベルマンの実行記録がありません。" in response.output


def test_limit_shows_latest_only_and_doctor_leaves_runlog(tmp_path):
    """AC-6 / AC-7"""
    older = _run(tmp_path, "chat", events=[("key_context_changed", {"changed": True})])
    older.rename(older.with_name("20000101-000000-chat"))
    latest = _run(tmp_path, "reframe", events=[("key_context_changed", {"changed": False})])
    code, runs = _doctor(tmp_path, "-n", "1")
    assert code == 0
    assert [run["run"] for run in runs] == [latest.name]
    summary = json.loads(next((tmp_path / ".doggies/logs/doberman").glob("*-doctor/summary.json")).read_text())
    assert summary | {"check_type": "doberman_run", "run_count": 1, "error_count": 0} == summary
    # doctor 自身の run は次の診断の対象にならない。
    assert [run["run_kind"] for run in _doctor(tmp_path)[1]] == ["reframe", "chat"]


def test_failed_memory_operation_counts_as_failure_on_completed_run(tmp_path):
    """AC-9"""
    _run(
        tmp_path,
        "reframe",
        events=[("memory_operation", {"command": "create", "path": "a.md", "ok": False, "reason": "version_conflict"})],
    )
    code, runs = _doctor(tmp_path)
    assert code == 1
    assert runs[0]["result"] == "completed"
    assert runs[0]["failures"] == ["memory_operation_failed:version_conflict"]


def test_journal_outcome_is_shown_per_run(tmp_path):
    """#2591 AC-9: 会話記録の成否が run ごとに出る。"""
    _run(tmp_path, "reframe", events=[("journal_written", {"file": "20261020-100000-reframe.md"})])
    _run(tmp_path, "reframe", events=[("journal_write_failed", {"reason": "PermissionError"})])
    code, runs = _doctor(tmp_path)
    assert code == 1
    by_kind = [(r["run_kind"], r["events"], r["failures"]) for r in runs]
    assert (
        "reframe",
        [{"event": "journal_write_failed", "reason": "PermissionError"}],
        ["journal_write_failed"],
    ) in by_kind
    assert ("reframe", [{"event": "journal_written", "file": "20261020-100000-reframe.md"}], []) in by_kind


def test_response_stream_diagnostics_distinguish_auxiliary_and_failure_without_body(tmp_path):
    _run(
        tmp_path,
        "reframe",
        events=[
            ("minutes_digest_completed", {"bundle": 0, "output_bytes": 12, "elapsed_ms": 5}),
            ("response_started", {"response_id": "prompt-1", "seq": 0}),
            (
                "response_text_delta",
                {"response_id": "prompt-1", "seq": 1, "message_id": "message-1", "block_index": 0, "text": _SECRET},
            ),
            (
                "response_text_done",
                {
                    "response_id": "prompt-1",
                    "seq": 2,
                    "message_id": "message-1",
                    "block_index": 0,
                    "text": _SECRET,
                    "chars": len(_SECRET),
                },
            ),
            (
                "response_finished",
                {
                    "response_id": "prompt-1",
                    "seq": 3,
                    "outcome": "failed",
                    "reason": "connection_interrupted",
                    "text": _SECRET,
                    "final_message_id": "message-1",
                },
            ),
        ],
    )
    _, runs = _doctor(tmp_path)
    report = runs[0]
    assert _SECRET not in json.dumps(report, ensure_ascii=False)
    assert report["events"][0]["event"] == "minutes_digest_completed"
    assert report["events"][-1]["outcome"] == "failed"
    assert report["events"][-1]["response_id"] == "prompt-1"
    assert report["failures"] == ["response_failed:connection_interrupted"]


def test_doctor_tells_user_memory_edits_from_dog_edits(tmp_path):
    """[LOGIC] #3079 AC-11"""
    _run(
        tmp_path,
        "reframe",
        events=[
            ("memory_operation", {"command": "write", "path": "a.md", "ok": True, "origin": "desktop"}),
            ("memory_operation", {"command": "delete", "path": "b.md", "ok": True, "origin": "desktop"}),
            ("memory_operation", {"command": "write", "path": "c.md", "ok": True, "origin": _SECRET}),
            ("memory_operation", {"command": "write", "path": "d.md", "ok": True}),
        ],
    )
    code, runs = _doctor(tmp_path)
    assert code == 0
    assert [operation.get("origin") for operation in runs[0]["memory_operations"]] == ["desktop", "desktop", None, None]
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)


def test_provider_retry_is_shown_with_count_and_cause_without_failing(tmp_path):
    """#3103: 共通 backend の ``turn_retrying`` は Doberman の run にも出る。

    数と原因の分類だけを写し、失敗に数えない。
    """
    run = _run(
        tmp_path,
        "session",
        events=[
            ("turn_retrying", {"cause": "connection", "provider_cause": "responseStreamDisconnected", "attempt": 2})
        ],
    )

    report = doctor.inspect_run(tmp_path, run)

    assert {
        "event": "turn_retrying",
        "cause": "connection",
        "provider_cause": "responseStreamDisconnected",
        "attempt": 2,
    } in report["events"]
    assert not report.get("failures")


def test_backend_connect_failure_is_shown_with_cause_without_stderr_body(tmp_path):
    """#3259: 共通 backend の ``backend_failure`` を、理由・段階・例外の型・時間・終了コード・同時の接続数で読む。

    子の stderr の末尾は RunLog に留め、doctor には「残っている」ことだけを出す。失敗に数える。
    """
    run = _run(
        tmp_path,
        "patrol",
        events=[
            (
                "backend_failure",
                {
                    "provider": "codex",
                    "reason": "connect_failed",
                    "phase": "connect",
                    "error_type": "TransportClosedError",
                    "elapsed_ms": 812,
                    "exit_code": 3,
                    "concurrent_connects": 6,
                    "stderr_tail": "ERROR database is locked",
                },
            )
        ],
    )

    report = doctor.inspect_run(tmp_path, run)

    assert {
        "event": "backend_failure",
        "provider": "codex",
        "reason": "connect_failed",
        "phase": "connect",
        "error_type": "TransportClosedError",
        "elapsed_ms": 812,
        "exit_code": 3,
        "concurrent_connects": 6,
        "stderr_tail_recorded": True,
    } in report["events"]
    assert "backend_failure" in report["failures"]
    assert "database is locked" not in json.dumps(report)


def test_sniff_shows_counts_to_tidy_and_failure_to_count(tmp_path):
    """#3208・#3399: sniff の未整備の件数は失敗に数えず、数えられなかった対象は理由の名前つきで失敗に数える。"""
    counts = {"target": "minutes", "incomplete": 3, "complete": 1, "unsupported": 0, "index": "stale", "movable": 2}
    events = [("minutes_status", {"new": 0, "revised": 0}), ("minutes_sniffed", counts)]
    counted = _run(tmp_path, "sniff", events=events)
    report = doctor.inspect_run(tmp_path, counted)
    assert (report["run_kind"], report["run_kind_evidence"]) == ("sniff", "sniff_events")
    assert {"event": "minutes_sniffed", **counts} in report["events"]
    assert not report["failures"]

    failed = _run(tmp_path, "sniff", events=[("work_sniff_failed", {"target": "work", "reason": "PermissionError"})])
    report = doctor.inspect_run(tmp_path, failed)
    assert {"event": "work_sniff_failed", "target": "work", "reason": "PermissionError"} in report["events"]
    assert report["failures"] == ["work_sniff_failed"]


def test_minutes_bury_and_data_events_show_paths_from_the_project(tmp_path):
    """#3257 AC-4・AC-5: 議事録の移動の元と先、データの場所が project からの相対パスで読める。"""
    move = {"kind": "file", "from": "20261014_定例.md", "to": "2025/202510/20261014_定例.md"}
    run = _run(
        tmp_path,
        "patrol",
        events=[
            ("minutes_buried", move | {"with": ["20261014_定例.pdf"], "to_year": "2025", "to_month": "202510"}),
            ("minutes_bury_kept", {"path": "202611/メモ.md", "reason": "date_mismatch"}),
            ("data_tagged", {"file": "A社/売上.xlsx", "reason": None, "asked": ["kind"], "inherited": []}),
            ("data_tagged", {"file": "B社/売上.xlsx", "reason": None, "asked": ["kind"], "inherited": []}),
            ("data_tag_examined", {"file": "写真/", "outcome": "new", "bytes": 10}),
            ("data_folder_tagged", {"folder": "新/", "outcome": "written", "listing": "lines", "rows_new": 1}),
            ("data_tag_gone", {"files": ["旧/売上.xlsx", "../外.txt"]}),
        ],
    )
    events = doctor.inspect_run(tmp_path, run)["events"]
    buried = next(e for e in events if e["event"] == "minutes_buried")
    assert buried["from"] == "1_Communication/Minutes/20261014_定例.md"
    assert buried["to"] == "1_Communication/Minutes/2025/202510/20261014_定例.md"
    assert buried["with"] == ["20261014_定例.pdf"]
    assert {
        "event": "minutes_bury_kept",
        "reason": "date_mismatch",
        "path": "1_Communication/Minutes/202611/メモ.md",
    } in events
    assert [e["file"] for e in events if e["event"] == "data_tagged"] == [
        "2_Data/A社/売上.xlsx",
        "2_Data/B社/売上.xlsx",
    ]
    assert next(e for e in events if e["event"] == "data_tag_examined")["file"] == "2_Data/写真/"
    tagged = next(e for e in events if e["event"] == "data_folder_tagged")
    assert tagged == {"event": "data_folder_tagged", "folder": "2_Data/新/", "outcome": "written", "listing": "lines",
                      "rows_new": 1}  # fmt: skip
    assert next(e for e in events if e["event"] == "data_tag_gone")["files"] == ["2_Data/旧/売上.xlsx"]  # .. は写さない


def test_runs_before_issue78_with_old_per_file_tags_are_still_read(tmp_path):
    """#78 AC-8: 以前のファイルごとのタグを使った版のログ（source が legacy・rows_reused・reused）も読める。"""
    run = _run(
        tmp_path,
        "patrol",
        events=[
            ("data_tag_reused", {"file": "A社/売上.xlsx", "source": "legacy"}),
            ("data_folder_tagged", {"folder": "A社/", "outcome": "written", "listing": "lines", "rows_reused": 2}),
            ("data_tag_settled", {"budget": None, "halted": None, "written": 1, "reused": 2}),
        ],
    )
    events = doctor.inspect_run(tmp_path, run)["events"]
    assert {"event": "data_tag_reused", "source": "legacy", "file": "2_Data/A社/売上.xlsx"} in events
    assert next(e for e in events if e["event"] == "data_folder_tagged")["rows_reused"] == 2
    assert next(e for e in events if e["event"] == "data_tag_settled")["reused"] == 2


def test_stopped_patrol_is_interrupted_with_target_and_last_event(tmp_path):
    """#3257 AC-9: プロセスごと止めた patrol は、途中で止められたと分かり、何の実行かも読める。"""
    started = {"target": "work", "role": "child", "mode": "apply", "limit": 20, "backend": "claude", "bury_run": None}
    run = _run(
        tmp_path,
        "patrol",
        events=[("patrol_started", started), ("work_tag_started", {"file": "20261101_調査", "input_bytes": 10})],
        summary={"status": "running"},
    )
    report = doctor.inspect_run(tmp_path, run)
    assert report["result"] == "interrupted" and report["evidence"] == "summary_status_running"
    assert report["last_event"] == "work_tag_started"
    assert {"event": "patrol_started", "target": "work", "role": "child", "mode": "apply", "backend": "claude",
            "limit": 20} in report["events"]  # fmt: skip
    # 始まってすぐに止めた実行（summary.json も無い）も、途中で止められた実行として出る
    empty = _run(tmp_path, "patrol")
    (empty / "summary.json").unlink()
    (empty / "events.jsonl").unlink(missing_ok=True)
    report = doctor.inspect_run(tmp_path, empty)
    assert (report["result"], report["failures"], report["run_kind"]) == ("interrupted", ["summary_missing"], "patrol")
    assert "last_event" not in report


def test_patrol_records_what_it_was_at_the_start(tmp_path):
    """#3257: patrol は RunLog の最初に、対象と ``mode`` を残す（Issue #336 から ``apply`` だけ）。"""
    response = CliRunner().invoke(
        cli, ["doberman", "patrol", str(tmp_path), "--target", "work", "--limit", "0", "--json"]
    )
    assert response.exit_code == 0
    (run,) = (tmp_path / ".doggies/logs/doberman").glob("*-patrol*")
    first = json.loads((run / "events.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert first["event"] == "patrol_started"
    assert first["payload"] | {"target": "work", "role": "host", "mode": "apply"} == first["payload"]


def test_patrol_run_made_before_the_rename_is_read_as_patrol_with_the_new_event_name(tmp_path):
    """#3399 AC-12: 改名前の run_kind ``sniff`` と ``sniff_started`` が、``patrol`` と ``patrol_started`` で読める。"""
    started = {"target": "work", "role": "host", "mode": "apply", "limit": 20, "backend": "claude", "bury_run": None}
    _run(tmp_path, "sniff", events=[("sniff_started", started)], summary={"status": "running"})
    _, (item,) = _doctor(tmp_path)
    assert item["run_kind"] == "patrol"
    assert [e["event"] for e in item["events"]] == ["patrol_started"]
    assert item["events"][0]["target"] == "work"


def _renamed(run, old: str):
    """改名前の版が作った実行フォルダの名前にする（中身はそのまま）。"""
    match = doctor._RUN.fullmatch(run.name)
    assert match is not None
    kind = match[2]
    renamed = run.with_name(run.name.replace(f"-{kind}", f"-{old}", 1))
    assert renamed != run
    run.rename(renamed)
    return renamed


def test_status_run_made_before_the_rename_is_read_as_sniff_with_events_by_target(tmp_path):
    """#3399 AC-12: 改名前の ``status`` と ``sniff_status*`` を、``sniff`` と
    ``{対象}_sniffed``・``{対象}_sniff_failed``
    で読む。target が対象の名前でない古い行は旧名のまま読み、失敗の印も保つ。"""
    run = _run(
        tmp_path,
        "sniff",
        events=[
            ("sniff_status", {"target": "minutes", "index": "current", "incomplete": 0}),
            ("sniff_status_failed", {"target": "work", "reason": "PermissionError"}),
            ("sniff_status_failed", {"target": "???", "reason": "OSError"}),
        ],
    )
    run = _renamed(run, "status")
    report = doctor.inspect_run(tmp_path, run)
    assert report["run_kind"] == "sniff" and "run_kind_evidence" not in report
    assert [e["event"] for e in report["events"]] == ["minutes_sniffed", "work_sniff_failed", "sniff_status_failed"]
    assert report["failures"] == ["work_sniff_failed", "sniff_status_failed"]


def test_sniff_folder_is_told_apart_by_its_events(tmp_path):
    """#3399 AC-12: ``{時刻}-sniff`` は、改名前の整備（``sniff_started``）なら patrol、今の sniff なら sniff。"""
    started = {"target": "work", "role": "host", "mode": "apply", "limit": 20, "backend": "claude", "bury_run": None}
    old = _run(tmp_path, "sniff", events=[("sniff_started", started), ("work_bury_completed", {"moved": 1})])
    report = doctor.inspect_run(tmp_path, old)
    assert (report["run_kind"], report["run_kind_evidence"]) == ("patrol", "sniff_started")
    assert [e["event"] for e in report["events"]] == ["patrol_started", "work_bury_completed"]
    new = _run(tmp_path, "sniff", events=[("minutes_status", {"new": 1, "revised": 0})])
    report = doctor.inspect_run(tmp_path, new)
    assert (report["run_kind"], report["run_kind_evidence"]) == ("sniff", "sniff_events")


def test_sniff_folder_falls_to_patrol_when_it_cannot_be_told_apart(tmp_path):
    """#3399: 手がかりが無い・events が無い・壊れているときは patrol に倒し、根拠を残す。"""
    # #3257 より前の整備は sniff_started を残さない
    plain = _run(tmp_path, "sniff", events=[("minutes_index_scanned", {"scanned": 1, "listed": 1})])
    missing = _run(tmp_path, "sniff")
    (missing / "events.jsonl").unlink(missing_ok=True)
    broken = _run(tmp_path, "sniff", events=[("minutes_status", {"new": 0, "revised": 0})])
    (broken / "events.jsonl").write_text("{壊れた行\n", encoding="utf-8")
    found = {
        run: (report["run_kind"], report["run_kind_evidence"])
        for run in (plain, missing, broken)
        for report in [doctor.inspect_run(tmp_path, run)]
    }
    assert found == {
        plain: ("patrol", "no_sniff_marker"),
        missing: ("patrol", "events_missing"),
        broken: ("patrol", "events_unreadable"),
    }
    assert doctor.inspect_run(tmp_path, broken)["log_error"] == "doberman_log_invalid_json"


def test_old_patrol_without_failures_is_not_hidden_but_quiet_sniff_is(tmp_path):
    """#3399: 失敗の無い sniff は報告から外す。失敗の無い改名前の整備（``{時刻}-sniff``）は外さない。"""
    started = {"target": "minutes", "role": "host", "mode": "apply", "limit": 20, "backend": "claude", "bury_run": None}
    old = _run(tmp_path, "sniff", events=[("sniff_started", started)])
    _run(tmp_path, "sniff", events=[("minutes_status", {"new": 0, "revised": 0})])
    legacy_status = _renamed(_run(tmp_path, "sniff", events=[("minutes_status", {"new": 0, "revised": 0})]), "status")
    code, runs = _doctor(tmp_path, "--limit", "10")
    assert [(item["run"], item["run_kind"]) for item in runs] == [(old.name, "patrol")]
    assert code == 0 and legacy_status.name not in json.dumps(runs)


def test_new_sniff_never_writes_the_old_patrol_start_event(tmp_path):
    """#3399: 今の sniff は ``sniff_started``・``patrol_started`` を出さず、doctor は sniff と見分ける。"""
    (tmp_path / "1_Communication/Minutes").mkdir(parents=True)
    for args in ((), ("--target", "work")):
        response = CliRunner().invoke(cli, ["doberman", "patrol", "--sniff", str(tmp_path), "--json", *args])
        assert response.exit_code == 0, response.output
    runs = sorted((tmp_path / ".doggies/logs/doberman").glob("*-sniff*"))
    assert len(runs) == 2
    for run in runs:
        names = [json.loads(line)["event"] for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        assert "sniff_started" not in names and "patrol_started" not in names
        report = doctor.inspect_run(tmp_path, run)
        assert (report["run_kind"], report["run_kind_evidence"]) == ("sniff", "sniff_events")


def test_runs_made_before_the_rename_are_still_read_under_the_new_name(tmp_path):
    """AC-12: 改名前の run_kind のディレクトリを、doctor が黙って落とさない（#3399）。"""
    legacy = {
        "list-turns": "list-chats",
        "delete-conversation": "delete-chat",
        "free-up": "groom",
        "status": "sniff",
    }
    assert legacy == doctor._LEGACY_RUN_KINDS
    assert "sniff" in doctor._RUN_KINDS and "status" not in doctor._RUN_KINDS
    expected = {}
    for old, new in legacy.items():
        # sniff は失敗のある実行だけが報告に出るので、どの実行にも失敗を 1 つ持たせる
        run = _run(tmp_path, new, events=[("ledger_unreadable", {"files": ["x.md"]})])
        renamed = _renamed(run, old)
        expected[renamed.name] = new
    _, runs = _doctor(tmp_path, "--limit", "10")
    assert {item["run"]: item["run_kind"] for item in runs} == expected


def test_groom_run_made_before_the_rename_is_read_with_events_under_the_new_names(tmp_path):
    """AC-12（groom）: 改名前の ``free-up`` の RunLog を、旧イベント ``free_up_*`` ごと新しい名前で読む（#3399）。"""
    run = _run(
        tmp_path,
        "groom",
        events=[
            ("free_up_planned", {"candidates": 2, "total_bytes": 30}),
            ("free_up_deleted", {"id": "r3:20260101-000000:audio.wav", "rule": 3, "size_bytes": 10}),
            ("free_up_refused", {"reason": "plan_missing"}),
        ],
    )
    run.rename(run.with_name(run.name.replace("-groom", "-free-up")))
    code, (item,) = _doctor(tmp_path)
    assert item["run_kind"] == "groom"
    assert [e["event"] for e in item["events"]] == ["groom_planned", "groom_deleted", "groom_refused"]
    assert item["events"][1]["size_bytes"] == 10
    assert code == 1
    assert "groom_refused" in item["failures"]
    assert not any("free_up" in name for name in item["failures"])


def test_groom_run_with_new_events_is_read_as_is(tmp_path):
    """AC-12（groom）: 改名後の実行とイベントは、読み替えずにそのまま出る。"""
    _run(tmp_path, "groom", events=[("groom_planned", {"candidates": 1, "total_bytes": 5})])
    code, (item,) = _doctor(tmp_path)
    assert (code, item["run_kind"], [e["event"] for e in item["events"]]) == (0, "groom", ["groom_planned"])


def test_groom_run_from_before_the_plan_was_dropped_is_still_read(tmp_path):
    """Issue #350 AC-9: 一覧 plan.json があった版の groom_plan_save_failed（#3455）も、未知の語彙にせず読む。"""
    _run(
        tmp_path,
        "groom",
        events=[
            (
                "groom_plan_save_failed",
                {"reason": "plan_in_use", "errno": 13, "winerror": 32, "file": "plan.json", "candidates": 4},
            )
        ],
    )
    code, (item,) = _doctor(tmp_path)
    (event,) = item["events"]
    assert (event["event"], event["reason"], event["winerror"], event["file"]) == (
        "groom_plan_save_failed",
        "plan_in_use",
        32,
        "plan.json",
    )
    assert code == 1 and item["failures"] == ["groom_plan_save_failed"]


def test_groom_run_with_failed_units_names_them(tmp_path):
    """Issue #350 AC-9: 調べられなかった単位は groom_planned の failed_units で読める。"""
    _run(
        tmp_path,
        "groom",
        events=[
            ("groom_scan_failed", {"unit": "logs", "reason": "RuntimeError", "elapsed_ms": 3}),
            ("groom_planned", {"candidates": 1, "total_bytes": 5, "failed_units": ["logs"]}),
        ],
    )
    code, (item,) = _doctor(tmp_path)
    planned = next(e for e in item["events"] if e["event"] == "groom_planned")
    assert planned["failed_units"] == ["logs"]
    assert code == 1 and item["failures"] == ["groom_scan_failed"]


def test_legacy_events_map_onto_the_vocabulary_and_failures_use_the_new_name():
    """旧イベントの読み替え表は、語彙に在る名前だけを指す。失敗の名前も新名になる。"""
    assert set(doctor._LEGACY_EVENTS.values()) <= set(doctor._VOCABULARY)
    assert not set(doctor._LEGACY_EVENTS) & set(doctor._VOCABULARY)
    report = doctor._inspect_events([{"event": "free_up_delete_failed", "payload": {"id": "r3:x", "rule": 3}}])
    assert [e["event"] for e in report["events"]] == ["groom_delete_failed"]
    assert doctor._failures(report) == ["groom_delete_failed"]


def test_groom_delete_failed_keeps_the_stage_entry_and_os_numbers():
    """#39 AC-4: 消せなかった段階（stage）・落ちたパス（entry）・OS の番号が doctor の出力に残る。"""
    payload = {
        "id": "r4:doberman:x",
        "rule": 4,
        "reason": "PermissionError",
        "path": ".doggies/logs/doberman/x",
        "stage": "rmdir",
        "entry": ".doggies/logs/doberman/x",
        "errno": 13,
        "winerror": 5,
    }
    report = doctor._inspect_events([{"event": "groom_delete_failed", "payload": payload}])
    (event,) = report["events"]
    assert {k: event[k] for k in ("stage", "entry", "errno", "winerror")} == {
        "stage": "rmdir",
        "entry": "x",
        "errno": 13,
        "winerror": 5,  # パスは doctor では名前だけ
    }
    assert doctor._failures(report) == ["groom_delete_failed"]


def test_old_failed_reasons_are_read_under_the_new_name_without_duplicates(tmp_path):
    """#3399 AC-12: 改名前の summary の失敗理由を新名で読み、イベントから数えた失敗と 1 件 1 つの名前で並ぶ。"""
    cases = [
        ("groom", "free-up", "free_up_delete_failed", ("free_up_delete_failed", {"id": "r3:x", "rule": 3})),
        ("groom", "free-up", "free_up_not_deleted", ("free_up_applied", {"not_deleted": 1})),
    ]
    expected = {"free_up_delete_failed": "groom_delete_failed"}
    for number, (kind, old, reason, event) in enumerate(cases):
        project = tmp_path / str(number)  # 同じ秒の実行フォルダが改名先とぶつからないように分ける
        project.mkdir()
        run = _run(project, kind, events=[event], summary={"status": "failed", "failed_reasons": [{"reason": reason}]})
        report = doctor.inspect_run(project, _renamed(run, old))
        new = expected.get(reason, "groom_not_deleted")
        assert report["failed_reasons"] == [new]
        assert report["failures"] == [new], report
    # 表に無い名前は書かれたまま出す
    run = _run(tmp_path, "groom", summary={"status": "failed", "failed_reasons": [{"reason": "plan_missing"}]})
    assert doctor.inspect_run(tmp_path, run)["failures"] == ["plan_missing"]


_WORK_BURY_EVENTS = [
    (
        "work_bury_planned",
        {"kind": "work", "from": "20261020_a", "to": "202610/20261020_a", "to_year": "2026", "to_month": "202610"},
    ),
    (
        "work_buried",
        {"kind": "work", "from": "20261021_b", "to": "202610/20261021_b", "to_year": "2026", "to_month": "202610"},
    ),
    ("work_bury_kept", {"reason": "undated", "path": "雑多な資料"}),
    (
        "work_bury_failed",
        {"kind": "work", "from": "20261022_c", "to": "202610/20261022_c", "reason": "access_denied", "rollback": None},
    ),
    (
        "work_bury_completed",
        {"today": "2026-11-21", "mode": "apply", "moved": 1, "planned": 0, "kept": 1, "failed": 1, "stayed": 0},
    ),
    ("work_bury_carried", {"host_run_id": "r1", "outcome": "read", "handoff": "removed"}),
]


def test_work_bury_events_are_read_with_paths_under_3_work_and_failures_named(tmp_path):
    """#3482 AC-14: 作業の移動の ``work_bury_*``・``work_buried`` を、3_Work/ からの相対パスと失敗の名前つきで出す。"""
    _run(tmp_path, "patrol", events=_WORK_BURY_EVENTS)
    code, (item,) = _doctor(tmp_path)
    events = item["events"]
    assert [e["event"] for e in events] == [name for name, _ in _WORK_BURY_EVENTS]
    assert events[1]["from"] == "3_Work/20261021_b" and events[1]["to"] == "3_Work/202610/20261021_b"
    assert events[2]["path"] == "3_Work/雑多な資料"
    assert events[3]["from"] == "3_Work/20261022_c" and events[3]["reason"] == "access_denied"
    assert code == 1
    assert "work_bury_failed" in item["failures"]


def test_old_task_names_are_not_read_as_work_events():
    """#3482: 改名前の ``task_*`` は読み替えない（互換を持たない）。語彙にも読み替え表にも無い。"""
    old = ("task_buried", "task_bury_failed", "task_tagged", "task_index_written", "task_move_failed", "task_moved")
    assert not set(old) & (set(doctor._VOCABULARY) | set(doctor._LEGACY_EVENTS))


def test_terminal_screen_run_shows_child_lifecycle_without_argv_or_paths(tmp_path):
    """#3424 AC-8: 端末の会話の画面（``chat-interactive``）の実行は、子の起動・入力・終了を名前と数で出す。

    argv・stderr・project のパス・本文は写さない。子の RunLog はフォルダの名前だけを出す。
    """
    child = tmp_path / ".doggies" / "logs" / "doberman" / "20261122-120000-chat"
    run = _run(
        tmp_path,
        "chat-interactive",
        events=[
            ("interactive_started", {"project_dir": str(tmp_path), "backend": "claude", "platform": "win32"}),
            ("chat_spawned", {"argv": ["doggies", "doberman", "chat", _SECRET], "pid": 42}),
            ("chat_ready", {"resumed": False, "seconds": 1.5, "child_runlog_dir": str(child)}),
            ("stdin_written", {"message_type": "prompt", "prompt_chars": 12}),
            ("close_requested", {"via": "exit_command"}),
            ("close_waited", {"seconds": 0.2}),
            ("interactive_exit", {"via": "exit_command"}),
            (
                "chat_exited",
                {
                    "pid": 42,
                    "exit_code": 0,
                    "child_runlog_dir": str(child),
                    "ended_reason": "closed",
                    "stderr_tail": _SECRET,
                    "unparsed_lines": 0,
                },
            ),
        ],
    )
    code, runs = _doctor(tmp_path)
    assert code == 0
    assert runs[0]["run"] == run.name and runs[0]["run_kind"] == "chat-interactive"
    assert runs[0]["result"] == "completed" and runs[0]["failures"] == []
    assert runs[0]["events"] == [
        {"event": "interactive_started", "backend": "claude"},
        {"event": "chat_spawned", "pid": 42},
        {"event": "chat_ready", "seconds": 1.5, "child_runlog_dir": child.name},
        {"event": "stdin_written", "message_type": "prompt", "prompt_chars": 12},
        {"event": "close_requested", "via": "exit_command"},
        {"event": "close_waited", "seconds": 0.2},
        {"event": "interactive_exit", "via": "exit_command"},
        {
            "event": "chat_exited",
            "ended_reason": "closed",
            "pid": 42,
            "exit_code": 0,
            "unparsed_lines": 0,
            "child_runlog_dir": child.name,
        },
    ]
    dumped = json.dumps(runs, ensure_ascii=False)
    assert _SECRET not in dumped and str(tmp_path) not in dumped


def test_terminal_screen_failures_are_named(tmp_path):
    """#3424: 子を起動できない・入力を送れない・子を kill した・wire を読めないときは失敗に数える。"""
    _run(
        tmp_path,
        "chat-interactive",
        events=[
            ("chat_spawn_failed", {"argv": [_SECRET], "error_type": "FileNotFoundError", "error": _SECRET}),
            ("stdin_write_failed", {"message_type": "prompt", "error_type": "BrokenPipeError"}),
            ("chat_killed", {"pid": 7, "reason": "close_timeout", "method": "taskkill", "result": "sent"}),
            ("wire_line_unparsed", {"length": 9}),
        ],
    )
    code, runs = _doctor(tmp_path)
    assert code == 1
    assert runs[0]["failures"] == ["chat_spawn_failed", "stdin_write_failed", "chat_killed", "wire_line_unparsed"]
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)


def _tool_use(tool_use_id, tool, **input_):
    return ("tool_use", {"turn_key": "tk1", "tool": tool, "tool_use_id": tool_use_id, "input": {**input_}})


def _tool_result(tool_use_id, preview, *, is_error):
    return (
        "tool_result",
        {"turn_key": "tk1", "tool_use_id": tool_use_id, "is_error": is_error, "content_preview": preview},
    )


def test_tool_not_found_counts_only_calls_to_missing_tool_names(tmp_path):
    """#3556 AC-3: 無い名前の道具の呼び出しだけを名前と回数で出し、引数・本文は出さない。"""
    missing = "<tool_use_error>Error: No such tool available: usecase</tool_use_error>"
    run = _run(
        tmp_path,
        "chat",
        events=[
            _tool_use("t1", "usecase", command="read", name=_SECRET),
            _tool_result("t1", missing, is_error=True),
            # 道具は見つかり、中で失敗した（数えない）
            _tool_use("t2", "mcp__doberman_context__usecase", command="save", name=_SECRET),
            _tool_result("t2", '{"ok": false, "reason": "conflict"}', is_error=True),
            # 成功（数えない）。結果の本文に同じ文言があっても is_error でなければ数えない
            _tool_use("t3", "Read", file_path="notes.md"),
            _tool_result("t3", f"Error: No such tool available: x {_SECRET}", is_error=False),
            # 対にならない記録: 結果の無い呼び出し（止まったターン）と、呼び出しの無い結果
            _tool_use("t4", "memory", command="read"),
            _tool_result(
                "t5", "<tool_use_error>Error: No such tool available: context_file</tool_use_error>", is_error=True
            ),
            # 形の崩れた結果は落ちずに無視する
            ("tool_result", {"tool_use_id": "t6", "is_error": True, "content_preview": None}),
        ],
    )
    code, runs = _doctor(tmp_path)
    [report] = [item for item in runs if item["run"] == run.name]
    found = [entry for entry in report.get("events", ()) if entry["event"] == "tool_not_found"]
    assert found == [
        {"event": "tool_not_found", "turn_key": "tk1", "tool": "usecase"},
        {"event": "tool_not_found", "turn_key": "tk1", "tool": "context_file"},
    ]
    assert "tool_not_found" in report["failures"]  # 失敗の名前は重ねない。回数は events で数える
    assert _SECRET not in json.dumps(runs, ensure_ascii=False)
    assert code != 0


def test_tool_not_found_is_absent_when_every_tool_call_resolves(tmp_path):
    run = _run(
        tmp_path,
        "chat",
        events=[
            _tool_use("t1", "mcp__doberman_context__usecase", command="read", name="monthly"),
            _tool_result("t1", '{"ok": true}', is_error=False),
        ],
    )
    code, runs = _doctor(tmp_path)
    [report] = [item for item in runs if item["run"] == run.name]
    assert "tool_not_found" not in report["failures"]
    assert all(entry["event"] != "tool_not_found" for entry in report.get("events", ()))


def test_backend_turn_failure_shows_provider_rate_limit(tmp_path):
    """#32 AC-3: Codex のターンの失敗を、提供元の混雑（429）と分かる理由・分類名・HTTP ステータスで読む。

    provider のメッセージは RunLog に留める。失敗に数える。
    """
    run = _run(
        tmp_path,
        "chat",
        events=[
            (
                "backend_failure",
                {
                    "provider": "codex",
                    "reason": "provider_rate_limited",
                    "phase": "turn",
                    "error_type": "BackendFailure",
                    "provider_cause": "responseTooManyFailedAttempts",
                    "http_status": 429,
                    "message": "exceeded retry limit, last status: 429 Too Many Requests",
                },
            )
        ],
    )

    report = doctor.inspect_run(tmp_path, run)

    assert {
        "event": "backend_failure",
        "provider": "codex",
        "reason": "provider_rate_limited",
        "phase": "turn",
        "error_type": "BackendFailure",
        "provider_cause": "responseTooManyFailedAttempts",
        "http_status": 429,
    } in report["events"]
    assert "backend_failure" in report["failures"]
    assert "exceeded retry limit" not in json.dumps(report)


def test_113_old_runs_with_removed_usecase_events_are_read_without_failing(tmp_path):
    """Issue #113 AC-8: 消した探し方の語彙（``usecase_*``・``track_*``）が残る古い実行を渡しても doctor は落ちず、
    それらの語を説明（events）に出さない。"""
    run = _run(
        tmp_path,
        "patrol-all",
        events=[
            ("usecase_index_written", {"usecase": "sales", "outcome": "written", "hits": 3}),
            ("usecase_index_settled", {"outcome": "done", "definitions": 1}),
            ("track_collected", {"conversations": 4, "kept": 3}),
            ("track_failed", {"reason": "timeout"}),
            ("chat_started", {"opening": "marking"}),
        ],
    )
    code, runs = _doctor(tmp_path)
    [report] = [item for item in runs if item["run"] == run.name]
    names = [entry["event"] for entry in report.get("events", ())]
    assert not [name for name in names if name.startswith(("usecase_", "track_"))]
    assert all("opening" not in entry for entry in report.get("events", ()))
    assert report["result"] == "completed" and code == 0


def test_chat_titled_keeps_how_the_title_was_decided_but_not_the_title():
    """#180 AC-4: 題名の決め方（source）は doctor に残し、題名そのものは写さない。"""
    payload = {"turn_key": "tk1-a", "title": "依頼の要約", "source": "fallback"}
    (event,) = doctor._inspect_events([{"event": "chat_titled", "payload": payload}])["events"]
    assert (event["source"], event["turn_key"], "title" in event) == ("fallback", "tk1-a", False)


def test_interrupted_chat_reports_a_newer_run_of_the_same_conversation_from_the_logs(tmp_path):
    """Issue #412: 会話の記録に実行の名前を残さない。同じ会話を後から開いた実行は RunLog から見つける。"""
    from doggies.commands.session_lock import acquire_session_lock

    key, other = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    old = _run(tmp_path, "chat", events=[("chat_started", {"chat_key": key})])
    _run(tmp_path, "chat", events=[("chat_started", {"chat_key": other})])
    entries = [{"event": "chat_started", "payload": {"chat_key": key}}]
    # 後の実行が別の会話なら、鍵を持つ処理が無いことで中断と分かる
    assert doctor._chat_liveness(tmp_path, old, entries)["evidence"] == "chat_lock_released_without_terminal"
    _run(tmp_path, "chat", events=[("chat_started", {"chat_key": key})])
    # 同じ会話を後の実行が開いている（鍵を持っている）ときも、古い実行を実行中と取り違えない
    with acquire_session_lock(tmp_path, key, dog="doberman"):
        assert doctor._chat_liveness(tmp_path, old, entries) == {"result": "interrupted", "evidence": "newer_chat_run"}
