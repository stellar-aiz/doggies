"""Read-only parser for the desktop app log's public diagnostic vocabulary.

The Tauri host owns the log format. This adapter exposes only allowlisted fields to commands;
free-form log text never crosses into doctor output, where users commonly paste results into
support conversations.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

_SECRET_RE = re.compile(
    r"secret_access action=(?P<action>\w+) key=(?P<key>\S+) "
    r"request=(?P<request>.*?) capability=(?P<capability>\S+) "
    r"source=(?P<source>\S+) result=(?P<result>\S+)"
)
_SECRET_KEYS = {
    "slack_bot_token",
    "anthropic_api_key",
    "openai_api_key",
    "claude_code_oauth_token",
}


def app_log_dir() -> Path:
    """Return Tauri's app-log directory without importing a desktop/provider dependency."""
    identifier = "com.stellar-aiz.doggies"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / identifier
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / identifier / "logs"
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return data_home / identifier / "logs"


def _latest_process_text(directory: Path, report: dict[str, Any]) -> str | None:
    """Return the app-log text since the latest desktop start, or record why it is unavailable."""
    if not directory.is_dir():
        report["note"] = "desktop app log directory not found"
        return None
    files = sorted(
        (path for path in directory.iterdir() if path.is_file()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
    )
    if not files:
        report["note"] = "desktop app log is empty"
        return None
    text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in files)
    marker = text.rfind("doggies-desktop started")
    if marker < 0:
        report["note"] = "latest desktop process start was not found"
        return None
    report["checked"] = True
    return text[marker:]


def probe_secret_access(log_dir: Path | None = None) -> dict[str, Any]:
    """Summarize Keychain access since the latest desktop process start (#2181)."""
    directory = log_dir or app_log_dir()
    report: dict[str, Any] = {"path": str(directory), "checked": False, "reads": [], "rejected_lines": 0}
    text = _latest_process_text(directory, report)
    if text is None:
        return report
    counts: dict[tuple[str, str, str, str, str], int] = {}
    for line in text.splitlines():
        if "secret_access" not in line:
            continue
        match = _SECRET_RE.search(line)
        if match is None or match["key"] not in _SECRET_KEYS:
            report["rejected_lines"] += 1
            continue
        item = (
            match["key"],
            match["request"],
            match["capability"],
            match["source"],
            match["result"],
        )
        counts[item] = counts.get(item, 0) + 1
    report["reads"] = [
        {
            "key": key,
            "request": request,
            "capability": capability,
            "source": source,
            "result": result,
            "count": count,
        }
        for (key, request, capability, source, result), count in sorted(counts.items())
    ]
    return report


def secret_access_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    """Render the allowlisted secret-access summary for ``doctor env``."""
    rows = [("applog", str(report.get("path") or "-"))]
    if not report.get("checked"):
        rows.append(("latest process", f"[dim]未検査[/]（{report.get('note') or report.get('error')}）"))
        return rows
    reads = report.get("reads") or []
    rows.append(("latest process", f"[green]parsed[/] secret access groups={len(reads)}"))
    for item in reads:
        detail = "request={request} capability={capability} source={source} result={result} count={count}".format(
            **item
        )
        rows.append((str(item.get("key")), detail))
    if report.get("rejected_lines"):
        rows.append(("rejected", str(report["rejected_lines"])))
    return rows


