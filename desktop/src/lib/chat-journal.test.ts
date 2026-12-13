// #1954: husky の会話 journal 読み取り lib のテスト。
// spawnDoggies を差し替え、`list-chats` / `chat-turns`（#173）の envelope を写すことと失敗時の縮退を検証する。
import { afterEach, describe, expect, it, vi } from "vitest"

const { spawnDoggiesMock } = vi.hoisted(() => ({ spawnDoggiesMock: vi.fn() }))
vi.mock("@/lib/doggies", () => ({ spawnDoggies: spawnDoggiesMock }))

import { loadHuskyChats, loadHuskyChatTurns } from "@/lib/chat-journal"

afterEach(() => {
  vi.clearAllMocks()
})

const CHAT = {
  chat_key: "sk1-a",
  title: null,
  started_at: "2026-07-09T09:00:00",
  turn_count: 2,
  preview: "p1",
}

const TURNS = [
  { run_id: "tk1-a", at: "2026-07-09T09:00:00", prompt: "p1", reply: "r1" },
  // 跨日 resume のターンも同一会話内に束なって届く（束ねは CLI 側。#1325 / #1954）。
  { run_id: "tk1-b", at: "2026-07-10T10:00:00", prompt: "p2", reply: "r2" },
]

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

  it("件数を持たない壊れた chat は落として返す", async () => {
    emitting(listed([CHAT, { chat_key: "sk1-x" }, null]))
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

describe("loadHuskyChatTurns", () => {
  const turnsListed = (chatKey: string, turns: unknown[]) => ({ event: "chat_turns_listed", payload: { chat_key: chatKey, turns } })

  it("選んだ会話の chat-turns を呼び、その会話の本文だけを返す", async () => {
    emitting(turnsListed("sk1-a", TURNS))
    await expect(loadHuskyChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", chatKey: "sk1-a" })).resolves.toEqual(TURNS)
    expect(spawnDoggiesMock).toHaveBeenCalledWith(
      expect.objectContaining({ args: ["husky", "chat-turns", "--chat-key", "sk1-a", "--json", "--", "/proj/a"] })
    )
  })

  it("別の会話の結果は受け取らず、結果なしで閉じれば reject する", async () => {
    emitting(turnsListed("sk1-other", TURNS))
    await expect(loadHuskyChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", chatKey: "sk1-a" })).rejects.toThrow(
      "closed without emitting a result"
    )
  })

  it("error envelope は reject する（削除済みの会話など）", async () => {
    emitting({ event: "error", payload: { message: "chat_record_missing" } })
    await expect(loadHuskyChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", chatKey: "sk1-a" })).rejects.toThrow("chat_record_missing")
  })
})
