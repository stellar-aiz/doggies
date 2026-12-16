"""#2414: retained history, public vocabulary and missing evidence, not PID guesses."""

import json

import pytest
from doggies.services.desktop_applog import probe_lifecycle, lifecycle_rows


def test_fixture_home_diagnostic_only_exposes_names(tmp_path):
    record = {
        "event": "fixture_home",
        "source": "native",
        "time_ms": 1,
        "instance": "test",
        "env_names": "HOME,USERPROFILE",
        "path": "secret-path",
    }
    (tmp_path / "doggies-desktop.log").write_text("desktop_lifecycle " + json.dumps(record) + "\n")
    report = probe_lifecycle(tmp_path)
    assert "HOME,USERPROFILE" in str(lifecycle_rows(report))
    assert "secret-path" not in str(report)


def event(time, instance, name, **fields):
    return (
        "desktop_lifecycle "
        + json.dumps({"time_ms": time, "instance": instance, "event": name, "source": "native", "pid": 42, **fields})
        + "\n"
    )


def test_rotations_interleaved_instances_pid_reuse_and_missing_exit(tmp_path):
    # File mtime order is deliberately unlike event order; PID is reused.
    (tmp_path / "doggies-desktop.log.1").write_text(
        event(1, "old", "started") + event(2, "normal", "started") + event(3, "normal", "exit")
    )
    (tmp_path / "doggies-desktop.log").write_text(
        event(4, "next", "started")
        + event(5, "panic", "panic", file="lib.rs", line=20)
        + event(6, "signalled", "process_exit", source="parent", role="native", code=None, signal=9, process_id="n1")
    )
    report = probe_lifecycle(tmp_path)
    instances = {i["instance"]: i for i in report["instances"]}
    assert instances["old"]["status"] == "exit_record_missing_or_running"
    assert instances["normal"]["status"] == "normal_exit_recorded"
    assert instances["next"]["status"] == "exit_record_missing_or_running"
    assert instances["panic"]["status"] == "recorded_panic"
    assert instances["signalled"]["status"] == "parent_confirmed_signal"
    assert len(instances) == 5
    assert "OOMとは断定しない" in str(lifecycle_rows(report))


def test_parent_native_records_keep_the_launch_form_for_doctor(tmp_path):
    # #2547: the dev launcher records whether the binary ran inside the .app shell.
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "process_spawn", source="parent", role="native", launch="app_bundle", process_id="n1")
        + event(2, "a", "process_exit", source="parent", role="native", launch="app_bundle", code=0, process_id="n1")
    )
    report = probe_lifecycle(tmp_path)
    assert report["processes"][0]["events"][0]["launch"] == "app_bundle"
    assert ("native", "event=process_exit process_id=n1 instance=a launch=app_bundle pid=42 code=0") in lifecycle_rows(
        report
    )


def test_child_and_window_events_do_not_prove_app_exit(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(2, "a", "window_destroyed", window="settings")
        + event(3, "a", "child_close", source="renderer", code=0, signal=None)
    )
    assert probe_lifecycle(tmp_path)["instances"][0]["status"] == "exit_record_missing_or_running"


def test_shepherd_backend_choice_is_readable_without_secret_values(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(
            1,
            "a",
            "shepherd_backend",
            source="renderer",
            operation="shepherd_ingest",
            llm_backend="codex",
            secrets_requested=False,
            child_id="child-1",
            secret="must-not-appear",
        )
    )
    report = probe_lifecycle(tmp_path)
    row = next(value for name, value in lifecycle_rows(report) if name == "shepherd_backend")
    assert "operation=shepherd_ingest" in row
    assert "llm_backend=codex" in row
    assert "secrets_requested=False" in row
    assert "must-not-appear" not in str(report)


