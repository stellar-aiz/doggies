// release ビルドでも `tauri_plugin_log`（`lib.rs` の setup）が書き込む OS 標準の
// アプリケーションログディレクトリを、フロントエンドへ公開する（#1744）。
//
// エラー表示（`turn-error-notice.tsx`）から「アプリログを開く」ボタンで呼び、
// `lib/reveal.ts::openInFileManager` に渡して OS のファイルマネージャで開く。
// RunLog（プロジェクト内 `.doggies/logs/`）は projectDir から相対パスで組み立てられるため
// custom command は不要だが、アプリログのパスは OS ごとに異なる（macOS:
// `~/Library/Logs/{bundleIdentifier}` 等）ため `tauri::Manager::path()` 経由で解決する。

use tauri::Manager;

#[tauri::command]
pub fn app_log_dir(app: tauri::AppHandle) -> Result<String, String> {
    app.path()
        .app_log_dir()
        .map(|p| p.to_string_lossy().into_owned())
        .map_err(|e| e.to_string())
}

/// フロントエンドから 1 行をアプリログへ書く（#1763）。
///
/// doggies CLI の stderr（`lib/doggies.ts::spawnDoggies`）を捨てずに残すための口。
/// stderr には `--json` 実行時に退避された人間向け出力（#945）と、click が出す
/// `Error: ...` が流れる。**「ログフォルダを開く」ボタンで開発者が受け取れるのは
/// このファイルだけ**（confined 再実行より前に落ちると、プロジェクト内の RunLog は
/// 1 行も書かれないまま終わる）。
///
/// `tauri_plugin_log` の JS 側パッケージ（`@tauri-apps/plugin-log`）は依存に入って
/// いないため、`app_log_dir` と同じくこのモジュールの custom command として提供する
/// （新規 npm 依存とバージョン整合の保守を増やさない）。
#[tauri::command]
pub fn app_log_write(window: tauri::Window, message: String) {
    if let Some(json) = message.strip_prefix("desktop_lifecycle ") {
        if let Ok(mut fields) = serde_json::from_str::<serde_json::Value>(json) {
            if let Some(safe) = crate::lifecycle::renderer_fields(fields.clone()) {
                fields = safe;
                fields["window"] = serde_json::json!(crate::lifecycle::label(window.label()));
                fields["source"] = serde_json::json!("renderer");
                crate::lifecycle::emit(fields);
                return;
            }
        }
        log::warn!("desktop_lifecycle_rejected reason=invalid_json");
        return;
    }
    if let Some(json) = message.strip_prefix("project_file ") {
        match tree_timing_line(json) {
            Some((true, line)) => log::info!("{line}"),
            Some((false, line)) => log::warn!("{line}"),
            None => log::warn!("project_file_rejected reason=invalid_json"),
        }
        return;
    }
    // 出所不明の外部プロセス出力なので warn 固定。既定の level filter（Info）を通り、
    // 正常系の情報ログと区別できる。
    log::warn!("{message}");
}

/// プロジェクトツリーの画面側の所要時間（#1656）を、`fsread::list_project_dir` と同じ
/// `project_file ... entry=desktop_tree` の 1 行にする。決まった語と数だけを通し、
/// 案件名・ファイル名・エラー本文は載せない。戻り値の bool は正常（info）か否か。
fn tree_timing_line(json: &str) -> Option<(bool, String)> {
    let fields: serde_json::Value = serde_json::from_str(json).ok()?;
    let action = fields["action"]
        .as_str()
        .filter(|s| matches!(*s, "render" | "full_list"))?;
    let outcome = fields["outcome"]
        .as_str()
        .filter(|s| matches!(*s, "ready" | "failed" | "stale"))?;
    let elapsed_ms = fields["elapsed_ms"].as_u64()?;
    let mut line = format!(
        "project_file action={action} outcome={outcome} entry=desktop_tree elapsed_ms={elapsed_ms}"
    );
    if let Some(entries) = fields["entries"].as_u64() {
        line.push_str(&format!(" entries={entries}"));
    }
    if let Some(kind) = fields["kind"].as_str().filter(|s| {
        matches!(
            *s,
            "path" | "missing" | "not_directory" | "outside_project" | "read" | "cli" | "ipc"
        )
    }) {
        line.push_str(&format!(" kind={kind}"));
    }
    Some((outcome == "ready", line))
}

#[cfg(test)]
mod tests {
    use super::tree_timing_line;

    #[test]
    fn tree_timing_keeps_fixed_words_and_numbers_only() {
        let (ok, line) = tree_timing_line(
            r#"{"action":"render","outcome":"ready","elapsed_ms":412,"entries":7,"project":"ClientX"}"#,
        )
        .unwrap();
        assert!(ok);
        assert_eq!(
            line,
            "project_file action=render outcome=ready entry=desktop_tree elapsed_ms=412 entries=7"
        );
        let (ok, line) = tree_timing_line(
            r#"{"action":"full_list","outcome":"failed","elapsed_ms":9,"kind":"C:/Users/x/ClientX"}"#,
        )
        .unwrap();
        assert!(!ok);
        assert!(!line.contains("ClientX") && !line.contains("kind="));
        assert!(
            tree_timing_line(r#"{"action":"secret","outcome":"ready","elapsed_ms":1}"#).is_none()
        );
        assert!(tree_timing_line("not json").is_none());
    }
}
