// 議事録ワンクリック表示（#1045）のための read/write ファイル primitive。
//
// desktop はバックエンドサーバを持たず外部 I/O を doggies subprocess に一本化しているが
// （CLAUDE.md）、「既存 .md を 1 枚読む/書く」ためだけに Python プロセスを spawn するのは
// 過剰なため、secrets（#951）と同じ「Rust 側でしか実装できない/しない機能の custom
// command」として最小の read/write primitive を置く。write は「project 内の任意テキストを
// 安全に書く」1 primitive に集約し、delete/move/list は持たない（#1113。現用途に無く、
// SharePoint ルールの削除/上書き禁止文化とも整合）。

use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

use cap_std::ambient_authority;
use cap_std::fs::{Dir, OpenOptions as DirOpenOptions};
use serde::{Deserialize, Serialize};

static TEMP_ID: AtomicU64 = AtomicU64::new(0);

#[derive(Serialize, Debug)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum EditRead {
    Ready { text: String },
    Missing,
}

#[derive(Serialize, Debug)]
pub struct FileFailure {
    kind: &'static str,
    message: String,
}

impl FileFailure {
    pub(crate) fn new(kind: &'static str, error: impl std::fmt::Display) -> Self {
        Self {
            kind,
            message: error.to_string(),
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "status", content = "text", rename_all = "snake_case")]
pub enum ExpectedFile {
    Ready(String),
    Missing,
}

/// 作業の移動先候補を確認する。大きい成果物も、この段階では内容を読まない。
#[tauri::command]
pub fn project_entry_exists(project_dir: String, rel_path: String) -> Result<bool, FileFailure> {
    let project = Dir::open_ambient_dir(project_dir, ambient_authority())
        .map_err(|e| FileFailure::new("path", e))?;
    match project.symlink_metadata(rel_path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(FileFailure::new("path", e)),
    }
}

/// `project_dir` の開いたディレクトリから相対パスを読む。
#[tauri::command]
pub fn read_project_file(project_dir: String, rel_path: String) -> Result<String, String> {
    let project = Dir::open_ambient_dir(project_dir, ambient_authority())
        .map_err(|e| format!("project_dir: {e}"))?;
    let mut file = project
        .open(&rel_path)
        .map_err(|e| format!("{rel_path}: {e}"))?;
    let mut text = String::new();
    file.read_to_string(&mut text)
        .map_err(|e| format!("{rel_path}: {e}"))?;
    Ok(text)
}

/// クラウド上の目次や文書の取得中もウィンドウを操作できるよう、同期 I/O を別スレッドに渡す。
/// 不在と読み取り失敗は区別し、失敗を空本文にしない。
#[tauri::command]
pub async fn read_project_file_for_edit(
    project_dir: String,
    rel_path: String,
) -> Result<EditRead, FileFailure> {
    let target = target_label(&rel_path);
    let result = tauri::async_runtime::spawn_blocking(move || {
        read_project_file_for_edit_inner(&project_dir, &rel_path)
    })
    .await
    .unwrap_or_else(|e| Err(FileFailure::new("read", e)));
    match &result {
        Ok(EditRead::Ready { .. }) => log::info!(
            "project_file action=read outcome=ready target={target} entry=desktop_editor"
        ),
        Ok(EditRead::Missing) => log::info!(
            "project_file action=read outcome=missing target={target} entry=desktop_editor"
        ),
        Err(e) => log::warn!(
            "project_file action=read outcome=failed kind={} target={target} entry=desktop_editor",
            e.kind
        ),
    }
    result
}

fn read_project_file_for_edit_inner(
    project_dir: &str,
    rel_path: &str,
) -> Result<EditRead, FileFailure> {
    // Generated indexes have optional parent directories. Pin each component
    // without following links, just as Doberman does when listing pages.
    let rel = Path::new(rel_path);
    let (parent, name) = if rel.starts_with(".doggies/index") {
        let name = rel
            .file_name()
            .ok_or_else(|| FileFailure::new("path", "invalid index path"))?;
        let mut dir = Dir::open_ambient_dir(project_dir, ambient_authority())
            .map_err(|e| FileFailure::new("path", e))?
            .into_std_file();
        for component in rel.parent().unwrap().components() {
            let std::path::Component::Normal(name) = component else {
                return Err(FileFailure::new("path", "invalid index path"));
            };
            dir = match cap_primitives::fs::open_dir_nofollow(&dir, Path::new(name)) {
                Ok(next) => next,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(EditRead::Missing),
                Err(e) => return Err(FileFailure::new("parent", e)),
            };
        }
        (Dir::from_std_file(dir), name.to_os_string())
    } else {
        edit_parent(project_dir, rel_path)?
    };
    read_existing(&parent, &name).map(|text| match text {
        Some(text) => EditRead::Ready { text },
        None => EditRead::Missing,
    })
}

/// Keep the project and target's parent open while operating on a single entry.
/// A path check followed by a new ambient path open can escape after a directory swap.
fn edit_parent(
    project_dir: &str,
    rel_path: &str,
) -> Result<(Dir, std::ffi::OsString), FileFailure> {
    let rel = Path::new(rel_path);
    if rel.components().any(|component| {
        matches!(
            component,
            std::path::Component::ParentDir
                | std::path::Component::Prefix(_)
                | std::path::Component::RootDir
        )
    }) {
        return Err(FileFailure::new("path", "path escapes project directory"));
    }
    let name = rel
        .file_name()
        .ok_or_else(|| FileFailure::new("path", "missing filename"))?
        .to_os_string();
    let project = Dir::open_ambient_dir(project_dir, ambient_authority())
        .map_err(|e| FileFailure::new("path", e))?;
    let relative_parent = rel.parent().unwrap_or(Path::new(""));
    let parent = if relative_parent.as_os_str().is_empty() {
        project
    } else {
        project
            .open_dir(relative_parent)
            .map_err(|e| FileFailure::new("parent", e))?
    };
    Ok((parent, name))
}

fn read_existing(parent: &Dir, name: &std::ffi::OsStr) -> Result<Option<String>, FileFailure> {
    let Some(mut file) = open_regular(parent, name)? else {
        return Ok(None);
    };
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes)
        .map_err(|e| FileFailure::new("read", e))?;
    String::from_utf8(bytes)
        .map(Some)
        .map_err(|e| FileFailure::new("encoding", e))
}

/// 単一リンクの通常ファイルだけを開く（symlink・reparse point・hard link を拒否する）。
fn open_regular(parent: &Dir, name: &std::ffi::OsStr) -> Result<Option<File>, FileFailure> {
    let meta = match parent.symlink_metadata(name) {
        Ok(meta) => meta,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(FileFailure::new("read", e)),
    };
    if !meta.file_type().is_file() || is_reparse_cap(&meta) {
        return Err(FileFailure::new(
            "unsafe_entry",
            "not a single-link regular file",
        ));
    }
    let mut options = DirOpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use cap_std::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW);
    }
    #[cfg(windows)]
    {
        use cap_std::fs::OpenOptionsExt;
        options.custom_flags(0x0020_0000); // FILE_FLAG_OPEN_REPARSE_POINT
    }
    let file = parent
        .open_with(name, &options)
        .map_err(read_failure)?
        .into_std();
    let opened = file.metadata().map_err(|e| FileFailure::new("read", e))?;
    if !opened.is_file() || is_reparse(&opened) || is_hard_link(&file)? {
        return Err(FileFailure::new(
            "unsafe_entry",
            "not a single-link regular file",
        ));
    }
    Ok(Some(file))
}