def test_shepherd_credential_rejection_is_readable_by_doctor(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "child_error", source="renderer", operation="shepherd_lead", error_kind="credential")
    )
    report = probe_lifecycle(tmp_path)
    row = next(value for name, value in lifecycle_rows(report) if name == "child_error")
    assert "error_kind=credential" in row


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"failure_stage": "spawn", "selected_count": 1062, "argv_chars": 40000, "os_error": 206},
            {"failure_stage": "spawn", "selected_count": 1062, "argv_chars": 40000, "os_error": 206},
        ),
        (
            {"failure_stage": "stdin_write", "selected_count": 1, "argv_chars": 130},
            {"failure_stage": "stdin_write", "selected_count": 1, "argv_chars": 130},
        ),
        ({"failure_stage": "secret-stage", "selected_count": True, "argv_chars": -1, "os_error": 2**32}, {}),
    ],
)
def test_doberman_groom_failure_keeps_only_safe_diagnostics_in_doctor(tmp_path, fields, expected):
    (tmp_path / "doggies-desktop.log").write_text(
        event(
            1,
            "a",
            "child_error",
            source="renderer",
            operation="doberman_groom",
            child_id="child-1",
            ids=["fixture-id"],
            **fields,
        )
    )
    report = probe_lifecycle(tmp_path)
    record = report["instances"][0]["events"][0]
    row = next(value for name, value in lifecycle_rows(report) if name == "child_error")
    assert record["child_id"] == "child-1"
    assert "ids" not in record
    assert record["operation"] == "doberman_groom"
    assert "operation=doberman_groom" in row
    assert {key: record[key] for key in fields if key in record} == expected
    for key, value in expected.items():
        assert f"{key}={value}" in row
    for key in fields.keys() - expected.keys():
        assert f"{key}=" not in row


@pytest.mark.parametrize(
    "outcome",
    [
        "ipc_failed",
        "storage_write_failed",
        "broadcast_failed",
        "activation_opened",
        "activation_cancelled",
        "activation_unknown",
        "activation_project_missing",
    ],
)
def test_completion_notification_outcome_is_diagnosable_without_private_data(tmp_path, outcome):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(
            2,
            "a",
            "completion_notification",
            source="renderer",
            notification_outcome=outcome,
            agent="work",
            project="secret client",
        )
    )
    report = probe_lifecycle(tmp_path)
    rows = str(lifecycle_rows(report))
    assert "completion_notification" in rows
    assert outcome in rows
    assert "agent=work" in rows
    assert "secret client" not in str(report)


def test_connector_settings_dialog_is_diagnosable_without_keys_or_values(tmp_path):
    """#2611: doctor shows what the settings dialog did and how many fields, never key names or values."""
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(
            2,
            "a",
            "connector_settings",
            source="renderer",
            settings_action="save_failed",
            connector_count=1,
            changed_count=2,
            failed_count=1,
            key="connectors.beta.token",
            value="xoxb-secret",
        )
    )
    report = probe_lifecycle(tmp_path)
    rows = str(lifecycle_rows(report))
    assert "connector_settings" in rows
    assert "settings_action=save_failed" in rows
    assert "changed_count=2 failed_count=1" in rows
    assert "xoxb-secret" not in str(report)
    assert "connectors.beta.token" not in str(report)


def test_network_status_shows_when_the_os_reported_offline(tmp_path):
    """#3103: doctor reads the OS online/offline transitions; non-boolean values are dropped."""
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(2, "a", "network_status", source="renderer", window="main", online=True)
        + event(3, "a", "network_status", source="renderer", window="main", online=False)
        + event(4, "a", "network_status", source="renderer", window="main", online="secret-ssid")
    )
    report = probe_lifecycle(tmp_path)
    rows = lifecycle_rows(report)
    assert ("network_status", "online=True window=main") in rows
    assert ("network_status", "online=False window=main") in rows
    assert "secret-ssid" not in str(report)


def test_listen_back_shows_which_meeting_was_sent_behind_and_from_where(tmp_path):
    """#3474: the shepherd "back" press names the recording and the screen; other values are dropped."""
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(2, "a", "listen_back", source="renderer", session="20261125-100000", reason="back_while_stopping")
        + event(3, "a", "listen_back", source="renderer", session="20261125-110000", reason="back_while_post")
        + event(4, "a", "listen_back", source="renderer", session=None, reason="back_while_stopping")
        + event(5, "a", "listen_back", source="renderer", session="/proj/secret", reason="secret-reason")
    )
    report = probe_lifecycle(tmp_path)
    rows = lifecycle_rows(report)
    assert ("listen_back", "session=20261125-100000 reason=back_while_stopping") in rows
    assert ("listen_back", "session=20261125-110000 reason=back_while_post") in rows
    assert ("listen_back", "session=None reason=back_while_stopping") in rows
    assert "/proj/secret" not in str(report)
    assert "secret-reason" not in str(report)


