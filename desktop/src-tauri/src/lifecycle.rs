//! Bounded diagnostic vocabulary; no panic payload, customer paths or argv (#2414).
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    OnceLock,
};
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::Manager;

static INSTANCE: OnceLock<String> = OnceLock::new();
static LOG_READY: AtomicBool = AtomicBool::new(false);

pub fn instance() -> &'static str {
    INSTANCE.get_or_init(|| {
        std::env::var("DOGGIES_DESKTOP_INSTANCE")
            .ok()
            .filter(|s| s.len() <= 80 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-'))
            .unwrap_or_else(|| format!("{}-{}", std::process::id(), now_ms()))
    })
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}

pub fn emit(mut fields: Value) {
    fields["instance"] = json!(instance());
    fields["pid"] = json!(std::process::id());
    fields["time_ms"] = json!(now_ms());
    let line = format!("desktop_lifecycle {fields}");
    if LOG_READY.load(Ordering::Acquire) {
        log::info!("{line}");
        log::logger().flush();
    } else if let Err(e) = bootstrap_write(&line) {
        // Only the error kind; neither path nor panic payload goes to persistence.
        eprintln!("desktop_lifecycle_write_failed kind={:?}", e.kind());
    }
}

// Before Tauri setup the log plugin has no writer. This small bootstrap target lives
// in the same applog directory and uses the same 1MB x 3 rotation bound. It is only
// written before setup, so no native/launcher multi-writer rotation race exists.
fn bootstrap_write(line: &str) -> std::io::Result<()> {
    use std::{
        fs::{self, OpenOptions},
        io::Write,
        path::PathBuf,
    };
    let home = std::env::var_os("HOME").map(PathBuf::from);
    let root = if cfg!(target_os = "macos") {
        home.map(|h| h.join("Library/Logs/com.stellar-aiz.doggies"))
    } else if cfg!(target_os = "windows") {
        std::env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .map(|h| h.join("com.stellar-aiz.doggies/logs"))
    } else {
        std::env::var_os("XDG_DATA_HOME")
            .map(PathBuf::from)
            .or_else(|| home.map(|h| h.join(".local/share")))
            .map(|h| h.join("com.stellar-aiz.doggies/logs"))
    }
    .ok_or_else(|| std::io::Error::from(std::io::ErrorKind::NotFound))?;
    fs::create_dir_all(&root)?;
    // Separate process instances share this early target; protect rotation too.
    #[cfg(unix)]
    let _lock = {
        use std::os::fd::AsRawFd;
        let lock = OpenOptions::new()
            .create(true)
            .append(true)
            .open(root.join("doggies-desktop-bootstrap.lock"))?;
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
        lock
    };
    // Keep a fixed bounded bootstrap target, including across repeated failed boots.
    let path = root.join("doggies-desktop-bootstrap.log");
    if fs::metadata(&path).is_ok_and(|m| m.len() >= 1_000_000) {
        for n in (1..=3).rev() {
            let from = if n == 1 {
                path.clone()
            } else {
                root.join(format!("doggies-desktop-bootstrap.log.{}", n - 1))
            };
            let to = root.join(format!("doggies-desktop-bootstrap.log.{n}"));
            if from.exists() {
                fs::rename(from, to)?;
            }
        }
    }
    writeln!(
        OpenOptions::new().create(true).append(true).open(path)?,
        "{line}"
    )
}

pub fn install_panic_hook() {
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let payload_type = if info.payload().is::<&str>() || info.payload().is::<String>() {
            "string"
        } else {
            "opaque"
        };
        let location = info.location();
        // Compile-time source basename only; absolute build-machine paths are excluded.
        let file = location
            .and_then(|p| p.file().rsplit(['/', '\\']).next())
            .unwrap_or("unavailable");
        emit(
            json!({"source":"native", "event":"panic", "payload_type":payload_type,
            "file":file, "line":location.map(|p| p.line()), "column":location.map(|p| p.column())}),
        );
        previous(info);
    }));
    emit(
        json!({"source":"native", "event":"boot", "channel":env!("DOGGIES_BUILD_CHANNEL"), "channel_source":env!("DOGGIES_BUILD_CHANNEL_SOURCE"), "mode":if cfg!(debug_assertions) {"dev"} else {"release"},
        "bundle_id":bundle_id()}),
    );
}