/// 画像プレビュー（#2962）が読める拡張子と上限。webview へ渡すのはこの範囲だけにする。
const IMAGE_EXTENSIONS: [&str; 4] = ["png", "jpg", "jpeg", "webp"];
const IMAGE_MAX_BYTES: u64 = 20 * 1024 * 1024;

/// `project_dir` 配下の画像を生バイト列で返す。テキスト用の `read_project_file` と同じく
/// project の Dir を開いてから相対で読み、外へ出ない。asset protocol は scope を project 単位で
/// 絞れないので使わない（#2962 原因調査）。最大 20MB を読むので、main thread を塞がないよう
/// async command にする（テキスト用の同期 command は小さいファイルしか読まない）。
#[tauri::command]
pub async fn read_project_image(
    project_dir: String,
    rel_path: String,
) -> Result<tauri::ipc::Response, FileFailure> {
    let result = read_project_image_inner(&project_dir, &rel_path);
    let target = target_label(&rel_path);
    match &result {
        Ok(bytes) => log::info!(
            "project_file action=read outcome=ready target={target} entry=desktop_image bytes={}",
            bytes.len()
        ),
        Err(e) if e.kind == "missing" => log::info!(
            "project_file action=read outcome=missing target={target} entry=desktop_image"
        ),
        Err(e) => log::warn!(
            "project_file action=read outcome=failed kind={} target={target} entry=desktop_image",
            e.kind
        ),
    }
    result.map(tauri::ipc::Response::new)
}

fn read_project_image_inner(project_dir: &str, rel_path: &str) -> Result<Vec<u8>, FileFailure> {
    let extension = Path::new(rel_path)
        .extension()
        .and_then(|ext| ext.to_str())
        .map(str::to_ascii_lowercase);
    if !extension.is_some_and(|ext| IMAGE_EXTENSIONS.contains(&ext.as_str())) {
        return Err(FileFailure::new("extension", "not a supported image"));
    }
    read_bounded(project_dir, rel_path, IMAGE_MAX_BYTES)
}

/// project 内の単一リンクの通常ファイルを、`max` バイトまで読む。拡張子の判定は呼び出し側が先に行う。
fn read_bounded(project_dir: &str, rel_path: &str, max: u64) -> Result<Vec<u8>, FileFailure> {
    let (parent, name) = edit_parent(project_dir, rel_path)?;
    let file =
        open_regular(&parent, &name)?.ok_or_else(|| FileFailure::new("missing", "not found"))?;
    let size = file
        .metadata()
        .map_err(|e| FileFailure::new("read", e))?
        .len();
    if size > max {
        return Err(FileFailure::new("too_large", format!("{size} bytes")));
    }
    // 開いた後に伸びたファイルも上限を超えて読まない。
    let mut bytes = Vec::with_capacity(size as usize);
    file.take(max + 1)
        .read_to_end(&mut bytes)
        .map_err(read_failure)?;
    if bytes.len() as u64 > max {
        return Err(FileFailure::new("too_large", "grew while reading"));
    }
    Ok(bytes)
}

/// 共通の画面（#3140）で中身を表示する種類と、その大きさの上限。renderer 側の表
/// （`lib/project-paths.ts` の `FILE_KINDS`）の text・pdf と一致させる（テストで照合する）。
/// テキストの文字コードは renderer が変換するので、ここではバイト列のまま返す。
/// PDF は `read_project_preview` では読まない。無害化のレイヤーを必ず通すため、`pdf_preview::read_project_pdf`
/// だけが `read_project_pdf_bytes` で読む（#3337）。
const TEXT_PREVIEW_EXTENSIONS: [&str; 4] = ["txt", "csv", "json", "py"];
const TEXT_PREVIEW_MAX_BYTES: u64 = 5 * 1024 * 1024;
const PDF_PREVIEW_EXTENSIONS: [&str; 1] = ["pdf"];
const PDF_PREVIEW_MAX_BYTES: u64 = 20 * 1024 * 1024;

/// 共通の画面に表示するテキストを生バイト列で返す（#3140）。PDF は扱わない（`pdf_preview.rs`）。封じ込めと上限は画像の読み口と同じ。
#[tauri::command]
pub async fn read_project_preview(
    project_dir: String,
    rel_path: String,
) -> Result<tauri::ipc::Response, FileFailure> {
    let result = read_project_preview_inner(&project_dir, &rel_path);
    let target = target_label(&rel_path);
    let ext = log_extension(&rel_path);
    match &result {
        Ok(bytes) => log::info!(
            "project_file action=read outcome=ready target={target} ext={ext} entry=desktop_preview bytes={}",
            bytes.len()
        ),
        Err(e) if e.kind == "missing" => log::info!(
            "project_file action=read outcome=missing target={target} ext={ext} entry=desktop_preview"
        ),
        Err(e) => log::warn!(
            "project_file action=read outcome=failed kind={} target={target} ext={ext} entry=desktop_preview",
            e.kind
        ),
    }
    result.map(tauri::ipc::Response::new)
}

fn read_project_preview_inner(project_dir: &str, rel_path: &str) -> Result<Vec<u8>, FileFailure> {
    let extension = checked_extension(rel_path)?;
    if !TEXT_PREVIEW_EXTENSIONS.contains(&extension.as_str()) {
        return Err(FileFailure::new("extension", "not previewable"));
    }
    read_bounded(project_dir, rel_path, TEXT_PREVIEW_MAX_BYTES)
}

/// 共通の画面に出す PDF の生バイト列。封じ込めと上限はテキストと同じ読み口（`read_bounded`）。
/// 呼ぶのは無害化のレイヤーの入口（`pdf_preview::read_project_pdf`）だけ。
pub(crate) fn read_project_pdf_bytes(project_dir: &str, rel_path: &str) -> Result<Vec<u8>, FileFailure> {
    let extension = checked_extension(rel_path)?;
    if !PDF_PREVIEW_EXTENSIONS.contains(&extension.as_str()) {
        return Err(FileFailure::new("extension", "not a pdf"));
    }
    read_bounded(project_dir, rel_path, PDF_PREVIEW_MAX_BYTES)
}

/// OS の既定のアプリで開いてよい拡張子（#3140。#2806 の `.html` を広げたもの）。renderer 側の表
/// （`lib/project-paths.ts` の `FILE_KINDS` で「既定のアプリで開く」を出す種類）と一致させる。
/// `py` は既定のアプリで開くと実行されうるので入れない。プログラムとして実行される種類は無い。
const OPENABLE_EXTENSIONS: [&str; 13] = [
    "md", "png", "jpg", "jpeg", "webp", "txt", "csv", "json", "html", "htm", "pdf", "pptx", "xlsx",
];

