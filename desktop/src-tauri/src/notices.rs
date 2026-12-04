// 同梱の第三者ライセンス告知（`THIRD_PARTY_NOTICES.md`）を、利用者が選んだ場所へ書き出す
// primitive（#2096）。`sbom.rs` と同じ理由・同じ形。
//
// **汎用化せず並置する。** `export_sbom` を「許可ファイル名のリスト」を取る command に
// 広げると、呼び出し側が名前を渡す設計になり、`sbom.rs` が明言している「書き出しだけを
// 名前と実装で縛る」という意図が壊れる（任意ファイルの持ち出しへの距離が縮む）。読み元を
// 定数 1 つで縛るという性質を保つには、読み元ごとに command を置くのが正しい。
//
// license 本文（`licenses/<SPDX-id>.txt`）は書き出さない。告知は本文の在り処を相対リンクで
// 指しており、本文そのものは配布物の中にある —— 画面から保存するのは「何が入っているか・
// どの条件かを 1 枚で辿れる文書」で足りる。

use std::path::Path;

/// 読み元として受け付けるファイル名。`doggies deps notices --json` が返した `source` 以外の
/// パスを渡されても、これ以外の綴りなら書き出さない（任意ファイルの持ち出しにしない）。
const NOTICES_FILENAME: &str = "THIRD_PARTY_NOTICES.md";

/// `src_path`（同梱の告知）を `dest_path` へコピーする。
///
/// `dest_path` は利用者がネイティブの保存ダイアログで選んだ絶対パス。`src_path` は
/// `doggies deps notices --json` が返した `source` で、ファイル名が `THIRD_PARTY_NOTICES.md`
/// であることだけを検証する。
#[tauri::command]
pub fn export_notices(src_path: String, dest_path: String) -> Result<(), String> {
    let src = Path::new(&src_path);
    if src.file_name().and_then(|n| n.to_str()) != Some(NOTICES_FILENAME) {
        return Err(format!("not a third-party notices file: {src_path}"));
    }
    std::fs::copy(src, Path::new(&dest_path)).map_err(|e| format!("{dest_path}: {e}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn copies_bundled_notices_to_chosen_destination() {
        let dir = std::env::temp_dir().join(format!("notices-export-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join(NOTICES_FILENAME);
        std::fs::write(&src, "# Third-Party Notices\n").unwrap();
        let dest = dir.join("out.md");

        export_notices(
            src.to_string_lossy().into_owned(),
            dest.to_string_lossy().into_owned(),
        )
        .unwrap();
        assert_eq!(
            std::fs::read_to_string(&dest).unwrap(),
            "# Third-Party Notices\n"
        );

        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn rejects_sources_that_are_not_the_notices() {
        let dir = std::env::temp_dir().join(format!("notices-export-reject-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join("secrets.md");
        std::fs::write(&src, "token").unwrap();
        let dest = dir.join("out.md");

        let err = export_notices(
            src.to_string_lossy().into_owned(),
            dest.to_string_lossy().into_owned(),
        );
        assert!(err.is_err(), "non-notices source must be rejected: {err:?}");
        assert!(!dest.exists(), "rejected export must not write anything");

        std::fs::remove_dir_all(&dir).unwrap();
    }
}