def test_page_load_shows_where_a_window_loads_and_whether_it_finished(tmp_path):
    """#2728: a settings window that never finishes loading is visible to doctor, origin only."""
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(2, "a", "page_load", window="settings", phase="started", origin="http://localhost:5173")
        + event(3, "a", "page_load", window="settings", phase="finished", origin="null")
        + event(4, "a", "page_load", window="settings", phase="failed", origin="http://localhost:5173/client/secret")
    )
    report = probe_lifecycle(tmp_path)
    rows = str(lifecycle_rows(report))
    assert "window=settings phase=started origin=http://localhost:5173" in rows
    assert "window=settings phase=finished origin=null" in rows
    assert "failed" not in str(report)
    assert "client/secret" not in str(report)


def test_native_notification_records_show_launch_backend_permission_and_delivery(tmp_path):
    """#2546: doctor reads launch form, backend, permission, result and fault from native records."""
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(
            2,
            "a",
            "notification",
            stage="status",
            launch="unbundled",
            backend="un",
            permission="unsupported",
            fault="precondition",
        )
        + event(
            3,
            "a",
            "notification",
            stage="enable",
            launch="app_bundle",
            backend="un",
            permission="granted",
            fault="none",
        )
        + event(
            4,
            "a",
            "notification",
            stage="send",
            launch="app_bundle",
            backend="windows_toast",
            permission="denied",
            outcome="refused",
            fault="none",
            agent="work",
            body="AI の作業が終了しました: secret client",
        )
        + event(
            5,
            "a",
            "notification",
            stage="send",
            launch="app_bundle",
            backend="un",
            permission="unknown",
            outcome="rejected",
            fault="timeout",
            agent="plan",
        )
        + event(
            6,
            "a",
            "notification",
            stage="enable",
            launch="app_bundle",
            backend="un",
            permission="denied",
            fault="none",
            error_domain="UNErrorDomain",
            error_code=1,
        )
        + event(
            7,
            "a",
            "notification",
            stage="send",
            launch="app_bundle",
            backend="un",
            permission="granted",
            outcome="rejected",
            fault="none",
            error_domain="Notifications are not allowed for /Users/secret client",
            error_code="1",
            agent="work",
        )
        + event(
            8,
            "a",
            "notification",
            stage="withdraw",
            launch="app_bundle",
            backend="un",
            permission="granted",
            outcome="accepted",
            fault="none",
            token="notification-withdraw-id",
        )
    )
    report = probe_lifecycle(tmp_path)
    rows = [row for row in lifecycle_rows(report) if row[0] == "notification"]
    assert [detail for _, detail in rows] == [
        "stage=status launch=unbundled backend=un permission=unsupported fault=precondition",
        "stage=enable launch=app_bundle backend=un permission=granted fault=none",
        "stage=send launch=app_bundle backend=windows_toast permission=denied outcome=refused fault=none agent=work",
        "stage=send launch=app_bundle backend=un permission=unknown outcome=rejected fault=timeout agent=plan",
        "stage=enable launch=app_bundle backend=un permission=denied fault=none"
        " error_domain=UNErrorDomain error_code=1",
        "stage=send launch=app_bundle backend=un permission=granted outcome=rejected fault=none agent=work",
        "stage=withdraw launch=app_bundle backend=un permission=granted outcome=accepted fault=none",
    ]
    assert "secret client" not in str(report)
    assert "notification-withdraw-id" not in str(report)


@pytest.mark.parametrize("operation", ["create_notifier", "get_setting", "initialize_sender"])
def test_windows_notification_hresult_reaches_doctor_without_private_values(tmp_path, operation):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + "".join(
            event(
                index,
                "a",
                "notification",
                stage=stage,
                launch="app_bundle",
                backend="windows_toast",
                permission="unknown",
                fault="native_exception",
                error_domain="WindowsHRESULT",
                error_code=-2147024891,
                native_operation=operation,
                token="private-token",
                title="private-title",
            )
            for index, stage in enumerate(("status", "enable", "send", "withdraw"), 2)
        ),
        encoding="utf-8",
    )
    report = probe_lifecycle(tmp_path)
    rows = [detail for name, detail in lifecycle_rows(report) if name == "notification"]
    assert len(rows) == 4
    assert all("error_domain=WindowsHRESULT error_code=-2147024891" in row for row in rows)
    assert all(f"native_operation={operation}" in row for row in rows)
    assert "private-token" not in str(report)
    assert "private-title" not in str(report)


