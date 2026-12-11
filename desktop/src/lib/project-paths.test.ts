// 返答文からプロジェクト相対パスを拾う純関数（#1953 AC-8）。
import { describe, expect, it } from "vitest"
import { imageProjectPath, linkProjectPath, splitProjectPaths, wholeProjectPath, workPathCandidates } from "./project-paths"

/** 検出されたパスだけを取り出す。 */
const paths = (text: string) => splitProjectPaths(text).flatMap((s) => (s.path ? [s.path] : []))

describe("splitProjectPaths", () => {
  it("標準フォルダから始まるパスを拾う", () => {
    expect(paths("完了しました。保存先: 3_Work/20260904_1030_売上分析/v1/plan.md")).toEqual([
      "3_Work/20260904_1030_売上分析/v1/plan.md",
    ])
  })

  it("標準フォルダ 6 種すべてが起点になる", () => {
    const dirs = [
      "0_KeyContext",
      "1_Communication",
      "2_Data",
      "3_Work",
      "8_SubProject",
      "9_FinalOutput",
    ]
    for (const dir of dirs) {
      expect(paths(`${dir}/a.md を見てください`), dir).toEqual([`${dir}/a.md`])
    }
  })

  it("新しい標準フォルダ配下のパスを拾い、旧名 1_Meeting はリンクにしない（#3162）", () => {
    const text =
      "1_Communication/Minutes/x.md と 3_Knowledge/index.md と 8_SubProject/a/0_KeyContext/charter.md と 1_Meeting/Minutes/x.md"
    expect(paths(text)).toEqual([
      "1_Communication/Minutes/x.md",
      "8_SubProject/a/0_KeyContext/charter.md",
    ])
    expect(splitProjectPaths(text).at(-1)).toEqual({ text: " と 1_Meeting/Minutes/x.md" })
  })

  it("1 文中の複数パスをすべて拾い、素のテキストは順序を保って残る", () => {
    const segments = splitProjectPaths("2_Data/売上.csv を読んで 3_Work/t/v1/plan.md に書きました")
    expect(segments.map((s) => s.text)).toEqual([
      "2_Data/売上.csv",
      " を読んで ",
      "3_Work/t/v1/plan.md",
      " に書きました",
    ])
    expect(segments.map((s) => s.path)).toEqual(["2_Data/売上.csv", undefined, "3_Work/t/v1/plan.md", undefined])
  })

  it("日本語が直後に続いてもパスの末尾を飲み込まない", () => {
    expect(paths("3_Work/t/v1/plan.md を更新しました。")).toEqual(["3_Work/t/v1/plan.md"])
    expect(paths("3_Work/t/v1/plan.mdを更新しました。")).toEqual(["3_Work/t/v1/plan.md"])
    expect(paths("（3_Work/t/v1/plan.md）に保存")).toEqual(["3_Work/t/v1/plan.md"])
  })

  it("末尾の句読点・スラッシュは落とす", () => {
    expect(paths("保存先は 3_Work/t/v1/outputs/ です")).toEqual(["3_Work/t/v1/outputs"])
    expect(paths("3_Work/t/v1/plan.md, 3_Work/t/v1/data-cleansing.md")).toEqual([
      "3_Work/t/v1/plan.md",
      "3_Work/t/v1/data-cleansing.md",
    ])
  })

  it("URL の途中や語の一部はリンクにしない", () => {
    expect(paths("https://example.com/3_Work/t/v1/plan.md を参照")).toEqual([])
    expect(paths("my3_Work/t/plan.md")).toEqual([])
    expect(paths("/abs/3_Work/t/plan.md")).toEqual([])
  })

  it("標準フォルダ名だけ・普通の単語・パスの無い文はリンクにしない", () => {
    expect(paths("3_Work/ 配下を見てください")).toEqual([])
    expect(paths("3_Work を開いてください")).toEqual([])
    expect(splitProjectPaths("分析が完了しました")).toEqual([{ text: "分析が完了しました" }])
  })

  it("空文字は空配列（描画側が map するだけで済む）", () => {
    expect(splitProjectPaths("")).toEqual([])
  })
})

