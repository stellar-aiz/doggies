// #3079: desktop の記憶操作は host 専用の `doggies tool memory --origin desktop` を project の中で 1 回ずつ起動する。
import { afterEach, describe, expect, it, vi } from "vitest"

const spawn = vi.hoisted(() => vi.fn())
vi.mock("./doggies-oneshot", () => ({ spawnOneShot: spawn }))

import { listProjectMemories, ProjectMemoryError, writeProjectMemory } from "./project-memory"

afterEach(() => vi.clearAllMocks())

describe("project-memory", () => {
  it("project を cwd にし、依頼は argv ではなく stdin の 1 行で渡す", async () => {
    spawn.mockResolvedValue({ ok: true, version: "v2" })
    await expect(writeProjectMemory("repo", "C:/p", "a.md", "v1", "本文\n2 行目")).resolves.toBe("v2")
    const [repoRoot, args, , pick, options] = spawn.mock.calls[0]
    expect([repoRoot, args]).toEqual(["repo", ["tool", "memory", "--origin", "desktop"]])
    expect(options.cwd).toBe("C:/p")
    expect(options.stdinLine).not.toContain("\n")
    expect(JSON.parse(options.stdinLine)).toEqual({ command: "write", path: "a.md", expected: "v1", text: "本文\n2 行目" })
    expect(pick({ event: "memory_result", payload: { ok: false, reason: "conflict" } })).toEqual({ value: { ok: false, reason: "conflict" } })
    expect(pick({ event: "stream_started", payload: {} })).toBeUndefined()
  })

  it("一覧はページを辿り、拒否は理由つきの失敗にする", async () => {
    spawn
      .mockResolvedValueOnce({ ok: true, entries: [{ path: "a.md", description: "A", updated_at: "t1" }], next_cursor: "c1" })
      .mockResolvedValueOnce({ ok: true, entries: [{ path: "b.md", description: "B", updated_at: "t2" }], next_cursor: null })
    await expect(listProjectMemories("repo", "C:/p")).resolves.toEqual([
      { path: "a.md", description: "A", updatedAt: "t1" },
      { path: "b.md", description: "B", updatedAt: "t2" },
    ])
    expect(JSON.parse(spawn.mock.calls[1][4].stdinLine)).toEqual({ command: "list", detail: true, limit: 40, cursor: "c1" })
    spawn.mockResolvedValueOnce({ ok: false, reason: "migration_required" })
    await expect(listProjectMemories("repo", "C:/p")).rejects.toEqual(new ProjectMemoryError("migration_required"))
  })
})