# #2414: independent of latest-only Keychain parsing. Identity is instance, never PID.
_LIFECYCLE_MARKER = "desktop_lifecycle "
_EVENTS = {
    "boot",
    "started",
    "panic",
    "exit_requested",
    "exit",
    "window_state",
    "window_close_requested",
    "window_destroyed",
    "pane_layout",
    "window_layout",
    "renderer_error",
    "renderer_rejection",
    "child_spawn",
    "fixture_home",
    "child_close",
    "child_error",
    "child_kill",
    "child_terminate",
    "listen_session",
    "listen_stop",
    "listen_kill",
    # 終了処理中に「戻る」を押し、会議を札に回した（#3474）。後処理は続く。
    "listen_back",
    "process_spawn",
    "process_exit",
    "watcher_restart",
    "controller_lost",
    "observer_signal",
    "observer_error",
    "completion_notification",
    "notification",
    "connector_settings",
    "shepherd_backend",
    "page_load",
    # OS が通知するオンライン状態の遷移（#3103）。
    "network_status",
    # 犬のタブ切替えの所要時間（Issue #213）。
    "agent_tab",
}
_AGENTS = {"meeting", "work", "dev", "plan"}
_ENUM_FIELDS = {
    "env_names": {"HOME,USERPROFILE"},
    # Renderer preference / IPC facts (completion_notification) and native OS-notification
    # records (notification: launch form, backend, permission, delivery result; #2546).
    "agent": _AGENTS,
    # 犬のタブ切替えの切替え元・先（Issue #213）。案件のパス・名前は載せない。
    "from": _AGENTS,
    "to": _AGENTS,
    "notification_outcome": {
        "storage_read_failed",
        "listener_failed",
        "storage_write_failed",
        "broadcast_failed",
        "enabled",
        "disabled",
        "ipc_failed",
        # Where a notification click led (#2605, #2820): opened / cancelled / unknown / project gone.
        "activation_opened",
        "activation_cancelled",
        "activation_unknown",
        "activation_project_missing",
    },
    # withdraw: the OS was asked to remove a notification the user already saw in the app (#2618).
    "stage": {"status", "enable", "send", "withdraw"},
    "launch": {"app_bundle", "unbundled"},
    "backend": {"un", "windows_toast", "none"},
    "llm_backend": {"claude", "codex"},
    "permission": {"granted", "denied", "default", "unsupported", "unknown"},
    "outcome": {"accepted", "rejected", "refused"},
    "fault": {"none", "precondition", "native_exception", "timeout", "task_failed"},
    "native_operation": {"create_notifier", "get_setting", "initialize_sender"},
    "pane_mode": {"desktop", "mobile"},
    # md-preview-aside は議事録ダイアログの横の欄（#3106）。ウィンドウのペインではないが幅の記録は同じ語彙。
    "pane_id": {"project-navigation", "project-tree", "session-list", "minutes-list", "md-preview-aside"},
    "pane_action": {
        "restore",
        "restore_invalid",
        "storage_read_failed",
        "storage_write_failed",
        "commit",
        "reset",
        "cancel",
        "open",
        "close",
        "toggle",
        "visibility",
        "clamp",
    },
    "source": {"native", "renderer", "parent"},
    "event": _EVENTS,
    "role": {"native", "tauri", "vite", "launcher"},
    "mode": {"dev", "release"},
    "channel": {"development", "stable"},
    "channel_source": {"explicit", "build-mode"},
    "window": {"main", "settings", "other"},
    # Webview load progress (#2728). `started` needs a response; none at all means unreachable.
    "phase": {"started", "finished"},
    "operation": {
        "shepherd_listen",
        "shepherd_join",
        "shepherd_stop",
        "shepherd_lead",
        "shepherd_regenerate_minutes",
        "shepherd_ingest",
        "shepherd_post_meeting_extras",
        "doberman_groom",
    },
    "failure_stage": {"spawn", "stdin_write"},
    "reason": {
        "end_button",
        "stop_and_start",
        "force_button",
        "programmatic",
        "before_session",
        "sentinel",
        # listen_back を押した画面（#3474）。
        "back_while_stopping",
        "back_while_post",
        "api_unspecified",
        "controller_lost",
    },
    # Notification-destination settings dialog (#2611). Counts only; never key names or values.
    "settings_action": {"loaded", "load_failed", "saved", "save_failed", "org_unlinked"},
    "payload_type": {"string", "opaque"},
    "error_type": {"error", "string", "opaque", "resource"},
    "error_kind": {"spawn", "write", "control", "protocol", "credential"},
}
_ID_FIELDS = {"instance", "launcher", "process_id", "child_id"}
_PATTERN_FIELDS = dict.fromkeys(_ID_FIELDS, r"[a-zA-Z0-9-]{1,80}") | {
    # NSError domain is an identifier (e.g. UNErrorDomain), never the error text (#2593).
    "error_domain": r"[A-Za-z][A-Za-z0-9_.]{0,79}",
    # Where a webview loads from (#2728): scheme://host[:port] or an opaque `null`, never a path.
    "origin": r"null|[a-z][a-z0-9+.-]{0,15}://[A-Za-z0-9.-]{1,64}(?::\d{1,5})?",
    # Running `.app` bundle ID (#2863): dotted, or `unavailable` when the native side could not read it.
    "bundle_id": r"unavailable|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+){1,15}",
}
_INT_FIELDS = {"pid", "child_pid", "observer_pid", "time_ms", "code", "signal", "line", "column"}
_INT_BOUNDS = (
    dict.fromkeys(_INT_FIELDS, (-(2**31), 2**63 - 1))
    | {
        key: (0, 1_000_000)
        for key in (
            "width",
            "preferred_width",
            "container_width",
            "height",
            "viewport_width",
            "viewport_height",
            "root_width",
            "root_height",
            "scroll_width",
            "scroll_height",
            "region_index",
        )
    }
    | {key: (-1_000_000, 1_000_000) for key in ("scroll_x", "scroll_y")}
    # NSError code of an OS-notification failure (#2593); NSInteger is 64-bit.
    | {"error_code": (-(2**63), 2**63 - 1)}
    | {key: (0, 1_000) for key in ("connector_count", "changed_count", "failed_count")}
    | {"duration_ms": (0, 1_000_000)}
    | dict.fromkeys(("selected_count", "argv_chars", "os_error"), (0, 2**32 - 1))
)
# 遅いタブ切替えの初期基準（Issue #213）。ちょうどは遅延に含めない。
AGENT_TAB_SLOW_MS = 300
_BOOL_FIELDS = {"visible", "minimized", "secrets_requested", "overflow", "online"}