/// ファイル名の最後の拡張子（小文字）。名前の末尾が `.` や空白のものは断る（Windows は末尾の `.`・空白を
/// 無視して開くので、`a.pdf.` が別の種類として開かれうる）。`資料.pdf.exe` は `exe` になる。
fn checked_extension(rel_path: &str) -> Result<String, FileFailure> {
    let name = Path::new(rel_path)
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| FileFailure::new("path", "missing filename"))?;
    if name.ends_with('.') || name.ends_with(char::is_whitespace) {
        return Err(FileFailure::new("name", "trailing dot or space"));
    }
    Path::new(name)
        .extension()
        .and_then(|ext| ext.to_str())
        .map(str::to_ascii_lowercase)
        .ok_or_else(|| FileFailure::new("extension", "no extension"))
}

/// ログに残す拡張子。ファイル名はログに出さない（既存の `target` と同じ扱い）。
fn log_extension(rel_path: &str) -> String {
    Path::new(rel_path)
        .extension()
        .and_then(|ext| ext.to_str())
        .map(str::to_ascii_lowercase)
        .filter(|ext| ext.len() <= 8 && ext.chars().all(|c| c.is_ascii_alphanumeric()))
        .unwrap_or_else(|| "-".into())
}

/// `project_dir` 配下のファイルを OS の既定のアプリで開く（#3140。#2806・PR #2808 の形）。
///
/// frontend に `opener:allow-open-path` を与えないのは、project のフォルダが利用者ごとに変わり
/// 静的な scope に書けないため。read と同じく project の Dir から開いて、project の中の単一リンクの
/// 通常ファイル（symlink・reparse point・hard link・ショートカットの実体を除く）であることと、
/// 拡張子の許可リストを確かめてから opener に渡す。
#[tauri::command]
pub fn open_project_file(project_dir: String, rel_path: String) -> Result<(), FileFailure> {
    let result = open_project_file_inner(&project_dir, &rel_path, |path| {
        tauri_plugin_opener::open_path(path, None::<&str>).map_err(|e| FileFailure::new("open", e))
    });
    let target = target_label(&rel_path);
    let ext = log_extension(&rel_path);
    match &result {
        Ok(()) => log::info!(
            "project_file action=open outcome=opened target={target} ext={ext} entry=desktop_open"
        ),
        Err(e) if e.kind == "open" => log::warn!(
            "project_file action=open outcome=failed kind=open target={target} ext={ext} entry=desktop_open error={}",
            e.message
        ),
        Err(e) => log::warn!(
            "project_file action=open outcome=rejected kind={} target={target} ext={ext} entry=desktop_open",
            e.kind
        ),
    }
    result
}

fn open_project_file_inner(
    project_dir: &str,
    rel_path: &str,
    open: impl FnOnce(&Path) -> Result<(), FileFailure>,
) -> Result<(), FileFailure> {
    let extension = checked_extension(rel_path)?;
    if !OPENABLE_EXTENSIONS.contains(&extension.as_str()) {
        return Err(FileFailure::new("extension", "not openable"));
    }
    let (parent, name) = edit_parent(project_dir, rel_path)?;
    // 開けることを確かめるだけで、中身は読まない。ハンドルは opener に渡す前に閉じる。
    drop(open_regular(&parent, &name)?.ok_or_else(|| FileFailure::new("missing", "not found"))?);
    // 区切りを OS の形にそろえる（renderer の相対パスは `/` 区切り。edit_parent で `..` 等は断り済み）。
    let mut absolute = PathBuf::from(project_dir);
    absolute.extend(Path::new(rel_path).components());
    open(&absolute)
}

/// 読み取りの失敗。Windows でほかのアプリが開いていて読めない（共有違反・ロック違反）ときは
/// `locked` に分ける（#3140。画面で理由を出すため）。
fn read_failure(error: std::io::Error) -> FileFailure {
    match error.raw_os_error() {
        #[cfg(windows)]
        Some(32 | 33) => FileFailure::new("locked", error),
        _ => FileFailure::new("read", error),
    }
}

#[cfg(unix)]
fn is_hard_link(file: &File) -> Result<bool, FileFailure> {
    use std::os::unix::fs::MetadataExt;
    Ok(file
        .metadata()
        .map_err(|e| FileFailure::new("read", e))?
        .nlink()
        != 1)
}

#[cfg(windows)]
fn is_hard_link(file: &File) -> Result<bool, FileFailure> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    unsafe { GetFileInformationByHandle(HANDLE(file.as_raw_handle()), &mut info) }
        .map_err(|e| FileFailure::new("read", e))?;
    Ok(info.nNumberOfLinks != 1)
}

#[cfg(unix)]
fn is_reparse(_meta: &fs::Metadata) -> bool {
    false
}

#[cfg(unix)]
fn is_reparse_cap(_meta: &cap_std::fs::Metadata) -> bool {
    false
}

#[cfg(windows)]
fn is_reparse(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

#[cfg(windows)]
fn is_reparse_cap(meta: &cap_std::fs::Metadata) -> bool {
    use cap_std::fs::MetadataExt;
    meta.file_attributes() & 0x400 != 0
}

/// `project_dir` 配下の開いた親ディレクトリで、期待版を照合して `contents` を書く。
/// 対象だけが未作成の場合も扱い、親ディレクトリが無ければ保存を拒否する。
#[tauri::command]
pub fn write_project_file(
    project_dir: String,
    rel_path: String,
    contents: String,
    expected: ExpectedFile,
) -> Result<(), FileFailure> {
    let result = write_project_file_inner(&project_dir, &rel_path, &contents, expected);
    let target = target_label(&rel_path);
    match &result {
        Ok(()) => log::info!(
            "project_file action=save outcome=saved target={target} entry=desktop_editor"
        ),
        Err(e) => log::warn!(
            "project_file action=save outcome=failed kind={} target={target} entry=desktop_editor",
            e.kind
        ),
    }
    result
}

fn write_project_file_inner(
    project_dir: &str,
    rel_path: &str,
    contents: &str,
    expected: ExpectedFile,
) -> Result<(), FileFailure> {
    let (parent, name) = edit_parent(project_dir, rel_path)?;
    let current = read_existing(&parent, &name)?;
    let matches = match (&expected, current.as_deref()) {
        (ExpectedFile::Missing, None) => true,
        (ExpectedFile::Ready(before), Some(now)) => before == now,
        _ => false,
    };
    if !matches {
        return Err(FileFailure::new(
            "conflict",
            "file changed since editing began",
        ));
    }
    if current.as_deref() == Some(contents) {
        return Ok(());
    }
    replace_complete(&parent, &name, contents.as_bytes())
}

pub(crate) fn target_label(path: &str) -> &'static str {
    match path {
        "0_KeyContext/charter.md" => "charter",
        "0_KeyContext/stakeholders.md" => "stakeholders",
        "0_KeyContext/history.md" => "history",
        _ => "other",
    }
}

