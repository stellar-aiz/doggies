// プロジェクトツリーのフォルダの ↗ と、返答文のフォルダのパスの「フォルダを開く」（#3628）で、
// そのフォルダの中身を OS 標準ファイラー（macOS: Finder / Windows: Explorer）で開く（#3184）。
//
// plugin-opener の JS 側 `openPath` は path scope の glob で検査され、空 scope は
// deny-all になる（#1287 / PR #1289 が避けた危険）。ここでは Rust の
// `app.opener().open_path(...)` を使う。これは scope の検査を通らないので、受け付ける
// パスの範囲はこのコマンドが自分で決める:
//
// - 開いているプロジェクトの中だけ。字面で判定し、リンクは辿らない（中にあるリンクが外を
//   指していても通す。利用者が自分で押したときだけ使い、犬に許す範囲は広げない）。
// - ディレクトリだけ。ファイルを渡されても既定のアプリで開かない。
// - macOS では Finder を指定して開き、`.app` などのアプリ・パッケージは拒む（`open` が
//   アプリを起動しうるため）。
//
// 親フォルダで選んで見せる `openInFileManager`（`revealItemInDir`）は、ファイルのパスや
// ログのフォルダのボタンのために残している。
//
// 結果は applog に残す（#1287 の「押しても無反応で気づけない」を繰り返さない）。フォルダ名に
// 顧客名が入りうるので、パスは載せず理由の符号だけを残す。

use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};

use cap_std::{ambient_authority, fs::Dir};
use tauri_plugin_opener::OpenerExt;

/// 開かなかった理由。applog と診断の手引き（`core/doctor/common.md`）の語彙。
#[derive(Debug, PartialEq, Eq)]
enum Refusal {
    NotAbsolute,
    OutsideProject,
    Missing,
    MetadataFailed(String),
    NotDirectory,
    Package,
}

impl Refusal {
    fn reason(&self) -> &'static str {
        match self {
            Self::NotAbsolute => "not_absolute",
            Self::OutsideProject => "outside_project",
            Self::Missing => "missing",
            Self::MetadataFailed(_) => "metadata_failed",
            Self::NotDirectory => "not_directory",
            Self::Package => "package",
        }
    }
}

/// 区切りをそろえて組み直す。相対パスと `..` を含むパスは受け付けない。
fn normalize(path: &str) -> Result<PathBuf, Refusal> {
    #[cfg(windows)]
    let path = path.replace('/', "\\");
    let path = Path::new(&path);
    if !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(Refusal::NotAbsolute);
    }
    Ok(path.components().collect())
}

/// `.app` か、`Contents/Info.plist` を持つアプリ・パッケージのフォルダか。
fn is_macos_package(path: &Path) -> bool {
    path.extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("app"))
        || path.join("Contents").join("Info.plist").is_file()
}

/// 開いてよいフォルダなら、開くときに渡すパスを返す。
fn check_target(project_dir: &str, path: &str) -> Result<PathBuf, Refusal> {
    let project = normalize(project_dir)?;
    let target = normalize(path)?;
    if !target.starts_with(&project) {
        return Err(Refusal::OutsideProject);
    }
    let meta = std::fs::metadata(&target).map_err(|e| match e.kind() {
        ErrorKind::NotFound => Refusal::Missing,
        _ => Refusal::MetadataFailed(e.to_string()),
    })?;
    if !meta.is_dir() {
        return Err(Refusal::NotDirectory);
    }
    if cfg!(target_os = "macos") && is_macos_package(&target) {
        return Err(Refusal::Package);
    }
    Ok(target)
}

/// フォルダの中身を開く。確かめてから開くまでの間に差し替えられる余地は残るが、
/// 利用者自身の操作で、利用者の権限を越えないので受け入れる。
#[tauri::command]
pub async fn open_project_folder(
    app: tauri::AppHandle,
    project_dir: String,
    path: String,
) -> Result<(), String> {
    let entry = "project_tree";
    let target = match check_target(&project_dir, &path) {
        Ok(target) => target,
        Err(refusal) => {
            let reason = refusal.reason();
            match &refusal {
                Refusal::MetadataFailed(error) => log::warn!(
                    "open_folder outcome=refused reason={reason} entry={entry} error={error}"
                ),
                _ => log::warn!("open_folder outcome=refused reason={reason} entry={entry}"),
            }
            return Err(format!("open_folder refused: {reason}"));
        }
    };
    open_contents(&app, &target, entry)
}