def _diagnostic_fields(raw: object) -> dict[str, Any] | None:
    """Reject untrusted fields before they reach doctor (including printable strings)."""
    if (
        not isinstance(raw, dict)
        or raw.get("event") not in _EVENTS
        or raw.get("source") not in _ENUM_FIELDS["source"]
        or type(raw.get("time_ms")) is not int
        or not 0 <= raw["time_ms"] <= 2**63 - 1
    ):
        return None
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _ENUM_FIELDS and isinstance(value, str) and value in _ENUM_FIELDS[key]:
            result[key] = value
        elif key in _PATTERN_FIELDS and isinstance(value, str) and re.fullmatch(_PATTERN_FIELDS[key], value):
            result[key] = value
        elif key in _INT_BOUNDS and (
            value is None
            and key in _INT_FIELDS
            or type(value) is int
            and _INT_BOUNDS[key][0] <= value <= _INT_BOUNDS[key][1]
        ):
            result[key] = value
        elif key in _BOOL_FIELDS and (value is None or type(value) is bool):
            result[key] = value
        elif key == "session" and (value is None or isinstance(value, str) and re.fullmatch(r"\d{8}-\d{6}", value)):
            result[key] = value
        elif (
            key == "version" and isinstance(value, str) and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?", value)
        ):
            result[key] = value
        elif (
            key == "file"
            and isinstance(value, str)
            and (
                value in {"app_source", "app_bundle", "external", "unavailable"}
                or re.fullmatch(r"[a-zA-Z0-9_-]{1,80}\.rs", value)
            )
        ):
            result[key] = value
        # Unknown fields are dropped, never copied into a rejected-lines message.
    return result if "source" in result and "event" in result and "time_ms" in result else None