def test_retired_renderer_words_sent_and_permission_denied_at_send_are_dropped(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started")
        + event(2, "a", "completion_notification", source="renderer", notification_outcome="sent", agent="work")
        + event(
            3,
            "a",
            "completion_notification",
            source="renderer",
            notification_outcome="permission_denied_at_send",
            agent="work",
        )
    )
    text = str(lifecycle_rows(probe_lifecycle(tmp_path)))
    assert "sent" not in text.replace("agent", "")
    assert "permission_denied_at_send" not in text


def test_drops_secrets_arbitrary_values_and_bad_lines(tmp_path):
    secret = "CUSTOMER-secret-path-question"
    (tmp_path / "doggies-desktop.log").write_text(
        event(
            1,
            "a",
            "renderer_error",
            source="renderer",
            message=secret,
            file=secret,
            operation=secret,
            session=secret,
            reason=secret,
            version=secret,
            code=secret,
            payload=secret,
        )
        + "desktop_lifecycle not-json-secret\n"
    )
    report = probe_lifecycle(tmp_path)
    assert secret not in json.dumps(report)
    assert report["rejected_lines"] == 1
    assert report["instances"][0]["renderer_errors"] == 1


def test_no_structured_history_is_information_gap(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text("doggies-desktop started (version 0.1)\n")
    report = probe_lifecycle(tmp_path)
    assert not report["checked"]
    assert "insufficient" in report["note"]


def test_invalid_timestamp_does_not_hide_valid_history(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "started") + event(None, "bad", "exit") + event(True, "bad", "exit")
    )
    report = probe_lifecycle(tmp_path)
    assert report["rejected_lines"] == 2
    assert [i["instance"] for i in report["instances"]] == ["a"]


def test_native_prefix_is_parsed_but_quoted_cli_stderr_is_not(tmp_path):
    payload = event(1, "a", "started")
    (tmp_path / "doggies-desktop.log").write_text(
        "[2026-10-09][08:00:00][doggies_desktop_lib::lifecycle][INFO] "
        + payload
        + "[2026-10-09][08:00:00][doggies_desktop_lib::applog][WARN] [shepherd listen] "
        + event(2, "a", "exit")
    )
    report = probe_lifecycle(tmp_path)
    assert report["instances"][0]["status"] == "exit_record_missing_or_running"
    assert report["rejected_lines"] == 1


def test_pane_layout_public_fields_and_doctor_rendering(tmp_path):
    actions = [
        "restore",
        "restore_invalid",
        "commit",
        "reset",
        "clamp",
        "cancel",
        "storage_read_failed",
        "storage_write_failed",
        "open",
        "close",
        "toggle",
        "visibility",
    ]
    (tmp_path / "doggies-desktop.log").write_text(
        "".join(
            event(
                index,
                "pane-test",
                "pane_layout",
                source="renderer",
                pane_id="session-list",
                pane_action=action,
                width=222,
                preferred_width=224,
                container_width=960,
                visible=True,
                storage="secret-project-data",
                exception="secret-error",
            )
            for index, action in enumerate(actions)
        )
        + event(
            99,
            "pane-test",
            "pane_layout",
            pane_id="secret-path",
            pane_action="secret-error",
            width=-1,
            preferred_width=float("inf"),
            container_width=True,
        )
    )
    report = probe_lifecycle(tmp_path)
    records = report["instances"][0]["events"]
    assert [row["pane_action"] for row in records[:-1]] == actions
    assert records[-1].keys().isdisjoint({"pane_id", "pane_action", "width", "preferred_width", "container_width"})
    rendered = str(lifecycle_rows(report))
    assert "session-list" in rendered and "preferred_width=224" in rendered and "clamp" in rendered
    assert "secret" not in json.dumps(report) and "secret" not in rendered


