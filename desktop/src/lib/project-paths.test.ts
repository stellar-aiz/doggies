// 返答文からプロジェクト相対パスを拾う純関数（#1953 AC-8）。
import { describe, expect, it } from "vitest"
import { splitProjectPaths, wholeProjectPath, workPathCandidates } from "./project-paths"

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
      "8_SubProjects",
      "9_FinalOutput",
    ]
    for (const dir of dirs) {
      expect(paths(`${dir}/a.md を見てください`), dir).toEqual([`${dir}/a.md`])
    }
  })

  it("新しい標準フォルダ配下のパスを拾い、旧名 1_Meeting はリンクにしない（#3162）", () => {
    const text =
      "1_Communication/Minutes/x.md と 3_Knowledge/index.md と 8_SubProjects/a/0_KeyContext/charter.md と 1_Meeting/Minutes/x.md"
    expect(paths(text)).toEqual([
      "1_Communication/Minutes/x.md",
      "8_SubProjects/a/0_KeyContext/charter.md",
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
