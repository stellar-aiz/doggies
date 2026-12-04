//! Rust が所有する doggies の起動（ハスキー chat #2121）で共有する部品。
//!
//! renderer 側 `spawnDoggies` と同じ分岐（dev はソースツリーを uv で、配布ビルドは同梱 doggies
//! core を直接）を Rust で組む。Rust から spawn するので shell plugin の `$RESOURCE` 展開を
//! 通らず、同梱 core の場所はここで resource_dir から引く。
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::Manager;
use tauri_plugin_shell::process::Command;
use tauri_plugin_shell::ShellExt;

pub(crate) fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

/// プロジェクトの絶対パスを正規化する（registry のキーと子の cwd に使う）。
pub(crate) fn canonical_project(path: &str) -> Result<String, String> {
    let path = std::fs::canonicalize(path).map_err(|e| e.to_string())?;
    if !path.is_dir() {
        return Err("project must be a directory".into());
    }
    Ok(path.to_string_lossy().into_owned())
}

/// `doggies <args>` の Command（env・cwd は呼び出し側が足す）。
pub(crate) fn doggies_command(
    app: &tauri::AppHandle,
    repo_root: &str,
    args: Vec<String>,
) -> Result<Command, String> {
    let shell = app.shell();
    Ok(if cfg!(debug_assertions) {
        // renderer の REPO_ROOT は既定で相対パス（`../..`）。呼び出し側が子の cwd をプロジェクトへ
        // 移しても同じ repo を指すよう、アプリの cwd を基準に絶対パスへ直してから渡す。
        let repo_root = std::fs::canonicalize(repo_root)
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_else(|_| repo_root.to_string());
        shell
            .command("uv")
            .args(["run", "--project", &repo_root, "doggies"])
            .args(args)
    } else {
        let name = if cfg!(windows) {
            "doggies.exe"
        } else {
            "doggies"
        };
        shell
            .command(
                app.path()
                    .resource_dir()
                    .map_err(|e| e.to_string())?
                    .join("doggies-core")
                    .join(name),
            )
            .args(args)
    })
}