def test_dialog_aside_width_is_a_pane_layout_record_for_doctor(tmp_path):
    # #3106: the minutes dialog's side column records its width with the pane vocabulary.
    (tmp_path / "doggies-desktop.log").write_text(
        "".join(
            event(index, "aside-test", "pane_layout", pane_id="md-preview-aside", pane_action=action, width=420)
            for index, action in enumerate(["restore", "commit", "cancel", "reset", "storage_write_failed"])
        )
    )
    report = probe_lifecycle(tmp_path)
    records = report["instances"][0]["events"]
    assert [row["pane_id"] for row in records] == ["md-preview-aside"] * 5
    assert [row["pane_action"] for row in records] == ["restore", "commit", "cancel", "reset", "storage_write_failed"]
    assert "md-preview-aside" in str(lifecycle_rows(report))


def test_build_channel_is_bounded_and_visible_to_doctor(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "dev", "started", channel="development", channel_source="explicit", mode="release")
        + event(2, "stable", "started", channel="stable", channel_source="build-mode", mode="release")
        + event(3, "invalid", "started", channel="secret-path", channel_source="secret-path")
    )
    report = probe_lifecycle(tmp_path)
    assert "secret-path" not in json.dumps(report)
    assert report["instances"][0]["events"][0]["channel"] == "development"
    rows = str(lifecycle_rows(report))
    assert "channel=development channel_source=explicit mode=release" in rows
    assert "channel=stable channel_source=build-mode mode=release" in rows


def test_boot_bundle_id_is_visible_to_doctor_and_unavailable_is_distinct(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "a", "boot", bundle_id="com.stellar-aiz.doggies.dev.doggies")
        + event(2, "b", "boot", bundle_id="unavailable")
        + event(3, "c", "boot", bundle_id="/Users/secret/path")
    )
    report = probe_lifecycle(tmp_path)
    assert "/Users/secret/path" not in json.dumps(report)
    rows = [value for name, value in lifecycle_rows(report) if name == "boot"]
    assert any("bundle_id=com.stellar-aiz.doggies.dev.doggies" in row for row in rows)
    assert any("bundle_id=unavailable" in row for row in rows)
    assert not any("secret" in row for row in rows)


def test_window_layout_geometry_is_readable_and_rejects_private_or_invalid_values(tmp_path):
    (tmp_path / "doggies-desktop.log").write_text(
        event(
            1,
            "a",
            "window_layout",
            source="renderer",
            width=960,
            height=640,
            viewport_width=960,
            viewport_height=640,
            root_width=960,
            root_height=800,
            scroll_x=-5,
            scroll_y=12,
            overflow=True,
            document="customer-secret",
        )
        + event(
            2,
            "a",
            "window_layout",
            source="renderer",
            region_index=0,
            scroll_height=1500,
            scroll_width=224,
            height=550,
            width=224,
            scroll_x=1000001,
            scroll_y="secret",
        )
    )
    report = probe_lifecycle(tmp_path)
    rows = str(lifecycle_rows(report))
    assert "viewport_height=640" in rows
    assert "root_height=800" in rows
    assert "scroll_y=12" in rows
    assert "overflow=True" in rows
    assert "region_index=0" in rows
    assert "scroll_height=1500" in rows
    assert "customer-secret" not in str(report)
    assert "1000001" not in str(report)
    assert "secret" not in rows


def test_windows_parent_exit_code_confirms_the_end_without_a_signal(tmp_path):
    # #2880: Windows reports TerminateProcess as an exit code; controller_lost marks the observer's own stop.
    (tmp_path / "doggies-desktop.log").write_text(
        event(1, "win", "started")
        + event(2, "win", "controller_lost", source="parent", role="native", process_id="n1")
        + event(3, "win", "process_exit", source="parent", role="native", code=1, signal=None, process_id="n1")
        + event(4, "alone", "started")
        + event(5, "alone", "process_exit", source="parent", role="native", code=0, signal=None, process_id="n2")
    )
    instances = {i["instance"]: i for i in probe_lifecycle(tmp_path)["instances"]}
    assert instances["win"]["status"] == "parent_confirmed_exit" and instances["win"]["controller_lost"] is True
    assert instances["alone"]["status"] == "parent_confirmed_exit" and instances["alone"]["controller_lost"] is False


def tab(time, instance, **fields):
    return event(time, instance, "agent_tab", source="renderer", **fields)


