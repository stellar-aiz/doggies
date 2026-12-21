// 保存済みの会話の読み取り lib のテスト（両犬で共通、Issue #412）。
// spawnDoggies を差し替え、`{dog} list-chats` / `{dog} chat-turns`（#173）の envelope を写すことと失敗時の縮退を検証する。
import { afterEach, describe, expect, it, vi } from "vitest"

const { spawnDoggiesMock } = vi.hoisted(() => ({ spawnDoggiesMock: vi.fn() }))
vi.mock("@/lib/doggies", () => ({ spawnDoggies: spawnDoggiesMock }))

import { loadChats, loadChatTurns } from "@/lib/chat-journal"

afterEach(() => {
  vi.clearAllMocks()
})

const CHAT = {
  chat_key: "sk1-a",
  title: null,
  backend: "claude",
  updated_at: "2026-07-10T10:00:00",
  last_run_id: "tk1-b",
  error: null,
}

const TURNS = [
  { run_id: "tk1-a", at: "2026-07-09T09:00:00", outcome: "completed", prompt: "p1", reply: "r1" },
  // 跨日 resume のターンも同一会話内に束なって届く（束ねは CLI 側。#1325 / #1954）。
  { run_id: "tk1-b", at: "2026-07-10T10:00:00", outcome: "completed", prompt: "p2", reply: "r2" },
]

/** spawnDoggies を「渡した envelope を順に流して閉じる」偽物に差し替える。 */
function emitting(...envelopes: unknown[]) {
  spawnDoggiesMock.mockImplementation(async (options: { onEvent: (e: unknown) => void; onClose: () => void }) => {
    for (const envelope of envelopes) options.onEvent(envelope)
    options.onClose()
  })
}

const listed = (chats: unknown[]) => ({ event: "chats_listed", payload: { chats: chats } })

describe("loadChats", () => {
  it.each(["husky", "doberman"] as const)("list-chats の chats_listed をそのまま返す（%s の verb を projectDir で呼ぶ）", async (dog) => {
    emitting(listed([CHAT]))
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog })).resolves.toEqual([CHAT])
    expect(spawnDoggiesMock).toHaveBeenCalledWith(
      expect.objectContaining({
        repoRoot: "/repo",
        args: [dog, "list-chats", "--json", "--", "/proj/a"],
      })
    )
  })

  it("journal なし（空配列）はそのまま空で返る", async () => {
    emitting(listed([]))
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky" })).resolves.toEqual([])
  })

  it("鍵を持たない壊れた chat は落として返す", async () => {
    emitting(listed([CHAT, { title: "x" }, { chat_key: 3 }, null]))
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky" })).resolves.toEqual([CHAT])
  })

  it("error envelope・結果なしで閉じた・spawn 自体の失敗は reject する（「履歴なし」と区別する）", async () => {
    emitting({ event: "error", payload: { message: "boom" } })
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky" })).rejects.toThrow("boom")

    emitting()
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky" })).rejects.toThrow(
      "closed without emitting a result"
    )

    spawnDoggiesMock.mockRejectedValueOnce(new Error("no such binary"))
    await expect(loadChats({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky" })).rejects.toThrow("no such binary")
  })
})

describe("loadChatTurns", () => {
  const turnsListed = (chatKey: string, turns: unknown[], complete: unknown = true) => ({ event: "chat_turns_listed", payload: { chat_key: chatKey, turns, complete } })

  it.each(["husky", "doberman"] as const)("選んだ会話の %s chat-turns を呼び、その会話の本文と欠けの有無を返す", async (dog) => {
    emitting(turnsListed("sk1-a", TURNS))
    await expect(loadChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", dog, chatKey: "sk1-a" })).resolves.toEqual({ turns: TURNS, complete: true })
    expect(spawnDoggiesMock).toHaveBeenCalledWith(
      expect.objectContaining({ args: [dog, "chat-turns", "--chat-key", "sk1-a", "--json", "--", "/proj/a"] })
    )
  })

  it("complete が true でなければ欠けありとして返す", async () => {
    emitting(turnsListed("sk1-a", TURNS, "yes"))
    await expect(loadChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", dog: "doberman", chatKey: "sk1-a" })).resolves.toEqual({ turns: TURNS, complete: false })
  })

  it("別の会話の結果は受け取らず、結果なしで閉じれば reject する", async () => {
    emitting(turnsListed("sk1-other", TURNS))
    await expect(loadChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky", chatKey: "sk1-a" })).rejects.toThrow(
      "closed without emitting a result"
    )
  })

  it("error envelope は reject する（削除済みの会話など）", async () => {
    emitting({ event: "error", payload: { message: "chat_record_missing" } })
    await expect(loadChatTurns({ repoRoot: "/repo", projectDir: "/proj/a", dog: "husky", chatKey: "sk1-a" })).rejects.toThrow("chat_record_missing")
  })
})
