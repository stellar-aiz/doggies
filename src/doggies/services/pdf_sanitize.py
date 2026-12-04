"""PDF の中の「動くもの」（JavaScript・ほかのプログラムの起動・フォームの送信など）を取り除く（#3140 / #3337）。

desktop の共通の画面は PDF を WebView の標準の表示で見せる。PDF の中の JavaScript はその表示の中で動くので、
desktop（``desktop/src-tauri/src/pdf_guard.rs``）が印を見つけた PDF だけを、ここで作り直してから見せる。

作り直し方（同梱の pdfium だけを使う。依存を足さない）:

1. 新しい空の文書に、ページだけを取り込む（``FPDF_ImportPages``）。文書全体に付いた JavaScript・開いたときの動作・
   添付ファイルはページに付いていないので持ち込まれない
2. 各ページの注釈を平らにし（``FPDFPage_Flatten``。見た目のデータを持つ注釈は絵としてページに残る）、残った注釈を消す
3. もう一度、新しい文書にページを取り込む。2 で消した注釈の中身（入力欄の JavaScript など）が、どこからも参照されない
   まま 1 回目の文書に残るため、参照されるものだけを持ち込んで落とす

失うもの: リンク・コメント・入力欄などの注釈はすべて消える。見た目のデータを持たない入力欄は、見た目ごと消える。

作り直したあとで :func:`scan` をもう一度かけ、印が残っていたら失敗にする（作り直しを信じ切らない）。
"""

from __future__ import annotations

import ctypes
import re
import zlib
from dataclasses import dataclass

#: 「動くもの」の印。desktop の ``pdf_guard.rs`` の ``ACTIVE_NAMES`` と揃える（テストで照合）。
#: URI のリンクは数えない（リンクの多くは普通の PDF にあり、doggies のウィンドウの移動は navigation_guard が止める）。
ACTIVE_NAMES: tuple[str, ...] = (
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
)

#: 展開してよい量の上限。小さな PDF に巨大な圧縮データを仕込まれても、展開で詰まらないようにする。
MAX_INFLATED_BYTES = 64 * 1024 * 1024

_NAME_RE = re.compile(rb"/([A-Za-z0-9#]+)")
_STREAM_RE = re.compile(rb"stream\r?\n")


class PdfSanitizeError(Exception):
    """作り直せなかった。``kind`` は記録と画面の分岐に使う短い名前。"""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ScanResult:
    #: 見つかった「動くもの」の印の数（名前 → 数。0 のものは入れない）
    active: dict[str, int]
    #: 暗号化されている（中身の名前を読めないので、印が無くても安全とは言えない）
    encrypted: bool
    #: 展開の上限に達した（読み切れていない）
    truncated: bool


def _unescape(name: bytes) -> str:
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), name).decode("latin-1")


def scan(data: bytes) -> ScanResult:
    """生のバイト列と、Flate で圧縮されたストリーム（オブジェクトストリームを含む）を展開した中の名前を数える。

    名前の ``#xx`` の書き換え（``/J#61vaScript``）は元に戻してから比べる。
    """
    chunks = [data]
    inflated = 0
    truncated = False
    for match in _STREAM_RE.finditer(data):
        start = match.end()
        end = data.find(b"endstream", start)
        if end < 0:
            continue
        decoder = zlib.decompressobj()
        try:
            out = decoder.decompress(data[start:end], MAX_INFLATED_BYTES - inflated + 1)
        except zlib.error:
            continue  # Flate でないストリーム（画像など）
        inflated += len(out)
        if inflated > MAX_INFLATED_BYTES:
            truncated = True
            break
        chunks.append(out)
    counts: dict[str, int] = {}
    encrypted = False
    for chunk in chunks:
        for raw_name in _NAME_RE.findall(chunk):
            name = _unescape(raw_name)
            if name == "Encrypt":
                encrypted = True
            elif name in ACTIVE_NAMES:
                counts[name] = counts.get(name, 0) + 1
    return ScanResult(active=counts, encrypted=encrypted, truncated=truncated)


def _save(document) -> bytes:  # noqa: ANN001 — pypdfium2 の PdfDocument
    import pypdfium2.raw as raw

    blocks: list[bytes] = []

    @ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(raw.FPDF_FILEWRITE), ctypes.c_void_p, ctypes.c_ulong)
    def write_block(_self, data, size):  # noqa: ANN001, ANN202 — ctypes の callback
        blocks.append(ctypes.string_at(data, size))
        return 1

    writer = raw.FPDF_FILEWRITE()
    writer.version = 1
    writer.WriteBlock = ctypes.cast(write_block, type(writer.WriteBlock))
    if not raw.FPDF_SaveAsCopy(document.raw, ctypes.byref(writer), raw.FPDF_NO_INCREMENTAL):
        raise PdfSanitizeError("save_failed", "FPDF_SaveAsCopy failed")
    return b"".join(blocks)


def _import_pages(source):  # noqa: ANN001, ANN202 — pypdfium2 の PdfDocument
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    target = pdfium.PdfDocument.new()
    if not raw.FPDF_ImportPages(target.raw, source.raw, None, 0):
        raise PdfSanitizeError("import_failed", "FPDF_ImportPages failed")
    return target


def sanitize(data: bytes) -> tuple[bytes, dict]:
    """作り直した PDF と、記録に残す情報（ページ数・平らにしたページ・消した注釈）を返す。"""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    try:
        source = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:  # 壊れている・PDF でない・パスワードが要る
        raise PdfSanitizeError("unreadable", str(exc)) from exc
    first = _import_pages(source)
    flattened = removed = 0
    for index in range(len(first)):
        page = first[index]
        flattened += int(raw.FPDFPage_Flatten(page.raw, raw.FLAT_NORMALDISPLAY) == raw.FLATTEN_SUCCESS)
        page.close()
        page = first[index]  # 平らにしたあとは開き直す（pdfium の FPDFPage_Flatten の注意）
        for annot in range(raw.FPDFPage_GetAnnotCount(page.raw) - 1, -1, -1):
            removed += int(bool(raw.FPDFPage_RemoveAnnot(page.raw, annot)))
        raw.FPDFPage_GenerateContent(page.raw)
        page.close()
    second = _import_pages(pdfium.PdfDocument(_save(first)))
    output = _save(second)
    after = scan(output)
    if after.active:
        raise PdfSanitizeError("residue", f"active names remain: {sorted(after.active)}")
    return output, {"pages": len(second), "flattened_pages": flattened, "removed_annots": removed}
