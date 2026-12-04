// 共通の画面に出す PDF の入口（#3140 / #3337）。PDF はこの入口からしか読めない（`fsread::read_project_preview`
// は PDF を扱わない）ので、どの PDF も無害化のレイヤー（`pdf_guard::prepare`）を必ず通る。
//
// 無害化の中身は、同梱の doggies の `file sanitize-pdf`（同梱の pdfium で作り直す。`src/doggies/services/pdf_sanitize.py`）。
// project の中のファイルは doggies に直接読ませず、ここで読んだバイト列を OS の一時フォルダに書いて渡し、
// 結果も一時フォルダから読んで、読んだら一時フォルダごと消す。doggies は project を RunLog の置き場所にだけ使う。
//
// 返すのは 1 行の JSON（`pdf_guard::PdfView`）と改行に続く PDF のバイト列。PDF のバイト列は大きいので
// JSON に入れず、生のまま返す（`tauri::ipc::Response`）。
//
// 記録: `pdf_preview action=prepare view=… reason=… found=…`（ファイル名は残さない。`target` は既存の分類）。

use std::path::{Path, PathBuf};
use std::process::{Command as StdCommand, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use crate::core_command::{canonical_project, doggies_command};
use crate::fsread::{read_project_pdf_bytes, target_label, FileFailure};
use crate::pdf_guard::{prepare, PdfView};

/// 無害化を待つ上限。pdfium の作り直しは試した範囲で 300 ページでも 1 秒未満、doggies の起動は 1 秒未満。
const SANITIZE_TIMEOUT: Duration = Duration::from_secs(60);

static WORK_ID: AtomicU64 = AtomicU64::new(0);

#[tauri::command]
pub async fn read_project_pdf(
    app: tauri::AppHandle,
    project_dir: String,
    rel_path: String,
    repo_root: String,
) -> Result<tauri::ipc::Response, FileFailure> {
    let target = target_label(&rel_path);
    let data = read_project_pdf_bytes(&project_dir, &rel_path)?;
    let started = Instant::now();
    let (view, bytes) = prepare(data, |input| {
        let app = app.clone();
        let project_dir = project_dir.clone();
        let repo_root = repo_root.clone();
        async move {
            tauri::async_runtime::spawn_blocking(move || {
                sanitize_with_core(&app, &project_dir, &repo_root, &input)
            })
            .await
            .map_err(|_| "join_failed".to_string())?
        }
    })
    .await;
    log_view(&view, target, started.elapsed());
    let mut header = serde_json::to_vec(&view).map_err(|e| FileFailure::new("encode", e))?;
    header.push(b'\n');
    header.extend(bytes);
    Ok(tauri::ipc::Response::new(header))
}

fn log_view(view: &PdfView, target: &str, elapsed: Duration) {
    let found = |found: &std::collections::BTreeMap<String, usize>| {
        found
            .iter()
            .map(|(name, count)| format!("{name}:{count}"))
            .collect::<Vec<_>>()
            .join(",")
    };
    let ms = elapsed.as_millis();
    match view {
        PdfView::NotPdf { reason } => log::warn!(
            "pdf_preview action=prepare view=not_pdf reason={reason} target={target} ms={ms}"
        ),
        PdfView::AsIs => log::info!("pdf_preview action=prepare view=as_is target={target} ms={ms}"),
        PdfView::Sanitized { found: f } => log::info!(
            "pdf_preview action=prepare view=sanitized target={target} found={} ms={ms}",
            found(f)
        ),
        PdfView::NeedsConsent { reason, found: f } => log::warn!(
            "pdf_preview action=prepare view=needs_consent reason={reason} target={target} found={} ms={ms}",
            found(f)
        ),
    }
}

/// 一時フォルダを作り、`in.pdf` を書いて doggies に作り直させ、`out.pdf` を読む。失敗は短い理由で返す。
fn sanitize_with_core(
    app: &tauri::AppHandle,
    project_dir: &str,
    repo_root: &str,
    input: &[u8],
) -> Result<Vec<u8>, String> {
    let project = canonical_project(project_dir).map_err(|_| "project".to_string())?;
    let work = std::env::temp_dir().join(format!(
        "doggies-pdf-{}-{}",
        std::process::id(),
        WORK_ID.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir(&work).map_err(|_| "temp_dir".to_string())?;
    let result = run_core(app, &project, repo_root, &work, input);
    if let Err(e) = std::fs::remove_dir_all(&work) {
        log::warn!("pdf_preview action=cleanup outcome=failed error={e}");
    }
    result
}

fn run_core(
    app: &tauri::AppHandle,
    project: &str,
    repo_root: &str,
    work: &Path,
    input: &[u8],
) -> Result<Vec<u8>, String> {
    let source: PathBuf = work.join("in.pdf");
    let output: PathBuf = work.join("out.pdf");
    std::fs::write(&source, input).map_err(|_| "temp_write".to_string())?;
    let args = vec![
        "file".to_string(),
        "sanitize-pdf".to_string(),
        project.to_string(),
        source.to_string_lossy().into_owned(),
        "--output".to_string(),
        output.to_string_lossy().into_owned(),
    ];
    let mut command: StdCommand = doggies_command(app, repo_root, args)?.into();
    command
        .current_dir(project)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command.spawn().map_err(|e| {
        log::warn!("pdf_preview action=spawn outcome=failed error={e}");
        "spawn_failed".to_string()
    })?;
    let deadline = Instant::now() + SANITIZE_TIMEOUT;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(50)),
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err("timeout".into());
            }
            Err(_) => return Err("wait_failed".into()),
        }
    };
    let stdout = child
        .stdout
        .take()
        .map(|mut s| {
            let mut text = String::new();
            let _ = std::io::Read::read_to_string(&mut s, &mut text);
            text
        })
        .unwrap_or_default();
    if !status.success() {
        // doggies は最後の行に {"outcome": "failed", "kind": "..."} を出す。理由はそこから取る。
        let kind = stdout
            .lines()
            .rev()
            .find_map(|line| serde_json::from_str::<serde_json::Value>(line).ok())
            .and_then(|v| v.get("kind").and_then(|k| k.as_str()).map(str::to_string))
            .unwrap_or_else(|| format!("exit_{}", status.code().unwrap_or(-1)));
        return Err(kind);
    }
    std::fs::read(&output).map_err(|_| "output_missing".to_string())
}
