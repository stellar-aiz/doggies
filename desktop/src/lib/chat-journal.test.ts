// #1954: husky の会話 journal 読み取り lib のテスト。
// spawnDoggies を差し替え、`list-chats` の envelope を写すことと失敗時の縮退を検証する。
import { afterEach, describe, expect, it, vi } from "vitest"

const { spawnDoggiesMock } = vi.hoisted(() => ({ spawnDoggiesMock: vi.fn() }))
vi.mock("@/lib/doggies", () => ({ spawnDoggies: spawnDoggiesMock }))

import { loadHuskyChats } from "@/lib/chat-journal"

afterEach(() => {
  vi.clearAllMocks()
})

const CHAT = {
  session_id: "sess-A",
  started_at: "2026-07-09T09:00:00",
  turns: [
    { at: "2026-07-09T09:00:00", prompt: "p1", reply: "r1" },
    // 跨日 resume のターンも同一会話内に束なって届く（束ねは CLI 側。#1325 / #1954）。
    { at: "2026-07-10T10:00:00", prompt: "p2", reply: "r2" },
  ],
}

/** spawnDoggies を「渡した envelope を順に流して閉じる」偽物に差し替える。 */
function emitting(...envelopes: unknown[]) {
  spawnDoggiesMock.mockImplementation(async (options: { onEvent: (e: unknown) => void; onClose: () => void }) => {
    for (const envelope of envelopes) options.onEvent(envelope)
    options.onClose()
  })
}

const listed = (chats: unknown[]) => ({ event: "chats_listed", payload: { chats: chats } })

describe("loadHuskyChats", () => {
  it("list-chats の chats_listed をそのまま返す（husky verb を projectDir で呼ぶ）", async () => {
    emitting(listed([CHAT]))
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).resolves.toEqual([CHAT])
    expect(spawnDoggiesMock).toHaveBeenCalledWith(
      expect.objectContaining({
        repoRoot: "/repo",
        args: ["husky", "list-chats", "--json", "--", "/proj/a"],
      })
    )
  })

  it("journal なし（空配列）はそのまま空で返る", async () => {
    emitting(listed([]))
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).resolves.toEqual([])
  })

  it("turns を持たない壊れた chat は落として返す", async () => {
    emitting(listed([CHAT, { session_id: "x" }, null]))
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).resolves.toEqual([CHAT])
  })

  it("error envelope・結果なしで閉じた・spawn 自体の失敗は reject する（「履歴なし」と区別する）", async () => {
    emitting({ event: "error", payload: { message: "boom" } })
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).rejects.toThrow("boom")

    emitting()
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).rejects.toThrow(
      "closed without emitting a result"
    )

    spawnDoggiesMock.mockRejectedValueOnce(new Error("no such binary"))
    await expect(loadHuskyChats({ repoRoot: "/repo", projectDir: "/proj/a" })).rejects.toThrow("no such binary")
  })
})
