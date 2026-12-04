// #3140: 種類ごとの動きの表（FILE_KINDS）と、Rust 側の許可リスト（既定のアプリで開く・中身の読み口）が
// 食い違わないことを固定する。画面だけ広げても Rust が断る／Rust だけ広げても画面に出ない、を防ぐ。
import { describe, expect, it } from "vitest"
import fsreadSource from "../../src-tauri/src/fsread.rs?raw"
import { FILE_KINDS, fileKindOf, IMAGE_MIME } from "./project-paths"
import { decodeText, removedLabels, splitPdfResponse } from "./file-preview"

/** fsread.rs の `const NAME: [&str; N] = [...]` の中身。 */
function rustList(name: string): string[] {
  const match = new RegExp(`const ${name}: \\[&str; (\\d+)\\] = \\[([^\\]]*)\\]`).exec(fsreadSource)
  if (!match) throw new Error(`${name} not found in fsread.rs`)
  const items = [...match[2].matchAll(/"([^"]+)"/g)].map((m) => m[1])
  expect(items).toHaveLength(Number(match[1]))
  return items.sort()
}

const extsWhere = (pick: (kind: (typeof FILE_KINDS)[string]) => boolean) =>
  Object.entries(FILE_KINDS).filter(([, kind]) => pick(kind)).map(([ext]) => ext).sort()

describe("種類ごとの動きの表と Rust 側の許可リスト（#3140）", () => {
  it("「既定のアプリで開く」を出す種類 = Rust の OPENABLE_EXTENSIONS", () => {
    expect(extsWhere((kind) => kind.openWithApp)).toEqual(rustList("OPENABLE_EXTENSIONS"))
  })

  it("すぐ既定のアプリで開く種類は、Rust も開くことを許している", () => {
    const openable = rustList("OPENABLE_EXTENSIONS")
    for (const ext of extsWhere((kind) => kind.onClick === "open")) expect(openable).toContain(ext)
  })

  it("text・pdf の中身を表示する種類 = Rust の読み口の一覧、画像 = 画像の読み口の一覧", () => {
    expect(extsWhere((kind) => kind.view === "text")).toEqual(rustList("TEXT_PREVIEW_EXTENSIONS"))
    expect(extsWhere((kind) => kind.view === "pdf")).toEqual(rustList("PDF_PREVIEW_EXTENSIONS"))
    expect(extsWhere((kind) => kind.view === "image")).toEqual(rustList("IMAGE_EXTENSIONS"))
    expect(extsWhere((kind) => kind.view === "image")).toEqual(Object.keys(IMAGE_MIME).sort())
  })

  it(".py は中身を表示するが、既定のアプリでは開かない（実行されうるため）", () => {
    expect(FILE_KINDS.py).toEqual({ view: "text", openWithApp: false, onClick: "preview" })
    expect(rustList("OPENABLE_EXTENSIONS")).not.toContain("py")
  })

  it("判定は最後の拡張子だけで、大文字・小文字を区別しない。表にない・末尾が . の名前は null", () => {
    expect(fileKindOf("3_Work/資料.PDF")?.view).toBe("pdf")
    expect(fileKindOf("3_Work/資料.pdf.exe")).toBeNull()
    expect(fileKindOf("3_Work/資料.pdf.")).toBeNull()
    expect(fileKindOf("3_Work/Makefile")).toBeNull()
    expect(fileKindOf("3_Work/link.lnk")).toBeNull()
  })

  it("Office が開いている間の一時ファイル（~$ で始まる名前）は何もしない", () => {
    expect(fileKindOf("3_Work/v1/~$提案資料.pptx")).toBeNull()
    expect(fileKindOf("~$業務構造.xlsx")).toBeNull()
    expect(fileKindOf("3_Work/v1/提案資料.pptx")?.view).toBe("notice")
  })
})

describe("テキストの文字コード（#3140）", () => {
  const bytes = (values: number[]) => new Uint8Array(values).buffer

  it("UTF-8 は先頭の BOM を取り除いて読む", () => {
    expect(decodeText(bytes([0xef, 0xbb, 0xbf, 0xe3, 0x81, 0x82]), "utf-8")).toBe("あ")
  })

  it("Shift_JIS は UTF-8 としては読めず（null）、Shift_JIS では読める", () => {
    const sjis = bytes([0x82, 0xa0, 0x82, 0xa2])
    expect(decodeText(sjis, "utf-8")).toBeNull()
    expect(decodeText(sjis, "shift_jis")).toBe("あい")
  })
})

describe("PDF の無害化のレイヤーの返り値（#3337）", () => {
  const raw = (text: string) => new TextEncoder().encode(text).buffer

  it("1 行目の見せ方と、改行に続く PDF のバイト列に分ける", () => {
    const { pdf, bytes } = splitPdfResponse(raw('{"view":"sanitized","found":{"JS":2}}\n%PDF-1.7\nbody'))
    expect(pdf).toEqual({ view: "sanitized", found: { JS: 2 } })
    expect(new TextDecoder().decode(bytes)).toBe("%PDF-1.7\nbody")
  })

  it("PDF として読めないときは理由を取り出し、バイト列は空になる", () => {
    const { pdf, bytes } = splitPdfResponse(raw('{"view":"not_pdf","reason":"no_trailer"}\n'))
    expect(pdf).toEqual({ view: "not_pdf", reason: "no_trailer" })
    expect(bytes.byteLength).toBe(0)
  })

  it("形が違えば例外にする（黙って元の PDF を見せない）", () => {
    expect(() => splitPdfResponse(raw("%PDF-1.7"))).toThrow()
    expect(() => splitPdfResponse(raw('{"view":"raw"}\n%PDF'))).toThrow()
  })
})

describe("無害化で取り除いたものの名前（#3337）", () => {
  it("印を利用者に伝わる名前にまとめ、並びを固定する", () => {
    expect(removedLabels({ Launch: 1, JS: 2, JavaScript: 3 })).toEqual(["スクリプト", "ほかのプログラムの起動"])
    expect(removedLabels({ AA: 1, EmbeddedFile: 1 })).toEqual(["開いたときや操作したときに自動で動く処理", "添付ファイル"])
  })

  it("知らない名前は「そのほか」、印が無いまま作り直したときは「確かめきれなかった」と出す", () => {
    expect(removedLabels({ Unknown: 1 })).toEqual(["そのほかの動くもの"])
    expect(removedLabels({})).toEqual(["確かめきれなかった動くもの"])
  })
})