def _lifecycle_records(directory: Path, report: dict[str, Any]) -> list[dict[str, Any]]:
    import json

    events: list[dict[str, Any]] = []
    # Only bounded applog targets. Sorting records by time makes rotations and
    # interleaved instances independent of file mtime/PID reuse.
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not re.fullmatch(r"doggies-desktop[^/]*\.log(?:\.\d+)?", path.name):
            continue
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if _LIFECYCLE_MARKER not in line:
                    continue
                if len(line) > 8192:
                    report["rejected_lines"] += 1
                    continue
                # Do not interpret CLI stderr quoting this marker as native evidence.
                payload = line.removeprefix(_LIFECYCLE_MARKER) if line.startswith(_LIFECYCLE_MARKER) else None
                native = re.match(
                    r"^(?:\[[^\]\n]{1,120}\]){2}\[doggies_desktop_lib::lifecycle\]\[INFO\] desktop_lifecycle (.*)$",
                    line,
                )
                if native:
                    payload = native[1]
                try:
                    fields = _diagnostic_fields(json.loads(payload)) if payload is not None else None
                except (ValueError, TypeError):
                    fields = None
                if fields is None:
                    report["rejected_lines"] += 1
                else:
                    events.append(fields)
    return events


def probe_lifecycle(log_dir: Path | None = None) -> dict[str, Any]:
    """Parse retained native/renderer/parent records across rotations and instances.

    No Exit is not evidence of OOM or normal completion. Last instance might still
    be running; OS evidence is needed to resolve missing endings. All reads are
    host-side: a confined doctor's project-only child must not read global applog.
    """
    directory = log_dir or app_log_dir()
    report: dict[str, Any] = {
        "path": str(directory),
        "checked": False,
        "instances": [],
        "processes": [],
        "rejected_lines": 0,
    }
    if not directory.is_dir():
        report["note"] = "desktop app log directory not found"
        return report
    events = _lifecycle_records(directory, report)
    if not events:
        report["note"] = "no structured lifecycle records; legacy log is insufficient"
        return report
    report["checked"] = True
    events.sort(key=lambda e: e["time_ms"])
    instances: dict[str, dict[str, Any]] = {}
    processes: dict[str, dict[str, Any]] = {}
    for event in events:
        identity = event.get("instance")
        if identity:
            item = instances.setdefault(identity, {"instance": identity, "events": []})
            item["events"].append(event)
        if event.get("source") == "parent" and event.get("process_id"):
            item = processes.setdefault(event["process_id"], {"process_id": event["process_id"], "events": []})
            item["events"].append(event)
    for item in instances.values():
        records = item["events"]
        signal = next(
            (
                e
                for e in reversed(records)
                if e["source"] == "parent"
                and e.get("role") == "native"
                and e["event"] == "process_exit"
                and e.get("signal")
            ),
            None,
        )
        # Windows has no signal status: the parent that waited records an exit code instead (#2880).
        parent_exit = next(
            (
                e
                for e in reversed(records)
                if e["source"] == "parent" and e.get("role") == "native" and e["event"] == "process_exit"
            ),
            None,
        )
        names = {e["event"] for e in records if e["source"] == "native"}
        item["status"] = (
            "parent_confirmed_signal"
            if signal
            else "recorded_panic"
            if "panic" in names
            else "normal_exit_recorded"
            if "exit" in names
            else "parent_confirmed_exit"
            if parent_exit is not None and parent_exit.get("code") is not None
            else "exit_record_missing_or_running"
        )
        item["controller_lost"] = any(e["event"] == "controller_lost" for e in records)
        item["started"] = bool(names & {"boot", "started"})
        if not item["started"] and item["status"] == "exit_record_missing_or_running":
            item["status"] = "insufficient_history"
        item["renderer_errors"] = sum(e["event"] in {"renderer_error", "renderer_rejection"} for e in records)
        # CLI close records remain subordinate facts, never desktop exit evidence.
    report["instances"] = list(instances.values())
    report["processes"] = list(processes.values())
    report["watcher_restarts"] = [e for e in events if e["event"] == "watcher_restart"]
    report["agent_tab"] = _agent_tab_summary(events)
    return report


