import { describe, expect, it } from "vitest"
import { matchingLauncherFiles, validLauncherFiles } from "./launcher-files"
import type { TreeNode } from "./tree"

const tree: TreeNode[] = [{ name: "3_Work", type: "folder", children: [
  { name: "job-b", type: "folder", children: [{ name: "INSTRUCTION.md", type: "file" }] },
  { name: "job-a", type: "folder", children: [{ name: "INSTRUCTION.md", type: "file" }] },
  { name: ".internal", type: "folder", children: [{ name: "INSTRUCTION.md", type: "file" }] },
] }]

describe("files launcher discovery", () => {
  it("matches exact Markdown names under direct children in stable order", () => {
    expect(matchingLauncherFiles(tree, { folder: "3_Work", filename: "INSTRUCTION.md", scope: "children", selectionRequired: true }))
      .toEqual(["3_Work/job-b/INSTRUCTION.md", "3_Work/job-a/INSTRUCTION.md"])
  })

  it.each(["/tmp", "../secret", "3_Work/../secret", "3_Work/.doggies", ".hidden", "C:\\outside"])("rejects unsafe folder %s", (folder) => {
    expect(validLauncherFiles({ folder, filename: "INSTRUCTION.md", scope: "children", selectionRequired: true })).toBe(false)
  })

  it.each(["../x.md", ".hidden.md", "notes.txt", "sub/notes.md"])("rejects unsafe filename %s", (filename) => {
    expect(validLauncherFiles({ folder: "3_Work", filename, scope: "direct", selectionRequired: false })).toBe(false)
  })

  it("rejects unknown scopes and missing selection policy", () => {
    expect(validLauncherFiles({ folder: "2_Data", filename: "INDEX.md", scope: "recursive", selectionRequired: false })).toBe(false)
    expect(validLauncherFiles({ folder: "2_Data", filename: "INDEX.md", scope: "direct" })).toBe(false)
  })
})