fn replace_complete(
    parent: &Dir,
    name: &std::ffi::OsStr,
    contents: &[u8],
) -> Result<(), FileFailure> {
    replace_complete_with(parent, name, contents, |dir, from, to| {
        dir.rename(from, dir, to)
    })
}

fn replace_complete_with<F: Fn(&Dir, &std::ffi::OsStr, &std::ffi::OsStr) -> std::io::Result<()>>(
    parent: &Dir,
    name: &std::ffi::OsStr,
    contents: &[u8],
    replace: F,
) -> Result<(), FileFailure> {
    let shown_name = name.to_string_lossy();
    for _ in 0..8 {
        let id = TEMP_ID.fetch_add(1, Ordering::Relaxed);
        let tmp = format!(".{shown_name}.{}.{}.tmp", std::process::id(), id);
        let mut options = DirOpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use cap_std::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let file = parent.open_with(&tmp, &options);
        let mut file = match file {
            Ok(file) => file,
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(FileFailure::new("write", e)),
        };
        let result = (|| {
            file.write_all(contents)
                .map_err(|e| FileFailure::new("write", e))?;
            if let Ok(meta) = parent.symlink_metadata(name) {
                parent
                    .set_permissions(&tmp, meta.permissions())
                    .map_err(|e| FileFailure::new("write", e))?;
            }
            file.sync_all().map_err(|e| FileFailure::new("sync", e))?;
            drop(file);
            replace(parent, std::ffi::OsStr::new(&tmp), name)
                .map_err(|e| FileFailure::new("replace", e))
        })();
        if result.is_err() {
            let _ = parent.remove_file(&tmp);
        }
        return result;
    }
    Err(FileFailure::new("write", "temporary name unavailable"))
}

#[derive(Serialize, Debug, PartialEq, Eq)]
pub struct DirEntryNode {
    name: String,
    #[serde(rename = "type")]
    kind: &'static str,
}

#[derive(Serialize, Debug)]
pub struct DirListing {
    entries: Vec<DirEntryNode>,
}

#[derive(Debug)]
struct ListStats {
    links_skipped: usize,
}

/// プロジェクトツリーの遅延表示（#1656）。`rel_path` のフォルダ直下だけを列挙し、子フォルダの中は
/// 見ない（子の有無を調べる先読みもしない）。並びと除外は `doggies list-tree` と同じ
/// （`.` で始まる名前を除外、フォルダ→ファイル、名前の大小無視の昇順）。
///
/// project の Dir を開いてから相対で辿るので `..` やリンクで外へ出られない。リンク（symlink・
/// ジャンクション）は実体が project の中にあるものだけを返し、外を指すもの・壊れたものは返さない
/// （名前は記録せず件数だけ `links_skipped` に残す）。OneDrive の未取得フォルダで列挙が長引いても
/// UI スレッドを塞がないよう、blocking pool で動かす。
#[tauri::command]
pub async fn list_project_dir(
    project_dir: String,
    rel_path: String,
) -> Result<DirListing, FileFailure> {
    let started = std::time::Instant::now();
    let depth = Path::new(&rel_path).components().count();
    let result = tauri::async_runtime::spawn_blocking(move || {
        list_project_dir_inner(&project_dir, &rel_path)
    })
    .await
    .unwrap_or_else(|e| Err(FileFailure::new("read", e)));
    let elapsed_ms = started.elapsed().as_millis();
    match &result {
        Ok((listing, stats)) => log::info!(
            "project_file action=list outcome=ready entry=desktop_tree depth={depth} entries={} links_skipped={} elapsed_ms={elapsed_ms}",
            listing.entries.len(),
            stats.links_skipped
        ),
        Err(e) => log::warn!(
            "project_file action=list outcome=failed kind={} entry=desktop_tree depth={depth} elapsed_ms={elapsed_ms}",
            e.kind
        ),
    }
    result.map(|(listing, _)| listing)
}

fn list_project_dir_inner(
    project_dir: &str,
    rel_path: &str,
) -> Result<(DirListing, ListStats), FileFailure> {
    let rel = Path::new(rel_path);
    if rel.components().any(|component| {
        !matches!(
            component,
            std::path::Component::Normal(_) | std::path::Component::CurDir
        )
    }) {
        return Err(FileFailure::new("path", "path escapes project directory"));
    }
    let root = PathBuf::from(project_dir)
        .canonicalize()
        .map_err(|e| FileFailure::new(not_found_kind(&e), e))?;
    let project = Dir::open_ambient_dir(&root, ambient_authority())
        .map_err(|e| FileFailure::new("path", e))?;
    let (dir, inside) = if rel.as_os_str().is_empty() {
        (project, root.clone())
    } else {
        // 実体の位置で project の中かを確かめ、リンクを解いた相対パスで project の Dir から開く。
        // ジャンクションは絶対パスを指すので、cap_std はリンクのままだと中を指すものも辿らない。
        // 確かめた後にリンクへ差し替えられても、cap_std が外へ出る経路を拒む。
        let inside = root
            .join(rel)
            .canonicalize()
            .map_err(|e| FileFailure::new(not_found_kind(&e), e))?;
        let Ok(resolved) = inside.strip_prefix(&root) else {
            return Err(FileFailure::new(
                "outside_project",
                "target is outside the project",
            ));
        };
        let opened = if resolved.as_os_str().is_empty() {
            Dir::open_ambient_dir(&root, ambient_authority())
        } else {
            project.open_dir(resolved)
        };
        let dir = opened.map_err(|e| {
            let kind = match e.kind() {
                std::io::ErrorKind::NotFound => "missing",
                _ if inside.is_file() => "not_directory",
                _ => "read",
            };
            FileFailure::new(kind, e)
        })?;
        (dir, inside)
    };
    let mut entries = Vec::new();
    let mut stats = ListStats { links_skipped: 0 };
    for entry in dir.entries().map_err(|e| FileFailure::new("read", e))? {
        let entry = entry.map_err(|e| FileFailure::new("read", e))?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') {
            continue;
        }
        let file_type = entry.file_type().map_err(|e| FileFailure::new("read", e))?;
        let kind = if file_type.is_symlink() {
            // std / cap_std は Windows のジャンクションも is_symlink() として返す。
            match linked_kind(&root, &inside.join(&name)) {
                Some(kind) => kind,
                None => {
                    stats.links_skipped += 1;
                    continue;
                }
            }
        } else if file_type.is_dir() {
            "folder"
        } else {
            "file"
        };
        entries.push(DirEntryNode { name, kind });
    }
    entries.sort_by_cached_key(|e| (e.kind == "file", e.name.to_lowercase()));
    Ok((DirListing { entries }, stats))
}

