// PDF の無害化レイヤー（#3140 / #3337）。共通の画面に出す PDF は、すべてここを通る。
//
// 共通の画面は PDF を WebView の標準の表示で見せ、PDF の中の JavaScript はその表示の中で動く（2026-11-16 の実機確認）。
// 会議（2026-11-19）で「スイッチを継ぎ足さず、無害化のレイヤーを必ず通し、要らなければそのまま通す」と決めたので、
// どの PDF にも同じ手順を踏む:
//
// 1. 調べる（`scan`）。Flate で圧縮されたストリーム（オブジェクトストリームを含む）を展開し、名前の `#xx` の
//    書き換えを戻してから「動くもの」の印（`ACTIVE_NAMES`）を数える。暗号化されている・展開しきれないときは
//    「印が無い」と言い切れないので、無害化に回す
// 2. 印があれば無害化する。無害化の中身は呼び出し側が渡す（今は同梱の doggies の `file sanitize-pdf`。
//    `pdf_preview.rs`）。レイヤーは中身を知らないので、方法を変えてもレイヤーと画面は変わらない
// 3. 無害化した結果をもう一度調べ、印が残っていたら無害化できなかったものとして扱う（無害化を信じ切らない）
//
// その前に、先頭 1024 バイトの `%PDF-` と末尾 1024 バイトの `startxref` を確かめる。
// どちらかの印が無い、または暗号化されていない PDF を無害化で開けなかった場合は、PDF ビューアに渡さない。
// 渡すと WebView の PDF ビューアが「このファイルを開くことができません」を出し、その「最新の情報に更新」で
// doggies の画面ごと読み直されて、ファイルではなく doggies が悪いように見えた（2026-11-19 の実機確認）。
//
// 結果は 4 つのどれか: PDF として読めない（not_pdf）／そのまま（as_is）／無害化した（sanitized）／確認が要る（needs_consent）。
// 画面はこの 4 つを描き分けるだけで、PDF の中身については判断しない。
//
// 印の一覧と数え方は Python 側の `src/doggies/services/pdf_sanitize.py`（無害化の後の確認に使う）と揃え、
// `tests/fixtures/pdf/expected_scan.json` で両方が同じ結果を出すことを固定する。

use std::collections::BTreeMap;
use std::future::Future;
use std::io::Read;

use flate2::read::ZlibDecoder;
use serde::Serialize;

/// 「動くもの」の印。URI のリンクは数えない（普通の PDF の多くにあり、doggies のウィンドウの移動は
/// `navigation_guard` が止める）。`pdf_sanitize.py` の `ACTIVE_NAMES` と同じ並び（Python のテストで照合）。
pub const ACTIVE_NAMES: [&str; 11] = [
    "JavaScript",
    "JS",
    "AA",
    "Launch",
    "SubmitForm",
    "ImportData",
    "RichMedia",
    "XFA",
    "GoToR",
    "GoToE",
    "EmbeddedFile",
];

/// 展開してよい量の上限。小さな PDF に巨大な圧縮データを仕込まれても詰まらないようにする（Python 側と同じ）。
pub const MAX_INFLATED_BYTES: usize = 64 * 1024 * 1024;

#[derive(Debug, Default, PartialEq, Eq)]
pub struct Scan {
    /// 見つかった印の数（0 のものは入れない）
    pub active: BTreeMap<String, usize>,
    /// 暗号化されている（`/Encrypt`）
    pub encrypted: bool,
    /// 展開の上限に達した
    pub truncated: bool,
}

impl Scan {
    /// 「動くものは無い」と言い切れるか。
    pub fn is_clean(&self) -> bool {
        self.active.is_empty() && !self.encrypted && !self.truncated
    }
}

fn find(haystack: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    if from > haystack.len() {
        return None;
    }
    haystack[from..]
        .windows(needle.len())
        .position(|w| w == needle)
        .map(|i| i + from)
}

