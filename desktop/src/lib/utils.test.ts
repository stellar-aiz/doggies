// 議事録パスの取り出し（#2493）: Windows の `\` 区切りに対応させたが、macOS の形のパスでは
// 修正前と結果が変わらないことを、修正前の実装と並べて固定する。どちらも OS の API を使わない
// 文字列処理なので、この比較はどの OS で回しても macOS での動作と同じになる。
import { describe, expect, it } from "vitest"

import { minutesFileName, minutesRelPathIn } from "./utils"

// 修正前の実装（#2493 以前）。ファイル名は 3 箇所とも `path.split("/").pop()` だった。
const legacyFileName = (path: string) => path.split("/").pop() ?? ""
const legacyRelPath = (projectDir: string, absPath: string | null | undefined) => {
  if (!absPath || !absPath.startsWith(`${projectDir}/`)) return undefined
  return absPath.slice(projectDir.length + 1)
}

// macOS の形の議事録パス。議事録のファイル名に `\` は入らない（CLI の slug が取り除く）が、
// macOS ではフォルダ名に `\` を使えるので、その形も含める。
const macPaths = [
  "/Users/me/Documents/山田さん朝会/1_Communication/Minutes/20261020_1043_社内定例_Windows音声検証結果.md",
  "/Users/me/My Projects/a b/1_Communication/Minutes/20261019_1600_定例.md",
  "/Users/me/odd\\folder/1_Communication/Minutes/20261020_1626_会議記録.md",
  "1_Communication/Minutes/20260812.md",
  "20260812.md",
]

// [プロジェクト, 議事録の絶対パス]。プロジェクトの外・名前が前方一致するだけの別フォルダも含める。
const macProjectPairs: [string, string | null | undefined][] = [
  ["/Users/me/Documents/山田さん朝会", "/Users/me/Documents/山田さん朝会/1_Communication/Minutes/20261020_1043_定例.md"],
  ["/Users/me/My Projects/a b", "/Users/me/My Projects/a b/1_Communication/Minutes/20261019_1600_定例.md"],
  ["/Users/me/odd\\folder", "/Users/me/odd\\folder/1_Communication/Minutes/20261020_1626_会議記録.md"],
  ["/Users/me/proj", "/Users/me/project2/1_Communication/Minutes/20261020_1626_会議記録.md"],
  ["/Users/me/proj", "/Users/other/1_Communication/Minutes/20261020_1626_会議記録.md"],
  ["/Users/me/proj", null],
  ["/Users/me/proj", undefined],
]

describe("minutesFileName（#2493）", () => {
  it.each(macPaths)("macOS の形のパスでは修正前と同じファイル名を返す: %s", (path) => {
    expect(minutesFileName(path)).toBe(legacyFileName(path))
  })

  it("Windows の絶対パス（\\ 区切り）からもファイル名を取り出す", () => {
    expect(minutesFileName("C:\\Users\\me\\proj\\1_Communication\\Minutes\\20261020_1626_定例.md")).toBe(
      "20261020_1626_定例.md"
    )
  })
})

describe("minutesRelPathIn（#2493）", () => {
  it.each(macProjectPairs)("macOS の形のパスでは修正前と同じ結果を返す: %s / %s", (projectDir, absPath) => {
    expect(minutesRelPathIn(projectDir, absPath)).toBe(legacyRelPath(projectDir, absPath))
  })

  it("Windows の絶対パス（\\ 区切り）でもプロジェクト相対のパスを返す", () => {
    expect(
      minutesRelPathIn("C:\\Users\\me\\proj", "C:\\Users\\me\\proj\\1_Communication\\Minutes\\20261020_1626_定例.md")
    ).toBe("1_Communication/Minutes/20261020_1626_定例.md")
  })

  it("Windows でもプロジェクトの外の議事録は undefined", () => {
    expect(minutesRelPathIn("C:\\Users\\me\\proj", "C:\\Users\\me\\project2\\1_Communication\\Minutes\\x.md")).toBeUndefined()
  })
})
