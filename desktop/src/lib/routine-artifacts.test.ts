// #3381: ルーチンの定義は `3_Work/Routine/{routine_name}/SKILL.md`。規則に合わない定義を黙って捨てず
// `misnamed` で返し（#1389）、旧形式（作業フォルダの指示書）は候補にも警告にもしない。
// listTree（doggies CLI）だけ差し替え、フィルタの純粋な挙動を見る。走査は定義の**在り処**
// しか返さない（本文の所有者は useProjectFile 1 つ。#1919）ので、ファイル読取は登場しない。
import { afterEach, describe, expect, it, vi } from "vitest"

const { listTreeMock } = vi.hoisted(() => ({
  listTreeMock: vi.fn(),
}))

vi.mock("./tree", () => ({ listTree: listTreeMock }))

import { findRoutineCandidates } from "./routine-artifacts"
import type { TreeNode } from "./tree"

const file = (name: string): TreeNode => ({ name, type: "file" })
const folder = (name: string, children: TreeNode[]): TreeNode => ({ name, type: "folder", children })

// `3_Work/` 直下に指定ノードを持つ tree を組む。
const tree = (works: TreeNode[]): TreeNode[] => [folder("3_Work", works), folder("2_Data", [])]
// `3_Work/Routine/` 直下に指定ノードを持つ tree を組む。
const routines = (entries: TreeNode[], works: TreeNode[] = []): TreeNode[] =>
  tree([folder("Routine", entries), ...works])
const definition = (name: string) => folder(name, [file("SKILL.md")])

const opts = { repoRoot: "/repo", projectDir: "/proj/a" }

afterEach(() => vi.clearAllMocks())

describe("findRoutineCandidates（#3381）", () => {
  // 作業フォルダの直下の指示書（旧形式）は走査しない。Routine/ の外は SKILL.md という名前でも拾わない。
  it("AC-9: 規則どおりの定義だけを候補にし、作業フォルダの指示書は候補にも警告にもしない", async () => {
    listTreeMock.mockResolvedValue(
      routines([definition("sample-routine")], [folder("20261101_1000_旧形式", [file("SKILL.md"), file("TAG.md")])])
    )

    const got = await findRoutineCandidates(opts)

    expect(got.candidates).toEqual([{ name: "sample-routine", path: "3_Work/Routine/sample-routine/SKILL.md" }])
    expect(got.misnamed).toEqual([])
  })

  it("AC-10: フォルダ名が規則に合わない定義と、Routine/ 直下の .md を名指しで返す", async () => {
    listTreeMock.mockResolvedValue(
      routines([definition("日本語の名前"), definition("has space"), definition("-dash-first"), file("memo.md"), definition("ok_1")])
    )

    const got = await findRoutineCandidates(opts)

    expect(got.candidates.map((c) => c.name)).toEqual(["ok_1"])
    expect(got.misnamed.sort()).toEqual([
      "3_Work/Routine/-dash-first/SKILL.md",
      "3_Work/Routine/has space/SKILL.md",
      "3_Work/Routine/memo.md",
      "3_Work/Routine/日本語の名前/SKILL.md",
    ])
  })

  it("名前は 64 字まで（スキルの名前の規則と同じ）", async () => {
    const max = `a${"b".repeat(63)}`
    listTreeMock.mockResolvedValue(routines([definition(max), definition(`${max}c`)]))

    const got = await findRoutineCandidates(opts)

    expect(got.candidates.map((c) => c.name)).toEqual([max])
    expect(got.misnamed).toEqual([`3_Work/Routine/${max}c/SKILL.md`])
  })

  it("SKILL.md の無いフォルダ・.md 以外のファイルは候補にも警告にもしない", async () => {
    listTreeMock.mockResolvedValue(
      routines([folder("draft", [file("notes.md")]), folder("templates", []), file("README.txt")])
    )

    const got = await findRoutineCandidates(opts)

    expect(got).toEqual({ candidates: [], misnamed: [] })
  })

  it("候補は名前の昇順に並ぶ", async () => {
    listTreeMock.mockResolvedValue(routines([definition("weekly"), definition("Alpha"), definition("monthly")]))

    const got = await findRoutineCandidates(opts)

    expect(got.candidates.map((c) => c.name)).toEqual(["Alpha", "monthly", "weekly"])
  })

  it("Routine/ が無いプロジェクトは空", async () => {
    listTreeMock.mockResolvedValue(tree([folder("20261101_1000_分析", [file("TAG.md")])]))

    expect(await findRoutineCandidates(opts)).toEqual({ candidates: [], misnamed: [] })
  })
})