def _agent_tab_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """保持中の全世代・全インスタンスのタブ切替えをまとめる（Issue #213）。

    値は操作の受付から切替え先を反映した後の最初の描画直前までの近似値。from・to・duration_ms が
    揃い、from != to の記録だけを数える（不完全な行は項目を残したまま集計から外す）。
    """
    durations = [
        e["duration_ms"]
        for e in events
        if e["event"] == "agent_tab" and "from" in e and "to" in e and "duration_ms" in e and e["from"] != e["to"]
    ]
    return {
        "threshold_ms": AGENT_TAB_SLOW_MS,
        "measured": len(durations),
        "slow": sum(d > AGENT_TAB_SLOW_MS for d in durations),
        "max_ms": max(durations, default=None),
    }


def _agent_tab_row(summary: dict[str, Any]) -> str:
    if not summary.get("measured"):
        return "計測記録なし"
    head = (
        f"計測 {summary['measured']} 件 / {summary['threshold_ms']}ms 超 {summary['slow']} 件"
        f" / 最大 {summary['max_ms']}ms"
    )
    return head if summary["slow"] else f"遅い切替えなし（{head}）"


def lifecycle_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    """Concise human view; --json retains every allowlisted event."""
    rows = [("applog", str(report.get("path") or "-"))]
    if not report.get("checked"):
        rows.append(("lifecycle", f"未検査（{report.get('note') or report.get('error')}）"))
        return rows
    for instance in report.get("instances", []):
        rows.append(
            (
                instance["instance"],
                f"{instance['status']} events={len(instance['events'])} renderer_errors={instance['renderer_errors']}",
            )
        )
        for event in instance["events"]:
            if event["event"] in {
                "pane_layout",
                "fixture_home",
                "window_layout",
                "boot",
                "started",
                "listen_stop",
                "listen_kill",
                "listen_back",
                "child_close",
                "child_error",
                "panic",
                "window_destroyed",
                "window_close_requested",
                "window_state",
                "completion_notification",
                "notification",
                "connector_settings",
                "shepherd_backend",
                "page_load",
                "network_status",
                "agent_tab",
            }:
                detail = " ".join(
                    f"{key}={event[key]}"
                    for key in (
                        "pane_id",
                        "env_names",
                        "pane_mode",
                        "pane_action",
                        "notification_outcome",
                        "stage",
                        "launch",
                        "backend",
                        "llm_backend",
                        "secrets_requested",
                        "operation",
                        "failure_stage",
                        "selected_count",
                        "argv_chars",
                        "os_error",
                        "error_kind",
                        "permission",
                        "outcome",
                        "fault",
                        "error_domain",
                        "error_code",
                        "native_operation",
                        "agent",
                        "from",
                        "to",
                        "duration_ms",
                        "settings_action",
                        "online",
                        "connector_count",
                        "changed_count",
                        "failed_count",
                        "width",
                        "height",
                        "viewport_width",
                        "viewport_height",
                        "root_width",
                        "root_height",
                        "scroll_x",
                        "scroll_y",
                        "scroll_width",
                        "scroll_height",
                        "region_index",
                        "overflow",
                        "preferred_width",
                        "container_width",
                        "channel",
                        "channel_source",
                        "bundle_id",
                        "mode",
                        "window",
                        "phase",
                        "origin",
                        "visible",
                        "minimized",
                        "session",
                        "reason",
                        "code",
                        "signal",
                        "file",
                        "line",
                    )
                    if key in event
                )
                rows.append((event["event"], detail))
    for process in report.get("processes", []):
        for event in process["events"]:
            if event["event"] in {"process_exit", "controller_lost", "observer_error"}:
                rows.append(
                    (
                        str(event.get("role")),
                        " ".join(
                            f"{key}={event[key]}"
                            for key in (
                                "event",
                                "process_id",
                                "instance",
                                "launch",
                                "pid",
                                "code",
                                "signal",
                                "error_kind",
                            )
                            if key in event
                        ),
                    )
                )
    rows.append(("watcher restarts", str(len(report.get("watcher_restarts", [])))))
    rows.append(("agent tab", _agent_tab_row(report.get("agent_tab") or {})))
    rows.append(("missing exit", "終了記録なしは稼働中/強制終了/履歴不足を区別できない。OOMとは断定しない"))
    if report.get("rejected_lines"):
        rows.append(("rejected", str(report["rejected_lines"])))
    return rows