/// リンクの実体が project の中にあれば種類を返す。外・壊れたリンクは `None`。
fn linked_kind(root: &Path, link: &Path) -> Option<&'static str> {
    let target = link.canonicalize().ok()?;
    if !target.starts_with(root) {
        return None;
    }
    Some(if target.is_dir() { "folder" } else { "file" })
}

fn not_found_kind(e: &std::io::Error) -> &'static str {
    if e.kind() == std::io::ErrorKind::NotFound {
        "missing"
    } else {
        "path"
    }
}

/// `project_dir` を symlink 解決済みの実体パスに直して返す（read-only。ファイルは読まない）。
///
/// renderer 側は「レジストリ由来の projectDir」と「doggies CLI が `Path.resolve()` して出した
/// 絶対パス」の 2 系統のパスを突き合わせて相対パスを組む（`lib/project-files.ts`）。両者の正規化状態が食い違うと（macOS の `/tmp` は `/private/tmp` への
/// symlink、外部ボリューム経由のプロジェクト等）prefix が一致せず、封じ込めチェックに絶対パスが
/// 渡って `path escapes project directory` になる（#1455）。webview には realpath が無いので、
/// 「実体で照合し直す」ための最小の primitive をここに置く。
///
/// 封じ込めには関与しない（各 read/write command は project の Dir を開いて操作する）。
#[tauri::command]
pub fn canonicalize_project_dir(project_dir: String) -> Result<String, String> {
    let canonical = PathBuf::from(&project_dir)
        .canonicalize()
        .map_err(|e| format!("{project_dir}: {e}"))?;
    Ok(canonical.to_string_lossy().into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read_for_edit(project_dir: String, rel_path: String) -> Result<EditRead, FileFailure> {
        tauri::async_runtime::block_on(read_project_file_for_edit(project_dir, rel_path))
    }

    #[test]
    fn reads_file_inside_project() {
        let dir = std::env::temp_dir().join(format!("fsread-test-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("1_Communication/Minutes")).unwrap();
        std::fs::write(
            dir.join("1_Communication/Minutes/20260707_test.md"),
            "# minutes",
        )
        .unwrap();

        let got = read_project_file(
            dir.to_string_lossy().into_owned(),
            "1_Communication/Minutes/20260707_test.md".to_string(),
        )
        .unwrap();
        assert_eq!(got, "# minutes");

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn checks_an_entry_without_reading_its_contents() {
        let dir = std::env::temp_dir().join(format!("fs-exists-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("report.pdf"), [0xff]).unwrap();
        let exists = |rel: &str| project_entry_exists(dir.to_string_lossy().into_owned(), rel.into());
        assert!(exists("report.pdf").unwrap());
        assert!(!exists("archived/report.pdf").unwrap());
        assert!(exists("../").is_err());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn editor_ipc_shapes_match_renderer_contract() {
        let read = serde_json::to_value(EditRead::Ready { text: "old".into() }).unwrap();
        assert_eq!(read, serde_json::json!({"status": "ready", "text": "old"}));
        let expected: ExpectedFile = serde_json::from_value(read).unwrap();
        assert!(matches!(expected, ExpectedFile::Ready(text) if text == "old"));
        let missing: ExpectedFile =
            serde_json::from_value(serde_json::json!({"status": "missing"})).unwrap();
        assert!(matches!(missing, ExpectedFile::Missing));
    }

    #[test]
    fn rejects_escape_from_project() {
        let dir = std::env::temp_dir().join(format!("fsread-escape-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();

        let err = read_project_file(
            dir.to_string_lossy().into_owned(),
            "../etc/hosts".to_string(),
        );
        assert!(err.is_err(), "escape via ../ must be rejected: {err:?}");

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn read_rejects_symlink_outside_project() {
        let dir = std::env::temp_dir().join(format!("fsread-link-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let outside = dir.with_extension("outside.md");
        fs::write(&outside, "outside").unwrap();
        std::os::unix::fs::symlink(&outside, dir.join("linked.md")).unwrap();
        assert!(
            read_project_file(dir.to_string_lossy().into_owned(), "linked.md".to_string()).is_err()
        );
        fs::remove_dir_all(dir).unwrap();
        fs::remove_file(outside).unwrap();
    }

    #[test]
    fn writes_file_with_existing_parent() {
        let dir = std::env::temp_dir().join(format!("fswrite-test-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("0_KeyContext")).unwrap();

        // 対象ファイルだけが未作成なら作成して書けること。
        write_project_file(
            dir.to_string_lossy().into_owned(),
            "0_KeyContext/charter.md".to_string(),
            "# charter".to_string(),
            ExpectedFile::Missing,
        )
        .unwrap();
        let got = std::fs::read_to_string(dir.join("0_KeyContext/charter.md")).unwrap();
        assert_eq!(got, "# charter");

        // 既存ファイルの上書きもできること。
        write_project_file(
            dir.to_string_lossy().into_owned(),
            "0_KeyContext/charter.md".to_string(),
            "# charter v2".to_string(),
            ExpectedFile::Ready("# charter".to_string()),
        )
        .unwrap();
        let got = std::fs::read_to_string(dir.join("0_KeyContext/charter.md")).unwrap();
        assert_eq!(got, "# charter v2");

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn write_rejects_escape_from_project() {
        let dir = std::env::temp_dir().join(format!("fswrite-escape-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();

        let err = write_project_file(
            dir.to_string_lossy().into_owned(),
            "../escaped.md".to_string(),
            "pwned".to_string(),
            ExpectedFile::Missing,
        );
        assert!(err.is_err(), "escape via ../ must be rejected: {err:?}");
        assert!(
            !dir.parent().unwrap().join("escaped.md").exists(),
            "escape write must not touch outside project"
        );

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn canonicalize_resolves_symlinked_project_dir() {
        let real = std::env::temp_dir().join(format!("fscanon-real-{}", std::process::id()));
        std::fs::create_dir_all(&real).unwrap();
        let link = std::env::temp_dir().join(format!("fscanon-link-{}", std::process::id()));
        let _ = std::fs::remove_file(&link);
        std::os::unix::fs::symlink(&real, &link).unwrap();

        // symlink 経由で登録された projectDir が実体パスに解けること（#1455 の突き合わせ材料）。
        let got = canonicalize_project_dir(link.to_string_lossy().into_owned()).unwrap();
        assert_eq!(got, real.canonicalize().unwrap().to_string_lossy());

        std::fs::remove_file(&link).unwrap();
        std::fs::remove_dir_all(&real).unwrap();
    }

    #[test]
    fn canonicalize_reports_error_for_missing_dir() {
        let missing = std::env::temp_dir().join(format!("fscanon-missing-{}", std::process::id()));
        let err = canonicalize_project_dir(missing.to_string_lossy().into_owned());
        assert!(err.is_err(), "missing dir must be an error: {err:?}");
    }

    #[test]
    fn editor_distinguishes_missing_from_unreadable_and_conflict() {
        let dir = std::env::temp_dir().join(format!("fsedit-state-{}", std::process::id()));
        fs::create_dir_all(dir.join("0_KeyContext")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        let rel = "0_KeyContext/charter.md".to_string();
        assert!(matches!(
            read_for_edit(root.clone(), rel.clone()),
            Ok(EditRead::Missing)
        ));
        fs::write(dir.join(&rel), b"\xff").unwrap();
        assert_eq!(
            read_for_edit(root.clone(), rel.clone())
                .unwrap_err()
                .kind,
            "encoding"
        );
        fs::write(dir.join(&rel), "original").unwrap();
        let err = write_project_file(
            root.clone(),
            rel.clone(),
            "draft".into(),
            ExpectedFile::Missing,
        )
        .unwrap_err();
        assert_eq!(err.kind, "conflict");
        let err = write_project_file(
            root.clone(),
            rel.clone(),
            "draft".into(),
            ExpectedFile::Ready("stale".into()),
        )
        .unwrap_err();
        assert_eq!(err.kind, "conflict");
        assert_eq!(fs::read_to_string(dir.join(&rel)).unwrap(), "original");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn editor_does_not_treat_missing_parent_as_missing_file() {
        let dir = std::env::temp_dir().join(format!("fsedit-parent-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let root = dir.to_string_lossy().into_owned();
        let err =
            read_for_edit(root.clone(), "0_KeyContext/charter.md".into()).unwrap_err();
        assert_eq!(err.kind, "parent");
        fs::remove_dir_all(&dir).unwrap();
        let err = read_for_edit(root, "0_KeyContext/charter.md".into()).unwrap_err();
        assert_eq!(err.kind, "path");
    }

    #[test]
    fn image_read_returns_bytes_inside_project() {
        let dir = std::env::temp_dir().join(format!("fsimage-read-{}", std::process::id()));
        fs::create_dir_all(dir.join("3_Work/x")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        for name in ["a.png", "b.JPG", "c.jpeg", "d.webp"] {
            let bytes = [0x89, b'P', b'N', b'G', 0x00, 0xff];
            fs::write(dir.join("3_Work/x").join(name), bytes).unwrap();
            let got = read_project_image_inner(&root, &format!("3_Work/x/{name}")).unwrap();
            assert_eq!(got, bytes);
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn image_read_rejects_escape_extension_missing_and_oversize() {
        let dir = std::env::temp_dir().join(format!("fsimage-reject-{}", std::process::id()));
        fs::create_dir_all(dir.join("2_Data")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        let kind = |rel: &str| read_project_image_inner(&root, rel).unwrap_err().kind;
        assert_eq!(kind("../outside.png"), "path");
        fs::write(dir.join("2_Data/icon.svg"), "<svg/>").unwrap();
        assert_eq!(kind("2_Data/icon.svg"), "extension");
        fs::write(dir.join("2_Data/notes.txt"), "text").unwrap();
        assert_eq!(kind("2_Data/notes.txt"), "extension");
        assert_eq!(kind("2_Data/none.png"), "missing");
        let big = File::create(dir.join("2_Data/big.png")).unwrap();
        big.set_len(IMAGE_MAX_BYTES + 1).unwrap();
        drop(big);
        assert_eq!(kind("2_Data/big.png"), "too_large");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn image_read_rejects_symlink_outside_project() {
        let dir = std::env::temp_dir().join(format!("fsimage-link-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let outside = dir.with_extension("outside.png");
        fs::write(&outside, "outside").unwrap();
        std::os::unix::fs::symlink(&outside, dir.join("linked.png")).unwrap();
        let err = read_project_image_inner(&dir.to_string_lossy(), "linked.png").unwrap_err();
        assert_eq!(err.kind, "unsafe_entry");
        fs::remove_dir_all(dir).unwrap();
        fs::remove_file(outside).unwrap();
    }

    fn names(listing: &DirListing) -> Vec<(&str, &str)> {
        listing
            .entries
            .iter()
            .map(|e| (e.name.as_str(), e.kind))
            .collect()
    }

    #[test]
    fn dir_listing_returns_direct_children_only_in_tree_order() {
        let dir = std::env::temp_dir().join(format!("fslist-order-{}", std::process::id()));
        fs::create_dir_all(dir.join("b_folder/deep/deeper")).unwrap();
        fs::create_dir_all(dir.join("A_folder")).unwrap();
        fs::create_dir_all(dir.join(".doggies")).unwrap();
        fs::write(dir.join("a.md"), "").unwrap();
        fs::write(dir.join("Z.txt"), "").unwrap();
        fs::write(dir.join(".DS_Store"), "").unwrap();
        fs::write(dir.join("b_folder/deep/deeper/x.md"), "").unwrap();
        let root = dir.to_string_lossy().into_owned();

        let (listing, _) = list_project_dir_inner(&root, "").unwrap();
        assert_eq!(
            names(&listing),
            vec![
                ("A_folder", "folder"),
                ("b_folder", "folder"),
                ("a.md", "file"),
                ("Z.txt", "file")
            ]
        );
        let (listing, _) = list_project_dir_inner(&root, "b_folder").unwrap();
        assert_eq!(names(&listing), vec![("deep", "folder")]);
        let (listing, _) = list_project_dir_inner(&root, "b_folder/deep/deeper").unwrap();
        assert_eq!(names(&listing), vec![("x.md", "file")]);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn dir_listing_rejects_escape_missing_and_files() {
        let dir = std::env::temp_dir().join(format!("fslist-reject-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("a.md"), "").unwrap();
        let root = dir.to_string_lossy().into_owned();
        let kind = |rel: &str| list_project_dir_inner(&root, rel).unwrap_err().kind;
        assert_eq!(kind(".."), "path");
        assert_eq!(kind("x/../../y"), "path");
        assert_eq!(kind("none"), "missing");
        assert_eq!(kind("a.md"), "not_directory");
        fs::remove_dir_all(&dir).unwrap();
        assert_eq!(
            list_project_dir_inner(&root, "").unwrap_err().kind,
            "missing"
        );
    }

    #[test]
    fn dir_listing_failure_serializes_kind_without_path() {
        let missing = std::env::temp_dir().join(format!("fslist-ipc-{}", std::process::id()));
        let err = list_project_dir_inner(&missing.to_string_lossy(), "").unwrap_err();
        let value = serde_json::to_value(&err).unwrap();
        assert_eq!(value["kind"], "missing");
        assert!(!value["message"].as_str().unwrap().contains("fslist-ipc"));
    }

    /// 外を指すリンクは列挙にも展開にも出さず、中を指すリンクは辿れる（#1656 AC-10）。
    fn link_dir(target: &Path, link: &Path) {
        #[cfg(unix)]
        std::os::unix::fs::symlink(target, link).unwrap();
        #[cfg(windows)]
        {
            // ジャンクションは管理者権限なしで作れる（symlink は開発者モードが要る）。
            let status = std::process::Command::new("cmd")
                .args(["/C", "mklink", "/J"])
                // cmd は `/` で始まる部分をスイッチと読むので、区切りを `\` にそろえる。
                .arg(link.to_string_lossy().replace('/', "\\"))
                .arg(target.to_string_lossy().replace('/', "\\"))
                .stdout(std::process::Stdio::null())
                .status()
                .unwrap();
            assert!(status.success());
        }
    }

    #[test]
    fn dir_listing_hides_links_outside_project_and_keeps_inside_links() {
        let base = std::env::temp_dir().join(format!("fslist-link-{}", std::process::id()));
        let dir = base.join("project");
        let outside = base.join("outside");
        fs::create_dir_all(dir.join("3_Work/real")).unwrap();
        fs::create_dir_all(&outside).unwrap();
        fs::write(outside.join("secret.md"), "").unwrap();
        fs::write(dir.join("3_Work/real/inside.md"), "").unwrap();
        link_dir(&outside, &dir.join("escape"));
        link_dir(&dir.join("3_Work/real"), &dir.join("alias"));
        let root = dir.to_string_lossy().into_owned();

        let (listing, stats) = list_project_dir_inner(&root, "").unwrap();
        assert_eq!(
            names(&listing),
            vec![("3_Work", "folder"), ("alias", "folder")]
        );
        assert_eq!(stats.links_skipped, 1);
        let (listing, _) = list_project_dir_inner(&root, "alias").unwrap();
        assert_eq!(names(&listing), vec![("inside.md", "file")]);
        assert_eq!(
            list_project_dir_inner(&root, "escape").unwrap_err().kind,
            "outside_project"
        );

        #[cfg(windows)]
        for link in ["escape", "alias"] {
            fs::remove_dir(dir.join(link)).unwrap();
        }
        fs::remove_dir_all(base).unwrap();
    }

    /// 件数で打ち切らず、全件を並べ替えて返す（通常表示はこれまでも全件を出していた）。
    #[test]
    fn dir_listing_returns_every_entry_sorted() {
        let dir = std::env::temp_dir().join(format!("fslist-all-{}", std::process::id()));
        fs::create_dir_all(dir.join("zz_folder")).unwrap();
        for i in 0..6_000 {
            File::create(dir.join(format!("{i:05}.md"))).unwrap();
        }
        let (listing, _) = list_project_dir_inner(&dir.to_string_lossy(), "").unwrap();
        assert_eq!(listing.entries.len(), 6_001);
        assert_eq!(names(&listing)[0], ("zz_folder", "folder"));
        assert_eq!(names(&listing)[6_000], ("05999.md", "file"));
        assert!(listing.entries[1..]
            .windows(2)
            .all(|w| w[0].name < w[1].name));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn preview_read_returns_text_and_pdf_bytes_with_their_limits() {
        let dir = std::env::temp_dir().join(format!("fspreview-read-{}", std::process::id()));
        fs::create_dir_all(dir.join("3_Work/日本語 フォルダ")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        for name in ["a.txt", "b.CSV", "c.json", "d.py"] {
            let bytes = [0x82, 0xa0, b'x', 0xff];
            fs::write(dir.join("3_Work/日本語 フォルダ").join(name), bytes).unwrap();
            let got = read_project_preview_inner(&root, &format!("3_Work/日本語 フォルダ/{name}")).unwrap();
            assert_eq!(got, bytes, "{name}");
        }
        let kind = |rel: &str| read_project_preview_inner(&root, rel).unwrap_err().kind;
        let text = File::create(dir.join("big.txt")).unwrap();
        text.set_len(TEXT_PREVIEW_MAX_BYTES + 1).unwrap();
        drop(text);
        assert_eq!(kind("big.txt"), "too_large");
        // PDF はテキストの読み口では読まない（無害化のレイヤーの入口だけが読む。#3337）。
        fs::write(dir.join("e.pdf"), b"%PDF").unwrap();
        assert_eq!(kind("e.pdf"), "extension");
        assert_eq!(read_project_pdf_bytes(&root, "e.pdf").unwrap(), b"%PDF");
        let pdf = File::create(dir.join("ok.pdf")).unwrap();
        pdf.set_len(TEXT_PREVIEW_MAX_BYTES + 1).unwrap();
        drop(pdf);
        assert!(read_project_pdf_bytes(&root, "ok.pdf").is_ok());
        let pdf = File::create(dir.join("big.pdf")).unwrap();
        pdf.set_len(PDF_PREVIEW_MAX_BYTES + 1).unwrap();
        drop(pdf);
        assert_eq!(read_project_pdf_bytes(&root, "big.pdf").unwrap_err().kind, "too_large");
        assert_eq!(read_project_pdf_bytes(&root, "a.txt").map(|_| ()).unwrap_err().kind, "extension");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn preview_read_rejects_escape_extension_and_names() {
        let dir = std::env::temp_dir().join(format!("fspreview-reject-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let root = dir.to_string_lossy().into_owned();
        let kind = |rel: &str| read_project_preview_inner(&root, rel).unwrap_err().kind;
        assert_eq!(kind("../outside.txt"), "path");
        for name in ["deck.pptx", "page.html", "photo.png", "notes.md", "tool.exe", "Makefile"] {
            fs::write(dir.join(name), "x").unwrap();
            assert_ne!(read_project_preview_inner(&root, name).map(|_| ()).unwrap_err().kind, "missing", "{name}");
        }
        assert_eq!(kind("deck.pptx"), "extension");
        assert_eq!(kind("Makefile"), "extension");
        assert_eq!(kind("none.txt"), "missing");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn open_passes_allowed_files_inside_project_to_the_opener() {
        let dir = std::env::temp_dir().join(format!("fsopen-ok-{}", std::process::id()));
        fs::create_dir_all(dir.join("3_Work/sub dir")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        for name in OPENABLE_EXTENSIONS.map(|ext| format!("日本語 名.{}", ext.to_ascii_uppercase())) {
            fs::write(dir.join("3_Work/sub dir").join(&name), "x").unwrap();
            let mut opened = None;
            open_project_file_inner(&root, &format!("3_Work/sub dir/{name}"), |path| {
                opened = Some(path.to_path_buf());
                Ok(())
            })
            .unwrap();
            assert_eq!(opened.unwrap(), dir.join("3_Work").join("sub dir").join(&name));
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn open_rejects_disallowed_names_escape_and_missing_without_opening() {
        let base = std::env::temp_dir().join(format!("fsopen-reject-{}", std::process::id()));
        let dir = base.join("proj");
        fs::create_dir_all(dir.join("folder.pdf")).unwrap();
        fs::write(base.join("outside.pdf"), "x").unwrap();
        let root = dir.to_string_lossy().into_owned();
        let kind = |rel: &str| {
            open_project_file_inner(&root, rel, |_| panic!("must not open {rel}")).unwrap_err().kind
        };
        for name in ["run.py", "tool.exe", "資料.pdf.exe", "link.lnk", "Makefile", "a.pdf.", "a.pdf "] {
            fs::write(dir.join(name.trim_end_matches(['.', ' '])), "x").unwrap();
        }
        assert_eq!(kind("run.py"), "extension");
        assert_eq!(kind("tool.exe"), "extension");
        assert_eq!(kind("資料.pdf.exe"), "extension");
        assert_eq!(kind("link.lnk"), "extension");
        assert_eq!(kind("Makefile"), "extension");
        assert_eq!(kind("a.pdf."), "name");
        assert_eq!(kind("a.pdf "), "name");
        assert_eq!(kind("../outside.pdf"), "path");
        assert_eq!(kind("folder.pdf"), "unsafe_entry");
        assert_eq!(kind("none.pdf"), "missing");
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn open_rejects_symlinks() {
        let base = std::env::temp_dir().join(format!("fsopen-link-{}", std::process::id()));
        let dir = base.join("proj");
        fs::create_dir_all(&dir).unwrap();
        fs::write(base.join("outside.html"), "<p>").unwrap();
        fs::write(dir.join("run.py"), "x").unwrap();
        std::os::unix::fs::symlink(base.join("outside.html"), dir.join("escape.html")).unwrap();
        std::os::unix::fs::symlink(dir.join("run.py"), dir.join("disguised.html")).unwrap();
        let root = dir.to_string_lossy().into_owned();
        for name in ["escape.html", "disguised.html"] {
            let err = open_project_file_inner(&root, name, |_| panic!("must not open {name}")).unwrap_err();
            assert_eq!(err.kind, "unsafe_entry", "{name}");
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn open_reports_opener_failure() {
        let dir = std::env::temp_dir().join(format!("fsopen-fail-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("deck.pptx"), "x").unwrap();
        let err = open_project_file_inner(&dir.to_string_lossy(), "deck.pptx", |_| {
            Err(FileFailure::new("open", "no application is associated"))
        })
        .unwrap_err();
        assert_eq!(err.kind, "open");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn editor_can_read_file_at_project_root() {
        let dir = std::env::temp_dir().join(format!("fsedit-root-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("README.md"), "root document").unwrap();
        let result =
            read_for_edit(dir.to_string_lossy().into_owned(), "README.md".to_string())
                .unwrap();
        assert!(matches!(result, EditRead::Ready { text } if text == "root document"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failed_replacement_keeps_original_and_cleans_temporary() {
        let dir = std::env::temp_dir().join(format!("fsedit-fail-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("charter.md");
        fs::write(&path, "original").unwrap();
        let parent = Dir::open_ambient_dir(&dir, ambient_authority()).unwrap();
        let err = replace_complete_with(
            &parent,
            std::ffi::OsStr::new("charter.md"),
            b"draft",
            |_, _, _| Err(std::io::Error::other("injected failure")),
        )
        .unwrap_err();
        assert_eq!(err.kind, "replace");
        assert_eq!(fs::read_to_string(&path).unwrap(), "original");
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        // Windows は開いたままのディレクトリを消せない。
        drop(parent);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn replacement_preserves_existing_permissions() {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("fsedit-mode-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("charter.md");
        fs::write(&path, "original").unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        let parent = Dir::open_ambient_dir(&dir, ambient_authority()).unwrap();
        replace_complete(&parent, std::ffi::OsStr::new("charter.md"), b"updated").unwrap();
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert_eq!(fs::read_to_string(&path).unwrap(), "updated");
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn index_rejects_linked_directories_and_pages() {
        let root = std::env::temp_dir().join(format!("index-links-{}", std::process::id()));
        let folder = root.join(".doggies/index");
        fs::create_dir_all(&folder).unwrap();
        let read = || {
            read_for_edit(
                root.to_string_lossy().into_owned(),
                ".doggies/index/work/ALL_INDEX.md".into(),
            )
        };
        assert!(matches!(read(), Ok(EditRead::Missing)));
        let page = folder.join("ALL_INDEX.md");
        fs::write(&page, "index").unwrap();
        let work = folder.join("work");
        std::os::unix::fs::symlink(".", &work).unwrap();
        assert!(read().is_err());
        fs::remove_file(&work).unwrap();
        fs::create_dir(&work).unwrap();
        let file = work.join("ALL_INDEX.md");
        fs::hard_link(&page, &file).unwrap();
        assert!(read().is_err());
        fs::remove_file(&file).unwrap();
        std::os::unix::fs::symlink(&page, &file).unwrap();
        assert!(read().is_err());
        fs::remove_file(&file).unwrap();
        fs::rename(&page, &file).unwrap();
        assert!(matches!(read(), Ok(EditRead::Ready { .. })));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn editor_rejects_symlink_and_hardlink_targets() {
        let dir = std::env::temp_dir().join(format!("fsedit-links-{}", std::process::id()));
        fs::create_dir_all(dir.join("0_KeyContext")).unwrap();
        let outside = dir.with_extension("outside.md");
        fs::write(&outside, "safe").unwrap();
        let path = dir.join("0_KeyContext/charter.md");
        std::os::unix::fs::symlink(&outside, &path).unwrap();
        let root = dir.to_string_lossy().into_owned();
        let rel = "0_KeyContext/charter.md".to_string();
        assert_eq!(
            write_project_file(
                root.clone(),
                rel.clone(),
                "bad".into(),
                ExpectedFile::Missing
            )
            .unwrap_err()
            .kind,
            "unsafe_entry"
        );
        fs::remove_file(&path).unwrap();
        fs::hard_link(&outside, &path).unwrap();
        assert_eq!(
            write_project_file(root, rel, "bad".into(), ExpectedFile::Missing)
                .unwrap_err()
                .kind,
            "unsafe_entry"
        );
        assert_eq!(fs::read_to_string(&outside).unwrap(), "safe");
        fs::remove_dir_all(dir).unwrap();
        fs::remove_file(outside).unwrap();
    }

    #[test]
    #[cfg(unix)]
    fn editor_uses_open_parent_after_directory_is_replaced() {
        let root = std::env::temp_dir().join(format!("fsedit-parent-swap-{}", std::process::id()));
        let outside = root.with_extension("outside");
        fs::create_dir_all(root.join("0_KeyContext")).unwrap();
        fs::create_dir_all(&outside).unwrap();
        fs::write(root.join("0_KeyContext/charter.md"), "original").unwrap();
        fs::write(outside.join("charter.md"), "outside").unwrap();

        let (parent, name) = edit_parent(root.to_str().unwrap(), "0_KeyContext/charter.md").unwrap();
        fs::rename(root.join("0_KeyContext"), root.join("saved")).unwrap();
        std::os::unix::fs::symlink(&outside, root.join("0_KeyContext")).unwrap();

        assert_eq!(
            read_existing(&parent, &name).unwrap().as_deref(),
            Some("original")
        );
        replace_complete(&parent, &name, b"updated").unwrap();
        assert_eq!(
            fs::read_to_string(root.join("saved/charter.md")).unwrap(),
            "updated"
        );
        assert_eq!(
            fs::read_to_string(outside.join("charter.md")).unwrap(),
            "outside"
        );

        fs::remove_file(root.join("0_KeyContext")).unwrap();
        fs::remove_dir_all(root).unwrap();
        fs::remove_dir_all(outside).unwrap();
    }
}