/// ID of the `.app` this process runs from, read from `NSBundle` rather than config: LaunchServices
/// routes a notification click by it (#2863). `unavailable` means not obtainable; a real ID has dots.
fn bundle_id() -> String {
    #[cfg(target_os = "macos")]
    {
        objc2_foundation::NSBundle::mainBundle()
            .bundleIdentifier()
            .map(|id| id.to_string())
            .filter(|id| !id.is_empty())
            .unwrap_or_else(|| "unavailable".to_string())
    }
    #[cfg(not(target_os = "macos"))]
    {
        "unavailable".to_string()
    }
}

pub fn ready(app: &tauri::AppHandle) {
    LOG_READY.store(true, Ordering::Release);
    emit(
        json!({"source":"native", "event":"started", "channel":env!("DOGGIES_BUILD_CHANNEL"), "channel_source":env!("DOGGIES_BUILD_CHANNEL_SOURCE"), "version":app.package_info().version.to_string(),
        "mode":if cfg!(debug_assertions) {"dev"} else {"release"}}),
    );
    // Tauri has no minimized/visibility event on every platform. Sample once a second,
    // emit only changes, and end this foreground-owned thread when the app exits.
    let handle = app.clone();
    std::thread::spawn(move || {
        let mut states = std::collections::HashMap::new();
        while LOG_READY.load(Ordering::Acquire) {
            let windows = handle.webview_windows();
            states.retain(|label, _| windows.contains_key(label));
            for (label, window) in windows {
                let state = (window.is_visible().ok(), window.is_minimized().ok());
                if states.get(&label) != Some(&state) {
                    window_event(&window, "window_state");
                    states.insert(label, state);
                }
            }
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
    });
}

pub fn label(label: &str) -> &str {
    match label {
        "main" => "main",
        "settings" => "settings",
        _ => "other",
    }
}

pub fn window_event<R: tauri::Runtime>(window: &tauri::WebviewWindow<R>, event: &str) {
    emit(
        json!({"source":"native", "event":event, "window":label(window.label()),
        "visible":window.is_visible().ok(), "minimized":window.is_minimized().ok()}),
    );
}

/// Where a webview loads from and whether it finished; origin only, never path or query (#2728).
pub fn page_load_fields(window: &str, finished: bool, url: &tauri::Url) -> Value {
    json!({"source":"native", "event":"page_load", "window":label(window),
    "phase":if finished {"finished"} else {"started"}, "origin":url.origin().ascii_serialization()})
}

pub fn exit() {
    emit(json!({"source":"native", "event":"exit"}));
    LOG_READY.store(false, Ordering::Release);
}

/// Renderer IPC is not a trusted free-form diagnostic sink.
pub fn renderer_fields(raw: Value) -> Option<Value> {
    let object = raw.as_object()?;
    let event = object.get("event")?.as_str()?;
    if !matches!(
        event,
        "renderer_error"
            | "renderer_rejection"
            | "child_spawn"
            | "child_close"
            | "child_error"
            | "child_kill"
            | "child_terminate"
            | "listen_session"
            | "listen_stop"
            | "listen_kill"
            | "listen_back"
            | "pane_layout"
            | "window_layout"
            | "completion_notification"
            | "connector_settings"
            | "shepherd_backend"
            | "regenerate_requested"
            | "chat_minutes"
            | "react_mentions"
            | "network_status"
            | "agent_tab"
    ) {
        return None;
    }
    let mut fields = serde_json::Map::new();
    fields.insert("event".into(), json!(event));
    for (key, value) in object {
        let valid = match key.as_str() {
            // Renderer preference / IPC facts only. Permission and delivery results are
            // native `notification` records (#2546), which the renderer cannot forge here.
            "notification_outcome" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "storage_read_failed"
                        | "listener_failed"
                        | "storage_write_failed"
                        | "broadcast_failed"
                        | "enabled"
                        | "disabled"
                        | "ipc_failed"
                        // Where a notification click led (#2605). Never the token, path or title.
                        | "activation_opened"
                        | "activation_unknown"
                        | "activation_project_missing"
                )
            }),
            // `from` / `to` are the agent tab switch ends (Issue #213); never a project.
            "agent" | "from" | "to" => value
                .as_str()
                .is_some_and(|s| matches!(s, "meeting" | "work" | "dev" | "plan")),
            // A mention watch (#177) runs as long as the app is open, so its lifetime may reach weeks.
            "duration_ms" => value.as_u64().is_some_and(|n| {
                n <= if event == "react_mentions" {
                    2_592_000_000
                } else {
                    1_000_000
                }
            }),
            "pane_mode" => value
                .as_str()
                .is_some_and(|s| matches!(s, "desktop" | "mobile")),
            "pane_id" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "project-navigation" | "project-tree" | "session-list" | "minutes-list"
                )
            }),
            "pane_action" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "restore"
                        | "restore_invalid"
                        | "storage_read_failed"
                        | "storage_write_failed"
                        | "commit"
                        | "reset"
                        | "cancel"
                        | "open"
                        | "close"
                        | "toggle"
                        | "visibility"
                        | "clamp"
                )
            }),
            "width" | "preferred_width" | "container_width" | "height" | "viewport_width"
            | "viewport_height" | "root_width" | "root_height" | "scroll_width"
            | "scroll_height" | "region_index" => value.as_u64().is_some_and(|n| n <= 1_000_000),
            // Notification-destination settings dialog (#2611): what happened and how many
            // fields, never key names, values or the project path.
            "settings_action" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "loaded" | "load_failed" | "saved" | "save_failed" | "org_unlinked"
                )
            }),
            "connector_count" | "changed_count" | "failed_count" | "fetched_count"
            | "fetch_failed_count" | "made_count" | "received_count" | "drafted_count" => {
                value.as_u64().is_some_and(|n| n <= 1_000)
            }
            // Minutes from chat (#164): what happened and how many, never dates, connector
            // names or failure text (those are in the project RunLog).
            "chat_action" => value
                .as_str()
                .is_some_and(|s| matches!(s, "list_failed" | "requested" | "finished")),
            "chat_outcome" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "completed" | "nothing_new" | "failed" | "stopped" | "no_result"
                )
            }),
            // Chat mentions (#177): the watch's start and end, the user's operations and how many,
            // never text, names, ids, connector names or failure text (those are in the RunLog).
            "mention_action" => event == "react_mentions"
                && value.as_str().is_some_and(|s| {
                    matches!(
                        s,
                        "started"
                            | "exited"
                            | "stopped"
                            | "resumed"
                            | "save_failed"
                            | "list_failed"
                            | "list_partial"
                            | "connectors_failed"
                            | "replied"
                            | "instant_on"
                            | "instant_off"
                            | "instant_save_failed"
                            | "mode_lost"
                    )
                }),
            "mode_reason" => event == "react_mentions"
                && value
                    .as_str()
                    .is_some_and(|s| matches!(s, "write_failed" | "no_reply" | "mismatch")),
            "state" => event == "react_mentions"
                && value.as_str().is_some_and(|s| {
                    matches!(
                        s,
                        "watching" | "busy" | "not_configured" | "blocked" | "retrying"
                    )
                }),
            "reply_action" => event == "react_mentions"
                && value
                    .as_str()
                    .is_some_and(|s| matches!(s, "send" | "resend" | "delivered" | "discard")),
            "ok" | "expected" | "auto_restart" | "instant" => {
                event == "react_mentions" && value.is_boolean()
            }
            "scroll_x" | "scroll_y" => value
                .as_i64()
                .is_some_and(|n| (-1_000_000..=1_000_000).contains(&n)),
            "visible" | "overflow" | "online" => value.is_boolean(),
            "child_id" => value.as_str().is_some_and(|s| {
                s.len() <= 80 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
            }),
            "session" => {
                value.is_null()
                    || value.as_str().is_some_and(|s| {
                        s.len() == 15
                            && s.bytes().enumerate().all(|(i, b)| {
                                if i == 8 {
                                    b == b'-'
                                } else {
                                    b.is_ascii_digit()
                                }
                            })
                    })
            }
            "operation" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "shepherd_listen"
                        | "shepherd_join"
                        | "shepherd_stop"
                        | "shepherd_lead"
                        | "shepherd_regenerate_minutes"
                        | "shepherd_ingest"
                        | "shepherd_chat_minutes"
                        | "shepherd_post_meeting_extras"
                        | "doberman_groom"
                )
            }),
            "llm_backend" => value
                .as_str()
                .is_some_and(|s| matches!(s, "claude" | "codex")),
            "secrets_requested" => value.is_boolean(),
            "error_kind" => value.as_str().is_some_and(|s| s == "credential"),
            "failure_stage" => value
                .as_str()
                .is_some_and(|s| matches!(s, "spawn" | "stdin_write")),
            "selected_count" | "argv_chars" | "os_error" => {
                value.as_u64().is_some_and(|n| n <= u32::MAX.into())
            }
            "reason" => value.as_str().is_some_and(|s| {
                matches!(
                    s,
                    "end_button"
                        | "stop_and_start"
                        | "force_button"
                        | "programmatic"
                        | "before_session"
                        | "sentinel"
                        // Which screen the listen_back button was pressed on (#3474).
                        | "back_while_stopping"
                        | "back_while_post"
                )
            }),
            "error_type" => value
                .as_str()
                .is_some_and(|s| matches!(s, "error" | "string" | "opaque" | "resource")),
            "file" => value.as_str().is_some_and(|s| {
                matches!(s, "app_source" | "app_bundle" | "external" | "unavailable")
            }),
            "child_pid" | "code" | "signal" | "line" | "column" => {
                value.is_null()
                    || value
                        .as_i64()
                        .is_some_and(|n| (-2_147_483_648..=2_147_483_647).contains(&n))
            }
            _ => false,
        };
        if valid {
            fields.insert(key.clone(), value.clone());
        }
    }
    Some(Value::Object(fields))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn page_load_keeps_origin_only() {
        let url = tauri::Url::parse("http://localhost:5173/index.html?window=settings#x").unwrap();
        assert_eq!(
            page_load_fields("settings", false, &url),
            json!({"source":"native", "event":"page_load", "window":"settings", "phase":"started", "origin":"http://localhost:5173"})
        );
        let bundled = tauri::Url::parse("tauri://localhost/index.html?window=settings").unwrap();
        assert_eq!(
            page_load_fields("settings", true, &bundled)["phase"],
            "finished"
        );
        assert_eq!(page_load_fields("x", true, &bundled)["window"], "other");
    }
    #[test]
    fn pane_diagnostics_allow_bounded_values_only() {
        let safe = renderer_fields(json!({"event":"pane_layout", "pane_id":"session-list", "pane_action":"clamp", "width":222, "preferred_width":224, "container_width":960, "visible":true, "storage":"secret", "message":"secret"})).unwrap();
        assert_eq!(safe["pane_id"], "session-list");
        assert_eq!(safe["pane_action"], "clamp");
        assert_eq!(safe["width"], 222);
        assert!(safe.get("storage").is_none() && safe.get("message").is_none());
        let invalid = renderer_fields(json!({"event":"pane_layout", "pane_id":"client/path", "pane_action":"exception-secret", "width":-1, "preferred_width":1000001, "container_width":"960"})).unwrap();
        assert_eq!(invalid, json!({"event":"pane_layout"}));
    }

    #[test]
    fn renderer_agent_tab_keeps_valid_fields_only() {
        assert_eq!(
            renderer_fields(json!({"event":"agent_tab", "from":"meeting", "to":"plan", "duration_ms":0,
                "project":"/client/a", "project_name":"A", "message":"secret"}))
            .unwrap(),
            json!({"event":"agent_tab", "from":"meeting", "to":"plan", "duration_ms":0})
        );
        assert_eq!(
            renderer_fields(json!({"event":"agent_tab", "from":"meeting", "to":"work", "duration_ms":1_000_000})).unwrap(),
            json!({"event":"agent_tab", "from":"meeting", "to":"work", "duration_ms":1_000_000})
        );
        for bad in [json!(-1), json!(1.5), json!("120"), json!(1_000_001)] {
            assert_eq!(
                renderer_fields(json!({"event":"agent_tab", "from":"/client/a", "to":"plan", "duration_ms":bad})).unwrap(),
                json!({"event":"agent_tab", "to":"plan"})
            );
        }
        assert_eq!(
            renderer_fields(json!({"event":"agent_tab", "from":"husky", "to":"Client A", "duration_ms":12})).unwrap(),
            json!({"event":"agent_tab", "duration_ms":12})
        );
    }

    #[test]
    fn renderer_window_geometry_is_numeric_only() {
        let safe = renderer_fields(json!({"event":"window_layout", "height":640,
            "viewport_height":640, "root_height":800, "scroll_y":-5,
            "overflow":true, "region_index":0, "scroll_height":1500,
            "element":"customer-secret", "scroll_x":1000001, "width":"secret"}))
        .unwrap();
        assert_eq!(
            safe,
            json!({"event":"window_layout", "height":640,
            "viewport_height":640, "root_height":800, "scroll_y":-5,
            "overflow":true, "region_index":0, "scroll_height":1500})
        );
    }

    #[test]
    fn network_status_keeps_the_boolean_only() {
        assert_eq!(
            renderer_fields(json!({"event":"network_status", "online":false, "ssid":"secret"})).unwrap(),
            json!({"event":"network_status", "online":false})
        );
        assert_eq!(
            renderer_fields(json!({"event":"network_status", "online":"offline"})).unwrap(),
            json!({"event":"network_status"})
        );
    }

    #[test]
    fn regenerate_request_keeps_session_only() {
        assert_eq!(
            renderer_fields(json!({"event":"regenerate_requested", "session":"20261030-110922", "control":"secret", "project":"/client"})).unwrap(),
            json!({"event":"regenerate_requested", "session":"20261030-110922"})
        );
        assert_eq!(
            renderer_fields(json!({"event":"regenerate_requested", "session":"not-a-session"})).unwrap(),
            json!({"event":"regenerate_requested"})
        );
    }

    #[test]
    fn listen_back_keeps_session_and_screen_only() {
        for reason in ["back_while_stopping", "back_while_post"] {
            assert_eq!(
                renderer_fields(json!({"event":"listen_back", "session":"20261125-100000", "reason":reason, "project":"/client"})).unwrap(),
                json!({"event":"listen_back", "session":"20261125-100000", "reason":reason})
            );
        }
        assert_eq!(
            renderer_fields(json!({"event":"listen_back", "session":null, "reason":"secret-reason"})).unwrap(),
            json!({"event":"listen_back", "session":null})
        );
    }

    #[test]
    fn chat_minutes_keeps_outcome_and_counts_only() {
        for outcome in ["completed", "nothing_new", "failed", "stopped", "no_result"] {
            let sent = json!({"event":"chat_minutes", "chat_action":"finished", "chat_outcome":outcome, "fetched_count":1, "fetch_failed_count":0, "made_count":2, "failed_count":0, "code":0});
            assert_eq!(renderer_fields(sent.clone()).unwrap(), sent);
        }
        for action in ["list_failed", "requested"] {
            assert_eq!(
                renderer_fields(json!({"event":"chat_minutes", "chat_action":action, "connector":"secret", "date":"2026-12-12"})).unwrap(),
                json!({"event":"chat_minutes", "chat_action":action})
            );
        }
        let backend = json!({"event":"shepherd_backend", "operation":"shepherd_chat_minutes", "llm_backend":"claude", "secrets_requested":true});
        assert_eq!(renderer_fields(backend.clone()).unwrap(), backend);
    }

    #[test]
    fn react_mentions_keep_actions_states_counts_and_time_only() {
        for state in ["watching", "busy", "not_configured", "blocked", "retrying"] {
            let sent = json!({"event":"react_mentions", "mention_action":"exited", "expected":false, "state":state, "code":1, "duration_ms":2_592_000_000_u64, "received_count":3, "drafted_count":2, "failed_count":1});
            assert_eq!(renderer_fields(sent.clone()).unwrap(), sent);
        }
        let started = json!({"event":"react_mentions", "mention_action":"started", "llm_backend":"codex", "auto_restart":true, "instant":true});
        assert_eq!(renderer_fields(started.clone()).unwrap(), started);
        for action in ["stopped", "resumed", "save_failed", "list_failed", "list_partial", "connectors_failed", "instant_on", "instant_off", "instant_save_failed"] {
            let sent = json!({"event":"react_mentions", "mention_action":action});
            assert_eq!(renderer_fields(sent.clone()).unwrap(), sent);
        }
        for reason in ["write_failed", "no_reply", "mismatch"] {
            let lost = json!({"event":"react_mentions", "mention_action":"mode_lost", "mode_reason":reason});
            assert_eq!(renderer_fields(lost.clone()).unwrap(), lost);
        }
        for reply in ["send", "resend", "delivered", "discard"] {
            let kept = json!({"event":"react_mentions", "mention_action":"replied", "reply_action":reply, "ok":true, "duration_ms":900});
            let mut sent = kept.clone();
            sent["text"] = json!("secret");
            sent["connector"] = json!("secret");
            sent["id"] = json!("secret");
            sent["message"] = json!("secret");
            assert_eq!(renderer_fields(sent).unwrap(), kept);
        }
        // Unknown words, a lifetime over 30 days and the mention words on other events are dropped.
        assert_eq!(
            renderer_fields(json!({"event":"react_mentions", "mention_action":"checked", "state":"secret", "reply_action":"post", "mode_reason":"secret", "duration_ms":2_592_000_001_u64})).unwrap(),
            json!({"event":"react_mentions"})
        );
        assert_eq!(
            renderer_fields(json!({"event":"agent_tab", "mention_action":"started", "state":"watching", "ok":true, "instant":true, "mode_reason":"no_reply", "duration_ms":1_000_001})).unwrap(),
            json!({"event":"agent_tab"})
        );
    }

    #[test]
    fn renderer_excludes_arbitrary_content_and_spoofed_identity() {
        let fields = renderer_fields(json!({"event":"renderer_error", "message":"secret-question", "file":"/client/secret", "session":"secret-session", "instance":"spoof", "source":"native", "code":7, "line":3})).unwrap();
        assert_eq!(
            fields,
            json!({"event":"renderer_error", "code":7, "line":3})
        );
        assert!(renderer_fields(json!({"event":"panic"})).is_none());
        assert_eq!(
            renderer_fields(json!({"event":"connector_settings", "settings_action":"save_failed", "connector_count":2, "changed_count":3, "failed_count":1, "key":"connectors.x.token", "value":"secret", "project":"/client"})).unwrap(),
            json!({"event":"connector_settings", "settings_action":"save_failed", "connector_count":2, "changed_count":3, "failed_count":1})
        );
        assert_eq!(
            renderer_fields(json!({"event":"connector_settings", "settings_action":"leaked-value", "changed_count":1001})).unwrap(),
            json!({"event":"connector_settings"})
        );
        assert_eq!(
            renderer_fields(json!({"event":"completion_notification", "notification_outcome":"ipc_failed", "agent":"work", "project":"secret"})).unwrap(),
            json!({"event":"completion_notification", "notification_outcome":"ipc_failed", "agent":"work"})
        );
        assert_eq!(
            renderer_fields(json!({"event":"shepherd_backend", "operation":"shepherd_ingest", "llm_backend":"codex", "secrets_requested":false, "project":"/client", "secret":"token"})).unwrap(),
            json!({"event":"shepherd_backend", "operation":"shepherd_ingest", "llm_backend":"codex", "secrets_requested":false})
        );
        assert_eq!(
            renderer_fields(json!({"event":"child_error", "operation":"doberman_groom", "failure_stage":"spawn", "selected_count":1062, "argv_chars":40000, "os_error":206, "ids":["selected"]})).unwrap(),
            json!({"event":"child_error", "operation":"doberman_groom", "failure_stage":"spawn", "selected_count":1062, "argv_chars":40000, "os_error":206})
        );
        for outcome in [
            "activation_opened",
            "activation_unknown",
            "activation_project_missing",
        ] {
            assert_eq!(
                renderer_fields(json!({"event":"completion_notification", "notification_outcome":outcome, "agent":"work", "token":"t", "title":"secret"})).unwrap(),
                json!({"event":"completion_notification", "notification_outcome":outcome, "agent":"work"})
            );
        }
        // The renderer cannot claim a delivery or a permission state: those words are native's.
        assert_eq!(
            renderer_fields(json!({"event":"completion_notification", "notification_outcome":"sent", "agent":"work", "permission":"granted", "outcome":"accepted"})).unwrap(),
            json!({"event":"completion_notification", "agent":"work"})
        );
        assert!(renderer_fields(
            json!({"event":"notification", "stage":"send", "outcome":"accepted"})
        )
        .is_none());
    }
    #[test]
    fn panic_fixture() {
        if std::env::var_os("DOGGIES_PANIC_FIXTURE").is_some() {
            install_panic_hook();
            panic!("must-not-persist-meeting-secret");
        }
    }
    #[test]
    #[cfg(target_os = "macos")]
    fn early_panic_is_persistent_without_payload_and_previous_hook_runs() {
        let root =
            std::env::temp_dir().join(format!("doggies-panic-fixture-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let output = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "lifecycle::tests::panic_fixture", "--nocapture"])
            .env("HOME", &root)
            .env("DOGGIES_PANIC_FIXTURE", "1")
            .output()
            .unwrap();
        assert!(!output.status.success());
        let text = std::fs::read_to_string(
            root.join("Library/Logs/com.stellar-aiz.doggies/doggies-desktop-bootstrap.log"),
        )
        .unwrap();
        assert!(text.contains("\"event\":\"panic\""));
        assert!(text.contains("\"file\":\"lifecycle.rs\""));
        assert!(!text.contains("must-not-persist-meeting-secret"));
        assert!(String::from_utf8_lossy(&output.stderr).contains("must-not-persist-meeting-secret"));
        std::fs::remove_dir_all(root).unwrap();
    }
}