_ATTACHMENT_LOG_RE = re.compile(
    r"chat_attachment status=(?P<status>saved|failed|refused|attached|detached)"
    r"(?: import_id=(?P<import_id>[0-9a-fA-F-]{36}))?"
    r"(?: bytes=(?P<bytes>\d+))?"
    r"(?: reason=(?P<reason>[a-z_]+))?"
)


def probe_chat_attachments(log_dir: Path | None = None) -> dict[str, Any]:
    """Report attachment import and send-selection outcomes from the current desktop process.

    Only bounded diagnostic names are exported; source paths and file contents
    never enter doctor output.
    """
    directory = log_dir or app_log_dir()
    report: dict[str, Any] = {"path": str(directory), "checked": False, "imports": [], "rejected_lines": 0}
    text = _latest_process_text(directory, report)
    if text is None:
        return report
    for line in text.splitlines():
        if "chat_attachment" not in line:
            continue
        match = _ATTACHMENT_LOG_RE.search(line)
        if match is None:
            report["rejected_lines"] += 1
            continue
        item = {key: value for key, value in match.groupdict().items() if value is not None}
        report["imports"].append(item)
    return report


def chat_attachment_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    rows = [("applog", str(report.get("path") or "-"))]
    if not report.get("checked"):
        rows.append(("attachments", f"未検査（{report.get('note') or report.get('error')}）"))
        return rows
    for item in report.get("imports", [])[-10:]:
        rows.append(("attachment", " ".join(f"{key}={value}" for key, value in item.items())))
    if report.get("rejected_lines"):
        rows.append(("rejected", str(report["rejected_lines"])))
    return rows


_PROJECT_FILE_RE = re.compile(
    r"project_file action=(?P<action>read|save) outcome=(?P<outcome>ready|missing|saved|failed)"
    r"(?: kind=(?P<kind>path|parent|read|encoding|unsafe_entry|conflict|write|sync|replace|lock|lock_busy|"
    r"command_unavailable|invoke|extension|too_large))?"
    r" target=(?P<target>charter|stakeholders|other) entry=(?P<entry>desktop_editor|desktop_image)"
    r"(?: bytes=(?P<bytes>\d+))?(?:\s|$)"
)


def probe_project_files(log_dir: Path | None = None) -> dict[str, Any]:
    """Summarize bounded Desktop read/save outcomes without document text or paths."""
    directory = log_dir or app_log_dir()
    report: dict[str, Any] = {"path": str(directory), "checked": False, "operations": [], "rejected_lines": 0}
    text = _latest_process_text(directory, report)
    if text is None:
        return report
    for line in text.splitlines():
        if "project_file action=" not in line:
            continue
        match = _PROJECT_FILE_RE.search(line)
        if match is None:
            report["rejected_lines"] += 1
            continue
        report["operations"].append({key: value for key, value in match.groupdict().items() if value is not None})
    report["operations"] = report["operations"][-20:]
    return report


def project_file_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    rows = [("applog", str(report.get("path") or "-"))]
    if not report.get("checked"):
        rows.append(("project files", f"未検査（{report.get('note') or report.get('error')}）"))
        return rows
    for item in report.get("operations", []):
        rows.append(("file", " ".join(f"{key}={value}" for key, value in item.items())))
    if report.get("rejected_lines"):
        rows.append(("rejected", str(report["rejected_lines"])))
    return rows
