// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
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
  fireEvent.click(screen.getByRole("button", { name: /^PC音声/ }))
  expect(await screen.findByText("80%")).toBeTruthy()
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
    live={[{ source: "remote", state: "failed", target: "ヘッドセット", failure: "切断" }]} />)
  expect(screen.queryByText("テスト音を鳴らす")).toBeNull()
  expect(screen.queryByText("発声を確認")).toBeNull()
  const chip = screen.getByRole("button", { name: /^PC音声: 取得失敗/ })
  fireEvent.click(chip)
  await screen.findByText("80%")
  expect(screen.getAllByText("切断")).toHaveLength(1)
  expect(screen.queryByText(/選択した機器が一覧にありません/)).toBeNull()
  fireEvent.click(screen.getByText("再試行"))
  expect(select).toHaveBeenCalledWith("remote", "phones")
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  fireEvent.click(chip)
  fireEvent.click(screen.getByText("自動に戻す"))
  expect(select).toHaveBeenLastCalledWith("remote", null)
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  expect(check.mock.calls).toEqual([["devices", { remote: "phones" }]])
})

it("チップから変更した音源の実収音だけを未測定に戻す", async () => {
  const select = vi.fn()
  render(<AudioCheckPanel check={async () => snapshot} selection={{}} select={select} />)
  fireEvent.click(screen.getByText("音源を確認"))
  fireEvent.click(screen.getByText("発声を確認"))
  fireEvent.click(await screen.findByRole("button", { name: /^PC音声: 無音/ }))
  fireEvent.click(screen.getByRole("button", { name: /内蔵/ }))
  expect(select).toHaveBeenCalledWith("remote", "main")
  expect(await screen.findByRole("button", { name: /^PC音声: 未測定/ })).toBeTruthy()
  expect(screen.getByRole("button", { name: /^マイク: 取得失敗/ })).toBeTruthy()
  expect(screen.queryByText("0%")).toBeNull()
})

it("機器の変更に失敗したら候補を残して同じチップで再操作できる", async () => {
  render(<AudioCheckPanel check={async () => snapshot} selection={{}} select={vi.fn().mockRejectedValue(new Error())}
    live={[{ source: "remote", state: "silent" }]} />)
  fireEvent.click(screen.getByRole("button", { name: /^PC音声/ }))
  fireEvent.click(await screen.findByRole("button", { name: /内蔵/ }))
  expect(await screen.findByText("音源を変更できませんでした")).toBeTruthy()
  expect(screen.getByRole("button", { name: /ヘッドセット/ })).toBeTruthy()
})

it("確認時も指定した機器のみを渡す", async () => {
  const result = runAudioCheck("/repo", "test", { onsite: "A", remote: null })
  const [options] = vi.mocked(spawnDoggies).mock.calls[0]
  expect(options.args).toEqual(["shepherd", "audio-check", "--json", "--test", "--microphone-id", "A"])
  options.onEvent(snapshot as unknown as Parameters<typeof options.onEvent>[0])
  await result
})

it("切り替えを送信中は同じ音源へ二重送信しない", async () => {
  let finish!: () => void
  const select = vi.fn(() => new Promise<void>(resolve => { finish = resolve }))
  render(<AudioCheckPanel check={async () => snapshot} selection={{}} select={select}
    live={[{ source: "remote", state: "silent" }]} />)
  fireEvent.click(screen.getByRole("button", { name: /^PC音声/ }))
  const device = await screen.findByRole("button", { name: /内蔵/ })
  fireEvent.click(device)
  fireEvent.click(device)
  expect(select).toHaveBeenCalledTimes(1)
  finish()
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
})

it("一覧の更新で取得先が残っていれば測定を維持し、消えていれば破棄する", async () => {
  const check = vi.fn().mockResolvedValueOnce(snapshot)
    .mockResolvedValueOnce({ devices: snapshot.devices, inputs: {}, errors: {} })
    .mockResolvedValueOnce({ devices: [], inputs: {}, errors: {} })
  render(<AudioCheckPanel check={check} selection={{}} select={vi.fn()} />)
  fireEvent.click(screen.getByText("音源を確認"))
  fireEvent.click(screen.getByText("発声を確認"))
  fireEvent.click(await screen.findByRole("button", { name: /^PC音声: 無音/ }))
  fireEvent.click(screen.getByText("機器一覧を更新"))
  await waitFor(() => expect(screen.queryByText("取得失敗")).toBeNull())
  expect(screen.getByText("無音")).toBeTruthy()
  fireEvent.click(screen.getByText("機器一覧を更新"))
  await screen.findByText("候補がありません")
  expect(screen.queryByText("無音")).toBeNull()
})
