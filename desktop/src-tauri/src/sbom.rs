// 同梱 SBOM（`sbom.cdx.json`）を、利用者が選んだ場所へ書き出す primitive（#2094）。
//
// desktop は外部 I/O を doggies subprocess に一本化しているが（lib.rs 冒頭）、ここは
// 「Rust 側でしか実装できない」側に落ちる: **Tauri webview では `<a download>` が効かない**
// ので、保存は OS の Save ダイアログ（tauri-plugin-dialog、JS 側 API）で決めた宛先へ
// ネイティブに書くしかない。汎用の「どこへでも書ける」command は置かず、SBOM の
// 書き出しだけを名前と実装で縛る（`fsread.rs` の write が project 内に縛られているのと
// 同じ考え方で、こちらは**読み元**を縛る）。
//
// renderer が持っている JSON を書き戻すのではなく**元ファイルを複製する**のは、情シスへ
// 渡るものを配布物に載っているものとバイト単位で同じにするため（再シリアライズの揺れを
// 挟まない）。あわせて 1MB 級の本文を IPC でもう一往復させずに済む。

use std::path::Path;

/// 読み元として受け付けるファイル名。`doggies deps sbom --json` が返した `source` 以外の
/// パスを渡されても、これ以外の綴りなら書き出さない（任意ファイルの持ち出しにしない）。
const SBOM_FILENAME: &str = "sbom.cdx.json";

/// `src_path`（同梱 SBOM）を `dest_path` へコピーする。
///
/// `dest_path` は利用者がネイティブの保存ダイアログで選んだ絶対パス。`src_path` は
/// `doggies deps sbom --json` が返した `source` で、ファイル名が `sbom.cdx.json` で
/// あることだけを検証する。
#[tauri::command]
pub fn export_sbom(src_path: String, dest_path: String) -> Result<(), String> {
    let src = Path::new(&src_path);
    if src.file_name().and_then(|n| n.to_str()) != Some(SBOM_FILENAME) {
        return Err(format!("not an SBOM file: {src_path}"));
    }
    std::fs::copy(src, Path::new(&dest_path)).map_err(|e| format!("{dest_path}: {e}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn copies_bundled_sbom_to_chosen_destination() {
        let dir = std::env::temp_dir().join(format!("sbom-export-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join(SBOM_FILENAME);
        std::fs::write(&src, r#"{"bomFormat":"CycloneDX"}"#).unwrap();
        let dest = dir.join("out.json");

        export_sbom(
            src.to_string_lossy().into_owned(),
            dest.to_string_lossy().into_owned(),
        )
        .unwrap();
        assert_eq!(
            std::fs::read_to_string(&dest).unwrap(),
            r#"{"bomFormat":"CycloneDX"}"#
        );

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn rejects_sources_that_are_not_the_sbom() {
        let dir = std::env::temp_dir().join(format!("sbom-export-reject-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join("secrets.json");
        std::fs::write(&src, "{}").unwrap();
        let dest = dir.join("out.json");

        let err = export_sbom(
            src.to_string_lossy().into_owned(),
            dest.to_string_lossy().into_owned(),
        );
        assert!(err.is_err(), "non-SBOM source must be rejected: {err:?}");
        assert!(!dest.exists(), "rejected export must not write anything");

        std::fs::remove_dir_all(&dir).unwrap();
    }
}