def test_agent_tab_drops_invalid_fields_and_keeps_valid_ones(tmp_path):
    """Issue #213 AC-3: 不正な項目だけ落とし、有効な項目は残す。不完全な行と同じ犬への行は集計しない。 # [LOGIC]"""
    secret = "/Users/c/Client-A/会議の内容"
    (tmp_path / "doggies-desktop.log").write_text(
        tab(1, "a", **{"from": "meeting", "to": "plan", "duration_ms": 0, "project": secret, "message": secret})
        + tab(2, "a", **{"from": "meeting", "to": "work", "duration_ms": 1_000_000})
        + tab(3, "a", **{"from": "husky", "to": secret, "duration_ms": -1})
        + tab(4, "a", **{"from": "work", "to": "plan", "duration_ms": 1.5})
        + tab(5, "a", **{"from": "work", "to": "plan", "duration_ms": "120"})
        + tab(6, "a", **{"from": "work", "to": "plan", "duration_ms": 1_000_001})
        + tab(7, "a", **{"from": "plan", "to": "plan", "duration_ms": 50})
    )
    report = probe_lifecycle(tmp_path)
    assert secret not in json.dumps(report, ensure_ascii=False)
    records = [{k: e[k] for k in ("from", "to", "duration_ms") if k in e} for e in report["instances"][0]["events"]]
    assert records == [
        {"from": "meeting", "to": "plan", "duration_ms": 0},
        {"from": "meeting", "to": "work", "duration_ms": 1_000_000},
        {},
        {"from": "work", "to": "plan"},
        {"from": "work", "to": "plan"},
        {"from": "work", "to": "plan"},
        {"from": "plan", "to": "plan", "duration_ms": 50},
    ]
    assert report["agent_tab"] == {"threshold_ms": 300, "measured": 2, "slow": 1, "max_ms": 1_000_000}


def test_agent_tab_summary_spans_rotations_and_instances(tmp_path):
    """Issue #213 AC-4: 全世代・全インスタンスを集計し、300ms ちょうどは遅延に含めない。 # [LOGIC]"""
    (tmp_path / "doggies-desktop.log.1").write_text(
        tab(1, "old", **{"from": "meeting", "to": "work", "duration_ms": 842})
        + tab(2, "old", **{"from": "meeting", "duration_ms": 9000})
    )
    (tmp_path / "doggies-desktop.log").write_text(
        tab(3, "new", **{"from": "work", "to": "plan", "duration_ms": 300})
        + tab(4, "new", **{"from": "plan", "to": "meeting", "duration_ms": 301})
        + tab(5, "new", **{"to": "plan", "duration_ms": 9999})
    )
    report = probe_lifecycle(tmp_path)
    assert report["agent_tab"] == {"threshold_ms": 300, "measured": 3, "slow": 2, "max_ms": 842}
    rows = lifecycle_rows(report)
    assert ("agent tab", "計測 3 件 / 300ms 超 2 件 / 最大 842ms") in rows
    assert ("agent_tab", "from=meeting to=work duration_ms=842") in rows
    assert json.loads(json.dumps(report))["agent_tab"]["max_ms"] == 842


def test_agent_tab_no_slow_switch_differs_from_no_record(tmp_path):
    """Issue #213 AC-4: 「遅い切替えなし」と「計測記録なし」と未検査を区別する。 # [LOGIC]"""
    log = tmp_path / "doggies-desktop.log"
    log.write_text(event(1, "a", "started") + tab(2, "a", **{"from": "meeting", "to": "plan", "duration_ms": 300}))
    assert ("agent tab", "遅い切替えなし（計測 1 件 / 300ms 超 0 件 / 最大 300ms）") in lifecycle_rows(
        probe_lifecycle(tmp_path)
    )
    log.write_text(event(1, "a", "started") + tab(2, "a", **{"from": "meeting", "duration_ms": 120}))
    report = probe_lifecycle(tmp_path)
    assert report["agent_tab"] == {"threshold_ms": 300, "measured": 0, "slow": 0, "max_ms": None}
    assert ("agent tab", "計測記録なし") in lifecycle_rows(report)
    log.write_text("doggies-desktop started (version 0.1)\n")
    rows = lifecycle_rows(probe_lifecycle(tmp_path))
    assert not any(key == "agent tab" for key, _ in rows)
    assert any(key == "lifecycle" and "未検査" in value for key, value in rows)