fn open_contents(app: &tauri::AppHandle, target: &Path, entry: &str) -> Result<(), String> {
    // macOS は Finder を指定して開く（`open -a Finder`）。ほかは OS の既定のファイラー。
    let with = cfg!(target_os = "macos").then_some("Finder");
    match app
        .opener()
        .open_path(target.to_string_lossy().into_owned(), with)
    {
        Ok(()) => {
            log::info!("open_folder outcome=opened entry={entry}");
            Ok(())
        }
        Err(e) => {
            log::warn!("open_folder outcome=failed reason=open_failed entry={entry} error={e}");
            Err(format!("open_folder failed: {e}"))
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum DisplayAction {
    OpenContents,
    Reveal,
}

// 会話のパスはプロジェクト内で解決する。ツリーでは許す外向きリンクもここでは扱わない。
fn display_action(project: &Path, relative: &Path) -> Result<DisplayAction, String> {
    if !project.is_absolute()
        || relative.as_os_str().is_empty()
        || relative
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
    {
        return Err("invalid project entry".into());
    }
    let dir = Dir::open_ambient_dir(project, ambient_authority()).map_err(|e| e.to_string())?;
    let meta = dir.metadata(relative).map_err(|e| e.to_string())?;
    if meta.is_dir() && !(cfg!(target_os = "macos") && is_macos_package(&project.join(relative))) {
        Ok(DisplayAction::OpenContents)
    } else {
        Ok(DisplayAction::Reveal)
    }
}

#[tauri::command]
pub async fn show_project_entry(
    app: tauri::AppHandle,
    project_dir: String,
    rel_path: String,
) -> Result<(), String> {
    let project = Path::new(&project_dir);
    let relative = Path::new(&rel_path);
    let action = display_action(project, relative)?;
    let target = project.join(relative);
    if action == DisplayAction::OpenContents && open_contents(&app, &target, "path_link").is_ok() {
        return Ok(());
    }
    app.opener()
        .reveal_item_in_dir(target)
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TempProject(PathBuf);

    impl TempProject {
        fn new(name: &str) -> Self {
            let dir =
                std::env::temp_dir().join(format!("open-folder-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(dir.join("資料 フォルダ")).unwrap();
            std::fs::write(dir.join("memo.md"), "# memo").unwrap();
            Self(dir)
        }

        fn root(&self) -> String {
            self.0.to_string_lossy().into_owned()
        }
    }

    impl Drop for TempProject {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn open_folder_accepts_folder_inside_project_with_mixed_separators() {
        let project = TempProject::new("inside");
        // ツリーは `${parentPath}/${node.name}` で組むので、Windows では区切りが混ざる。
        let path = format!("{}/資料 フォルダ", project.root());
        let got = check_target(&project.root(), &path).unwrap();
        assert_eq!(got, project.0.join("資料 フォルダ"));
        assert!(check_target(&project.root(), &project.root()).is_ok());
    }

    #[test]
    fn open_folder_rejects_file_and_missing_path() {
        let project = TempProject::new("kinds");
        let file = format!("{}/memo.md", project.root());
        assert_eq!(
            check_target(&project.root(), &file),
            Err(Refusal::NotDirectory)
        );
        let missing = format!("{}/無い", project.root());
        assert_eq!(
            check_target(&project.root(), &missing),
            Err(Refusal::Missing)
        );
    }

    #[test]
    fn conversation_entry_action_depends_on_existing_target() {
        let project = TempProject::new("entry");
        let action = |name: &str| display_action(&project.0, Path::new(name));
        assert_eq!(action("資料 フォルダ"), Ok(DisplayAction::OpenContents));
        assert_eq!(action("memo.md"), Ok(DisplayAction::Reveal));
        assert!(action("missing").is_err());
        assert!(action("../").is_err());
        assert!(action(&project.root()).is_err());
        #[cfg(target_os = "macos")]
        {
            std::fs::create_dir(project.0.join("Tool.app")).unwrap();
            assert_eq!(action("Tool.app"), Ok(DisplayAction::Reveal));
        }
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(std::env::temp_dir(), project.0.join("external")).unwrap();
            assert!(action("external").is_err());
        }
    }

    #[test]
    fn open_folder_rejects_paths_outside_project() {
        let project = TempProject::new("outside");
        let parent = project.0.parent().unwrap().to_string_lossy().into_owned();
        assert_eq!(
            check_target(&project.root(), &parent),
            Err(Refusal::OutsideProject)
        );
        // 前方一致の字面だけでは区別できない兄弟フォルダ。
        let sibling = format!("{}-other", project.root());
        assert_eq!(
            check_target(&project.root(), &sibling),
            Err(Refusal::OutsideProject)
        );
        let escape = format!("{}/資料 フォルダ/../..", project.root());
        assert_eq!(
            check_target(&project.root(), &escape),
            Err(Refusal::NotAbsolute)
        );
        assert_eq!(
            check_target(&project.root(), "資料 フォルダ"),
            Err(Refusal::NotAbsolute)
        );
    }

    #[test]
    fn open_folder_detects_macos_packages() {
        let project = TempProject::new("package");
        let bundle = project.0.join("Contents Only");
        std::fs::create_dir_all(bundle.join("Contents")).unwrap();
        std::fs::write(bundle.join("Contents/Info.plist"), "<plist/>").unwrap();
        assert!(is_macos_package(&bundle));
        assert!(is_macos_package(Path::new("/Applications/Safari.APP")));
        assert!(!is_macos_package(&project.0.join("資料 フォルダ")));
    }
}