/// `stream` の直後の改行（`\r\n` か `\n`）の次から、次の `endstream` の手前までを返す。
/// Python 側の正規表現 `stream\r?\n` と同じく、`endstream` の中の `stream` にも当たる（展開に失敗して捨てられる）。
fn streams(data: &[u8]) -> Vec<&[u8]> {
    let mut out = Vec::new();
    let mut at = 0;
    while let Some(i) = find(data, b"stream", at) {
        let mut start = i + b"stream".len();
        at = start;
        if data.get(start) == Some(&b'\r') {
            start += 1;
        }
        if data.get(start) != Some(&b'\n') {
            continue;
        }
        start += 1;
        if let Some(end) = find(data, b"endstream", start) {
            out.push(&data[start..end]);
        }
    }
    out
}

fn hex(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// `/` に続く `[A-Za-z0-9#]+` を名前として取り出し、`#xx` を戻す（Python 側の `/([A-Za-z0-9#]+)` と同じ）。
fn names(chunk: &[u8], mut visit: impl FnMut(&[u8])) {
    let mut i = 0;
    while i < chunk.len() {
        if chunk[i] != b'/' {
            i += 1;
            continue;
        }
        let start = i + 1;
        let mut end = start;
        while end < chunk.len() && (chunk[end].is_ascii_alphanumeric() || chunk[end] == b'#') {
            end += 1;
        }
        if end > start {
            let raw = &chunk[start..end];
            let mut name = Vec::with_capacity(raw.len());
            let mut j = 0;
            while j < raw.len() {
                if raw[j] == b'#' && j + 2 < raw.len() {
                    if let (Some(h), Some(l)) = (hex(raw[j + 1]), hex(raw[j + 2])) {
                        name.push(h * 16 + l);
                        j += 3;
                        continue;
                    }
                }
                name.push(raw[j]);
                j += 1;
            }
            visit(&name);
        }
        i = end.max(start);
    }
}

/// 生のバイト列と、展開できた Flate のストリームの中の名前を数える。
pub fn scan(data: &[u8]) -> Scan {
    let mut chunks: Vec<std::borrow::Cow<[u8]>> = vec![std::borrow::Cow::Borrowed(data)];
    let mut inflated = 0usize;
    let mut truncated = false;
    for stream in streams(data) {
        let mut out = Vec::new();
        let limit = (MAX_INFLATED_BYTES - inflated + 1) as u64;
        if ZlibDecoder::new(stream).take(limit).read_to_end(&mut out).is_err() {
            continue; // Flate でないストリーム（画像など）
        }
        inflated += out.len();
        if inflated > MAX_INFLATED_BYTES {
            truncated = true;
            break;
        }
        chunks.push(std::borrow::Cow::Owned(out));
    }
    let mut result = Scan {
        truncated,
        ..Scan::default()
    };
    for chunk in &chunks {
        names(chunk, |name| {
            if name == b"Encrypt" {
                result.encrypted = true;
            } else if let Some(hit) = ACTIVE_NAMES.iter().find(|n| n.as_bytes() == name) {
                *result.active.entry((*hit).to_string()).or_default() += 1;
            }
        });
    }
    result
}

/// PDF の先頭の印（`%PDF-`）が、最初の 1024 バイトの中にあるか（PDF の仕様と多くのビューアが許す範囲）。
pub fn looks_like_pdf(data: &[u8]) -> bool {
    find(&data[..data.len().min(1024)], b"%PDF-", 0).is_some()
}

/// PDF の終わりの印（`startxref`）が、最後の 1024 バイトの中にあるか。
pub fn has_pdf_trailer(data: &[u8]) -> bool {
    find(data, b"startxref", data.len().saturating_sub(1024)).is_some()
}

/// 画面に渡す見せ方。PDF のバイト列の前に 1 行の JSON として付ける（`pdf_preview.rs`）。
#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(tag = "view", rename_all = "snake_case")]
pub enum PdfView {
    /// PDF として読めない。理由だけを渡し、doggies の案内を出す
    NotPdf { reason: String },
    /// 印が無かった。元のまま見せる
    AsIs,
    /// 印があったので無害化した。`found` は元の PDF にあった印
    Sanitized { found: BTreeMap<String, usize> },
    /// 無害化できなかった・確かめきれなかった。利用者が「表示する」と選んだときだけ元のまま見せる
    NeedsConsent {
        reason: String,
        found: BTreeMap<String, usize>,
    },
}

/// 無害化のレイヤー。どの PDF もここを通す。`sanitize` は無害化の中身（失敗は短い理由を返す）。
/// 戻り値は見せ方と、見せるバイト列（as_is・needs_consent は元、sanitized は無害化したもの）。
pub async fn prepare<F, Fut>(data: Vec<u8>, sanitize: F) -> (PdfView, Vec<u8>)
where
    F: FnOnce(Vec<u8>) -> Fut,
    Fut: Future<Output = Result<Vec<u8>, String>>,
{
    if !looks_like_pdf(&data) {
        return (PdfView::NotPdf { reason: "no_header".into() }, Vec::new());
    }
    if !has_pdf_trailer(&data) {
        return (PdfView::NotPdf { reason: "no_trailer".into() }, Vec::new());
    }
    let before = scan(&data);
    if before.is_clean() {
        return (PdfView::AsIs, data);
    }
    let found = before.active;
    match sanitize(data.clone()).await {
        Ok(cleaned) => {
            let after = scan(&cleaned);
            if after.is_clean() {
                (PdfView::Sanitized { found }, cleaned)
            } else {
                (
                    PdfView::NeedsConsent {
                        reason: "residue".into(),
                        found,
                    },
                    data,
                )
            }
        }
        Err(reason) if reason == "unreadable" && !before.encrypted => {
            (PdfView::NotPdf { reason }, Vec::new())
        }
        Err(reason) => (PdfView::NeedsConsent { reason, found }, data),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const EXPECTED: &str = include_str!("../../../tests/fixtures/pdf/expected_scan.json");
    const ENCRYPTED_PDF: &[u8] = b"%PDF-1.7\ntrailer\n<< /Encrypt 9 0 R >>\nstartxref\n0\n%%EOF\n";

    fn fixture(name: &str) -> Vec<u8> {
        std::fs::read(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../tests/fixtures/pdf")
                .join(name),
        )
        .unwrap()
    }

    fn block_on<T>(future: impl Future<Output = T>) -> T {
        tauri::async_runtime::block_on(future)
    }

    #[test]
    fn scan_matches_the_shared_expectation_with_python() {
        let expected: BTreeMap<String, serde_json::Value> = serde_json::from_str(EXPECTED).unwrap();
        assert!(!expected.is_empty());
        for (name, want) in expected {
            let data = fixture(&name);
            if name != "fake_html.pdf" {
                assert!(has_pdf_trailer(&data), "{name}");
            }
            let got = scan(&data);
            let want_active: BTreeMap<String, usize> =
                serde_json::from_value(want["active"].clone()).unwrap();
            assert_eq!(got.active, want_active, "{name}");
            assert_eq!(got.encrypted, want["encrypted"].as_bool().unwrap(), "{name}");
            assert!(!got.truncated, "{name}");
        }
    }

    #[test]
    fn scan_unescapes_hex_names_and_ignores_uri() {
        assert_eq!(scan(b"/J#61vaScript /URI /JS").active.len(), 2);
        assert!(scan(b"/URI (https://example.com)").is_clean());
        assert!(scan(b"/Encrypt 5 0 R").encrypted);
    }

    #[test]
    fn scan_stops_inflating_at_the_limit() {
        // 上限より大きく展開されるストリーム。上限で止め、「言い切れない」にする。
        let mut encoder =
            flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::best());
        std::io::Write::write_all(&mut encoder, &vec![b'a'; MAX_INFLATED_BYTES + 10]).unwrap();
        let mut data = b"1 0 obj\n<< >>\nstream\n".to_vec();
        data.extend(encoder.finish().unwrap());
        data.extend(b"\nendstream\n");
        let result = scan(&data);
        assert!(result.truncated);
        assert!(!result.is_clean());
    }

    #[test]
    fn not_a_pdf_is_stopped_before_the_viewer_without_sending_bytes() {
        let (view, out) = block_on(prepare(fixture("fake_html.pdf"), |_| async {
            panic!("must not sanitize a non-PDF")
        }));
        assert!(matches!(view, PdfView::NotPdf { reason } if reason == "no_header"));
        assert!(out.is_empty());
        assert!(looks_like_pdf(b"\xef\xbb\xbf  %PDF-1.7\n"));
        let mut late = vec![b' '; 2000];
        late.extend(b"%PDF-1.7");
        assert!(!looks_like_pdf(&late));
    }

    #[test]
    fn incomplete_pdf_is_stopped_before_sanitizing_without_sending_bytes() {
        let mut data = fixture("clean_pages5.pdf");
        data.truncate(data.len() / 2);
        let (view, out) = block_on(prepare(data, |_| async {
            panic!("must not sanitize an incomplete PDF")
        }));
        assert!(matches!(view, PdfView::NotPdf { reason } if reason == "no_trailer"));
        assert!(out.is_empty());
    }

    #[test]
    fn trailer_must_be_within_the_last_1024_bytes() {
        let mut data = fixture("clean_pages5.pdf");
        data.resize(data.len() + 2000, b'\n');
        assert!(!has_pdf_trailer(&data));
    }

    #[test]
    fn clean_pdf_passes_through_without_calling_the_sanitizer() {
        let data = fixture("clean_pages5.pdf");
        let (view, out) = block_on(prepare(data.clone(), |_| async {
            panic!("must not sanitize a clean PDF")
        }));
        assert_eq!(view, PdfView::AsIs);
        assert_eq!(out, data);
    }

    #[test]
    fn active_pdf_is_shown_sanitized_when_the_result_is_clean() {
        let clean = fixture("clean_pages5.pdf");
        let (view, out) = block_on(prepare(fixture("js_launch_uri.pdf"), |_| {
            let clean = clean.clone();
            async move { Ok(clean) }
        }));
        assert!(matches!(view, PdfView::Sanitized { ref found } if found["JavaScript"] == 3));
        assert_eq!(out, clean);
    }

    #[test]
    fn residue_after_sanitizing_needs_consent_and_keeps_the_original() {
        let original = fixture("objstm_js.pdf");
        let (view, out) = block_on(prepare(original.clone(), |data| async move { Ok(data) }));
        assert!(matches!(view, PdfView::NeedsConsent { ref reason, .. } if reason == "residue"));
        assert_eq!(out, original);
    }

    #[test]
    fn unreadable_unencrypted_pdf_is_stopped_without_sending_bytes() {
        let (view, out) = block_on(prepare(fixture("widget_aa_js.pdf"), |_| async {
            Err("unreadable".to_string())
        }));
        assert!(matches!(view, PdfView::NotPdf { reason } if reason == "unreadable"));
        assert!(out.is_empty());
    }

    #[test]
    fn sanitizer_timeout_needs_consent_and_keeps_the_original() {
        let original = fixture("widget_aa_js.pdf");
        let (view, out) = block_on(prepare(original.clone(), |_| async {
            Err("timeout".to_string())
        }));
        assert!(matches!(view, PdfView::NeedsConsent { reason, .. } if reason == "timeout"));
        assert_eq!(out, original);
    }

    #[test]
    fn unreadable_encrypted_pdf_needs_consent_and_keeps_the_original() {
        let (view, out) = block_on(prepare(ENCRYPTED_PDF.to_vec(), |_| async {
            Err("unreadable".to_string())
        }));
        assert!(matches!(view, PdfView::NeedsConsent { ref reason, .. } if reason == "unreadable"));
        assert_eq!(out, ENCRYPTED_PDF);
    }

    #[test]
    fn encrypted_pdf_goes_through_the_sanitizer_even_without_active_names() {
        let encrypted = ENCRYPTED_PDF.to_vec();
        let clean = fixture("clean_pages5.pdf");
        let (view, _) = block_on(prepare(encrypted, |_| {
            let clean = clean.clone();
            async move { Ok(clean) }
        }));
        assert!(matches!(view, PdfView::Sanitized { ref found } if found.is_empty()));
    }
}
