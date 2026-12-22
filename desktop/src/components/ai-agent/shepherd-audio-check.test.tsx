// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"
import { AudioCheckPanel } from "./shepherd-audio-check"
import { runAudioCheck, type AudioCheck } from "@/lib/shepherd-audio"
import { spawnDoggies } from "@/lib/doggies"

vi.mock("@/lib/doggies", () => ({ spawnDoggies: vi.fn(async () => ({})) }))
afterEach(() => { cleanup(); vi.clearAllMocks() })

const snapshot: AudioCheck = {
  devices: [
    { id: "main", name: "内蔵", source: "remote", default: true, peak: 0.8 },
    { id: "phones", name: "ヘッドセット", source: "remote", default: false, peak: null },
  ],
  inputs: {
    onsite: { state: "failed", peak: null, name: null, id: null },
    remote: { state: "silent", peak: 0, name: "ヘッドセット", id: "phones" },
  },
  errors: { onsite: "マイクの許可を確認してください" },
}

it("機器側に音があっても実収音が無音なら入力ありと表示しない", async () => {
  const check = vi.fn(async () => snapshot)
  render(<AudioCheckPanel check={check} selection={{}} select={vi.fn()} />)
  fireEvent.click(screen.getByText("音源を確認"))
  expect(check).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText("発声を確認"))
  expect(await screen.findByText("無音")).toBeTruthy()
  expect(screen.getByText("80%")).toBeTruthy()
  expect(screen.getByText("0%")).toBeTruthy()
  expect(screen.getByText("取得失敗")).toBeTruthy()
  expect(screen.getByText("未測定")).toBeTruthy()
  expect(screen.queryByText("入力あり")).toBeNull()
  expect(check).toHaveBeenCalledWith("test", {})
})

it.each(["devices", "test", "tone"] as const)("確認は資格情報も案件も渡さず、テスト音は明示したときだけ鳴らす %s", async mode => {
  const result = runAudioCheck("/repo", mode)
  const [options] = vi.mocked(spawnDoggies).mock.calls[0]
  expect(options.secretCapabilities).toEqual([])
  const flags = mode === "tone" ? ["--test", "--tone"] : mode === "test" ? ["--test"] : []
  expect(options.args).toEqual(["shepherd", "audio-check", "--json", ...flags])
  options.onEvent(snapshot as unknown as Parameters<typeof options.onEvent>[0])
  expect(await result).toEqual(snapshot)
})

it("会議中は機器一覧だけを更新し、切断した機器を再試行するか自動に戻せる", async () => {
  const check = vi.fn(async () => ({ ...snapshot, devices: snapshot.devices.slice(0, 1) }))
  const select = vi.fn()
  render(<AudioCheckPanel check={check} selection={{ remote: "phones" }} select={select}
    live={{ targets: { remote: { name: "ヘッドセット" } }, failures: { remote: "切断" } }} />)
  fireEvent.click(screen.getByText("録音する機器を変更"))
  expect(screen.queryByText("テスト音を鳴らす")).toBeNull()
  expect(screen.queryByText("発声を確認")).toBeNull()
  fireEvent.click(screen.getByText("機器一覧を更新"))
  expect(await screen.findByText(/選択した機器が一覧にありません/)).toBeTruthy()
  expect(screen.getByText("ヘッドセット")).toBeTruthy()
  fireEvent.click(screen.getByText("再試行"))
  expect(select).toHaveBeenCalledWith("remote", "phones")
  fireEvent.change(screen.getByLabelText("PC音声"), { target: { value: "" } })
  expect(select).toHaveBeenLastCalledWith("remote", null)
})

it("確認時も指定した機器のみを渡す", async () => {
  const result = runAudioCheck("/repo", "test", { onsite: "A", remote: null })
  const [options] = vi.mocked(spawnDoggies).mock.calls[0]
  expect(options.args).toEqual(["shepherd", "audio-check", "--json", "--test", "--microphone-id", "A"])
  options.onEvent(snapshot as unknown as Parameters<typeof options.onEvent>[0])
  await result
})