describe("wholeProjectPath（#3628）", () => {
  it("末尾の / の有無によらず同じ開く先を返す", () => {
    for (const root of ["3_Work", "9_FinalOutput"]) {
      expect(wholeProjectPath(`${root}/sample/v1/outputs/`)).toBe(`${root}/sample/v1/outputs`)
      expect(wholeProjectPath(`${root}/sample/v1/outputs`)).toBe(`${root}/sample/v1/outputs`)
    }
    expect(wholeProjectPath("3_Work/t/v1/plan.md")).toBe("3_Work/t/v1/plan.md")
  })

  it("全体が 1 つのパスでなければ null（標準フォルダ名だけ・文・二重の / ・未知のフォルダ）", () => {
    for (const text of ["3_Work/", "保存先 3_Work/a/", "3_Work/a//", "3_Work/a.md.", "5_Work/a/", "npm run build", ""]) {
      expect(wholeProjectPath(text)).toBeNull()
    }
  })

  // Issue #143: 作業名に全角の括弧・中黒・空白があっても、範囲が明示された文字列は丸ごと 1 つのパス。
  it.each([
    "3_Work/20261211_1326_コメント第2章（旧p13-17）対応/v1/outputs/a.pptx",
    "3_Work/20261211_1050_小売・物流の調査/v1/outputs/a.md",
    "3_Work/20261211_1105_提案書 第1章の再構成/v1/outputs/a.pptx",
  ])("作業名の記号を含んでもそのまま返す: %s（AC-1, AC-2）", (path) => {
    expect(wholeProjectPath(path)).toBe(path)
  })

  it("プロジェクトの外・URL・標準フォルダ以外・区切りの崩れは null（AC-3）", () => {
    for (const text of [
      "3_Work/../x.md",
      "3_Work//x.md",
      "/3_Work/x.md",
      "https://example.com/3_Work/x.md",
      "3_Work",
      "notes/x.md",
      "3_Work/a\\b.md",
      "3_Work/a.md?x=1",
      "3_Work/a.md#top",
      "3_Work/a\nb.md",
      "3_Work/./a.md",
      "3_Work/a /b.md",
    ]) {
      expect(wholeProjectPath(text)).toBeNull()
    }
  })

  it("地の文の切り出しは変わらない（AC-4）", () => {
    for (const text of ["（3_Work/t/v1/plan.md）に保存", "3_Work/t/v1/plan.mdを更新しました"]) {
      expect(splitProjectPaths(text).filter((seg) => seg.path).map((seg) => seg.path)).toEqual(["3_Work/t/v1/plan.md"])
    }
  })
})

describe("linkProjectPath（#2861, Issue #143）", () => {
  it("エンコードされた宛先を元の文字に戻し、表記と開く先を返す", () => {
    const raw = "3_Work/20261211_1105_提案書 第1章の再構成/v1/outputs/"
    expect(linkProjectPath(encodeURI(raw))).toEqual({ label: raw, path: raw.slice(0, -1) })
  })

  it("不正なエンコードは原文のまま判定する", () => {
    expect(linkProjectPath("3_Work/a%E0/b.md")).toEqual({ label: "3_Work/a%E0/b.md", path: "3_Work/a%E0/b.md" })
  })

  it("外部 URL・プロジェクトの外・空はパスにしない", () => {
    for (const href of [undefined, "", "https://example.com/3_Work/a.md", "../3_Work/a.md", "/3_Work/a.md"]) {
      expect(linkProjectPath(href), String(href)).toBeNull()
    }
  })
})

describe("imageProjectPath（#2962）", () => {
  it("標準フォルダに限らず、プロジェクト相対の画像を開く先にする", () => {
    expect(imageProjectPath("docs/%E5%9B%B3.png")).toBe("docs/図.png")
  })

  it("画像でない・URL の続き・不正なエンコード・外を指す宛先は null", () => {
    for (const src of [undefined, "docs/a.md", "docs/a.png?x=1", "docs/a.png#top", "docs/%E0.png", "../a.png", "https://example.com/a.png"]) {
      expect(imageProjectPath(src), String(src)).toBeNull()
    }
  })
})

describe("workPathCandidates（#3308）", () => {
  it("日付で始まる作業のパスは、元の場所・月のフォルダ・年と月のフォルダの順に試す", () => {
    expect(workPathCandidates("3_Work/20261003_0900_市場調査/v1/outputs/findings.md")).toEqual([
      "3_Work/20261003_0900_市場調査/v1/outputs/findings.md",
      "3_Work/202610/20261003_0900_市場調査/v1/outputs/findings.md",
      "3_Work/2026/202610/20261003_0900_市場調査/v1/outputs/findings.md",
    ])
    expect(workPathCandidates("3_Work/20251201_旧形式")).toEqual([
      "3_Work/20251201_旧形式",
      "3_Work/202512/20251201_旧形式",
      "3_Work/2025/202512/20251201_旧形式",
    ])
  })

  it("日付で始まらない・日付が正しくない・作業の外のパスは、元の場所だけ", () => {
    for (const path of [
      "3_Work/雑多な資料/a.md",
      "3_Work/20261332_0900_x/a.md",
      "3_Work/20260230_0900_x/a.md",
      "3_Work/202610/20261003_0900_x/a.md",
      "2_Data/20261003_0900_x/a.md",
    ]) {
      expect(workPathCandidates(path), path).toEqual([path])
    }
  })
})
