// 録音中の shepherd listen/join を、アプリ終了時に graceful 停止させるための台帳（#2873）。
//
// 録音の子プロセスを起動して握るのは renderer（`lib/shepherd.ts`）で、Rust は録音の存在を
// 知らない。そのままアプリを終了すると録音の子だけが残り、画面から止められなくなる。
// renderer が `listen_started` で受け取った（プロジェクトのパス, セッション ID）をここへ
// 登録し、子プロセスが**終了した時点**（`onClose`）で解除する。停止ボタンの時点では解除
// しない: 停止後も同じプロセスが議事録生成まで走るため。
//
// アプリ終了時（`RunEvent::Exit`）は、登録が残っている全件へ `listen-host.stop` を直接作って
// 停止を要求する。終了の最中にコマンドを起動して待てないため、「desktop は CLI 経由に一本化する」
// 既存の取り決め（`lib/shepherd.ts::requestListenStop`）の例外をこの 1 箇所に限って認める。
// 検証は `request_listen_stop`（src/doggies/commands/shepherd/listen_ipc.py）と同じ:
// セッションのパスがプロジェクトの `.doggies/sessions` 配下で、ディレクトリが存在すること。

use std::collections::HashMap;
use std::fs::OpenOptions;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// `listen_ipc.HOST_STOP_SENTINEL_FILENAME` と同じ名前。
const HOST_STOP_SENTINEL_FILENAME: &str = "listen-host.stop";
const SESSIONS_DIR: [&str; 2] = [".doggies", "sessions"];

struct ListenSession {
    project_dir: String,
    session_ts: String,
}

/// child_id（renderer が録音ごとに振る UUID）→ 録音セッション。
#[derive(Default)]
pub struct ListenRegistry(Mutex<HashMap<String, ListenSession>>);

#[tauri::command]
pub fn register_listen_session(
    state: tauri::State<'_, ListenRegistry>,
    child_id: String,
    project_dir: String,
    session_ts: String,
) -> Result<(), String> {
    log::info!("listen session registered child_id={child_id} session={session_ts}");
    state
        .0
        .lock()
        .map_err(|e| e.to_string())?
        .insert(child_id, ListenSession { project_dir, session_ts });
    Ok(())
}

/// 録音の子プロセスが終了したときに呼ぶ（冪等）。
#[tauri::command]
pub fn unregister_listen_session(
    state: tauri::State<'_, ListenRegistry>,
    child_id: String,
) -> Result<(), String> {
    let removed = state.0.lock().map_err(|e| e.to_string())?.remove(&child_id);
    log::info!(
        "listen session unregistered child_id={child_id} was_registered={}",
        removed.is_some()
    );
    Ok(())
}

/// アプリ終了時: 登録が残っている全録音へ停止を要求する。成否は 1 件ずつログに残す。
pub fn shutdown(state: &ListenRegistry) {
    let sessions: Vec<(String, String, String)> = match state.0.lock() {
        Ok(map) => map
            .iter()
            .map(|(id, s)| (id.clone(), s.project_dir.clone(), s.session_ts.clone()))
            .collect(),
        Err(e) => {
            log::error!("listen registry lock poisoned at exit: {e}");
            return;
        }
    };
    log::info!("listen shutdown: {} registered session(s)", sessions.len());
    for (child_id, project_dir, session_ts) in sessions {
        match request_listen_stop(Path::new(&project_dir), &session_ts) {
            Ok(sentinel) => log::info!(
                "listen stop requested by app exit child_id={child_id} session={session_ts} sentinel={}",
                sentinel.display()
            ),
            Err(reason) => log::error!(
                "listen stop request by app exit failed child_id={child_id} session={session_ts} reason={reason}"
            ),
        }
    }
}

/// host 停止センチネルを作る。セッションのパスがプロジェクトの `.doggies/sessions` 配下で
/// なければ、またはディレクトリが無ければ、何も作らず理由を返す。
fn request_listen_stop(project_dir: &Path, session_ts: &str) -> Result<PathBuf, String> {
    let project = project_dir
        .canonicalize()
        .map_err(|e| format!("project dir unavailable: {e}"))?;
    let sessions_root = SESSIONS_DIR
        .iter()
        .fold(project.clone(), |p, part| p.join(part))
        .canonicalize()
        .map_err(|e| format!("sessions dir unavailable: {e}"))?;
    if !sessions_root.starts_with(&project) {
        return Err("sessions dir is outside the project".to_string());
    }
    let session_dir = sessions_root
        .join(session_ts)
        .canonicalize()
        .map_err(|e| format!("session dir unavailable: {e}"))?;
    if session_dir == sessions_root || !session_dir.starts_with(&sessions_root) {
        return Err(format!("session-ts is invalid: {session_ts:?}"));
    }
    if !session_dir.is_dir() {
        return Err(format!("session dir is not a directory: {}", session_dir.display()));
    }
    let sentinel = session_dir.join(HOST_STOP_SENTINEL_FILENAME);
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(&sentinel)
        .map_err(|e| format!("cannot create stop sentinel: {e}"))?;
    Ok(sentinel)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn project(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("doggies-listen-registry-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join(".doggies/sessions/20261029-150043")).unwrap();
        dir
    }

    fn registry(entries: &[(&str, &Path, &str)]) -> ListenRegistry {
        let reg = ListenRegistry::default();
        for (id, dir, ts) in entries {
            reg.0.lock().unwrap().insert(
                id.to_string(),
                ListenSession { project_dir: dir.to_string_lossy().into_owned(), session_ts: ts.to_string() },
            );
        }
        reg
    }

    fn sentinel(dir: &Path, ts: &str) -> PathBuf {
        dir.join(".doggies/sessions").join(ts).join(HOST_STOP_SENTINEL_FILENAME)
    }

    #[test]
    fn shutdown_stops_registered_sessions() {
        let dir = project("registered");
        shutdown(&registry(&[("a", &dir, "20261029-150043")]));
        assert!(sentinel(&dir, "20261029-150043").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn shutdown_skips_unregistered_sessions() {
        let dir = project("unregistered");
        let reg = registry(&[("a", &dir, "20261029-150043")]);
        reg.0.lock().unwrap().remove("a");
        shutdown(&reg);
        assert!(!sentinel(&dir, "20261029-150043").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn registration_survives_until_unregistered() {
        // 停止ボタンは解除しない（停止後も議事録生成まで同じプロセスが走る）。解除は子の終了だけ。
        let dir = project("survives");
        let reg = registry(&[("a", &dir, "20261029-150043")]);
        assert!(reg.0.lock().unwrap().contains_key("a"));
        shutdown(&reg);
        assert!(reg.0.lock().unwrap().contains_key("a"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_session_outside_project() {
        let dir = project("escape");
        let outside = std::env::temp_dir().join(format!("doggies-listen-outside-{}", std::process::id()));
        fs::create_dir_all(&outside).unwrap();
        for ts in ["../../..", "..", "", "../../../doggies-listen-outside-x"] {
            assert!(request_listen_stop(&dir, ts).is_err(), "{ts:?} should be rejected");
        }
        assert!(!outside.join(HOST_STOP_SENTINEL_FILENAME).exists());
        let _ = fs::remove_dir_all(&dir);
        let _ = fs::remove_dir_all(&outside);
    }

    #[test]
    fn rejects_missing_session_dir_without_creating_anything() {
        let dir = project("missing");
        assert!(request_listen_stop(&dir, "20990101-000000").is_err());
        assert!(!dir.join(".doggies/sessions/20990101-000000").exists());
        let _ = fs::remove_dir_all(&dir);
    }
}
