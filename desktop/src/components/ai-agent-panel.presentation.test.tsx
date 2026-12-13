import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// AiAgentPanel を実レンダリングし、外部 I/O（husky chat spawn / FS 読取 / 議事録一覧）と
// 別犬ペインだけ差し替えて、応答の描画・会話の分離と復元・ターン境界を検証する。
// #1953 で成果物差分駆動のカード 3 種を廃止したので、完了ターンの描画は応答本文 1 ブロックに
// 畳まれた（返答文中のパスリンクは markdown-text.test.tsx が持つ）。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { applyLanguage } from "@/lib/i18n"
import userEvent from "@testing-library/user-event"
// chats_listed の行を模した固定データ（手で保守）。行の形（キー集合）だけは
// test_desktop_fixture_rows_have_the_real_list_sessions_shape が実際の出力と突き合わせる。

const { importAttachmentMock } = vi.hoisted(() => ({ importAttachmentMock: vi.fn() }))
vi.mock("@/lib/chat-attachments", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/lib/chat-attachments")>()
  return { ...original, importAttachment: importAttachmentMock }
})

// 選択中プロジェクトは差し替え可能な参照で持つ（#1152 のプロジェクト切替テストが
// current を書き換えて rerender することで、左サイドバーでの切替を再現する）。
const { activeProjectMock, selectedPathsMock } = vi.hoisted(() => ({
  activeProjectMock: { current: { name: "ProjA", path: "/proj/a" } },
  // 右ツリーの選択パス。既定は未選択で、添付を検証するテストだけ current を書き換える（#1393）。
  selectedPathsMock: { current: [] as string[] },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => activeProjectMock.current,
  useSelectedPaths: () => ({
    paths: selectedPathsMock.current,
    toggle: vi.fn(),
    clear: vi.fn(),
    openTree: vi.fn(),
  }),
}))
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))
// 別犬ペインは本テストの関心外（各々の I/O を持ち込まないようスタブ化）。
vi.mock("@/components/ai-agent/shepherd-pane", () => ({
  ShepherdPane: ({ avatarActive }: { avatarActive: boolean }) => (
    <span data-testid="agent-avatar-meeting" data-active={String(avatarActive)} />
  ),
}))
// タブで知らせる件数と文言は値だけ差し替え、タブの組み方はパネルの実物を通す（Issue #124）。
const { tabNoticeMock } = vi.hoisted(() => ({ tabNoticeMock: { current: { count: 0, label: "" } } }))
vi.mock("@/components/ai-agent/doberman-pane", () => ({
  DobermanPane: ({ avatarActive }: { avatarActive: boolean }) => (
    <span data-testid="agent-avatar-plan" data-active={String(avatarActive)} />
  ),
}))
vi.mock("@/hooks/useDobermanChat", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/hooks/useDobermanChat")>(),
  useDobermanTabNotice: () => tabNoticeMock.current,
}))
vi.mock("@/components/ai-agent/agent-avatar-image", () => ({
  AgentAvatarImage: ({ kind }: { kind: string }) => (
    <span data-testid={`agent-avatar-${kind}`} />
  ),
}))

const {
  runHuskyChatMock,
  chatMockControl,
  appLogMock,
  readProjectFileMock,
  listMinutesMock,
  writeProjectFileMock,
  findRoutineCandidatesMock,
  findLatestRoutineReportMock,
} = vi.hoisted(() => ({
  runHuskyChatMock: vi.fn(),
  chatMockControl: { emitChatKey: true },
  appLogMock: vi.fn(),
  readProjectFileMock: vi.fn(),
  listMinutesMock: vi.fn(),
  writeProjectFileMock: vi.fn(),
  findRoutineCandidatesMock: vi.fn(),
  findLatestRoutineReportMock: vi.fn(),
}))
vi.mock("@/lib/app-log", () => ({ recordAppDiagnostic: vi.fn(), appendAppLog: (...args: unknown[]) => appLogMock(...args) }))
const transport = vi.hoisted(() => ({ revision: 0 }))
vi.mock("@/lib/husky-jobs", () => ({
  listHuskyJobs: async () => [],
  startHuskyChat: async (r: { jobId: string; projectDir: string; view: unknown }) => ({ ...r, generation: 1, revision: ++transport.revision, connection: "ready", warnings: [] }),
  sendHuskyPrompt: async (r: { jobId: string; projectDir: string; requestId: string; text: string; view: { chatId: string; title: string } }) => {
    const result = await runHuskyChatMock({ ...r, prompt: r.text }).promise
    return { jobId: r.jobId, projectDir: r.projectDir, view: r.view, generation: 1, revision: ++transport.revision,
      chatKey: "sk1-key", connection: "ready", warnings: [], turn: { requestId: r.requestId, view: r.view, status: "ready", result } }
  },
  stopHuskyTurn: async () => {}, closeHuskyChat: async () => {}, waitHuskyClosed: async () => {},
}))

// Retain real menus while capturing the row callback for controlled stale-action races.
const { deleteMenuProps } = vi.hoisted(() => ({ deleteMenuProps: vi.fn() }))
vi.mock("@/components/ui/dropdown-menu", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/ui/dropdown-menu")>()
  return { ...original, DropdownMenuItem: (props: Parameters<typeof original.DropdownMenuItem>[0]) => {
    if (props.variant === "destructive") deleteMenuProps(props)
    return <original.DropdownMenuItem {...props} />
  } }
})

// プロジェクト種別（常駐犬の出し分け）。既定は null = 従来 3 匹。software_dev の
// テストだけ current を書き換える。
const { projectTypeMock } = vi.hoisted(() => ({
  projectTypeMock: { current: null as string | null },
}))
vi.mock("@/hooks/use-project-type", () => ({
  useProjectType: () => projectTypeMock.current,
}))

// journal 読み取り（#1159 の履歴復元。#1954 で 1 ターン 1 ファイル + list-chats 経由に移行）。
// 既定は「履歴なし」で、復元テストのみ上書きする。
const { loadHuskyChatsMock } = vi.hoisted(() => ({
  loadHuskyChatsMock: vi.fn(),
}))
vi.mock("@/lib/chat-journal", async () => (await import("@/test/husky-history-mock")).huskyHistoryMock(loadHuskyChatsMock))

vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    readProjectFile: readProjectFileMock,
    listMinutes: listMinutesMock,
    writeProjectFile: writeProjectFileMock,
  })
})

vi.mock("@/lib/routine-artifacts", () => ({
  findRoutineCandidates: findRoutineCandidatesMock,
  findLatestRoutineReport: findLatestRoutineReportMock,
}))

import { AiAgentPanel as PaneTestAiAgentPanelRaw } from "@/components/ai-agent-panel"
import { SUGGESTIONS } from "@/components/ai-agent/agents"
import { WorkspaceFocusProvider } from "@/hooks/workspace-focus-provider"

// 犬タブの選択は WorkspaceFocusProvider が持つ（#1395）。外部 I/O を持たない純粋な
// state provider なので、モックせず実物で包む。
const AiAgentPanel = () => (
  <PaneLayoutProvider><WorkspaceFocusProvider>
    <PaneTestAiAgentPanelRaw />
  </WorkspaceFocusProvider></PaneLayoutProvider>
)

beforeAll(() => {
  // jsdom は scrollIntoView 未実装。新ターン後の自動スクロール effect が投げないようスタブ化。
  Element.prototype.scrollIntoView = vi.fn()
})

beforeEach(() => {
  chatMockControl.emitChatKey = true
  appLogMock.mockResolvedValue(undefined)
  // 既定は履歴なし。復元を検証するテストだけ上書きする。
  loadHuskyChatsMock.mockResolvedValue([])
  findLatestRoutineReportMock.mockResolvedValue(null)
  // 既定は中断マーカーなし。バナー表示スコープのテストだけ上書きする（#2033）。
  // 既定は「続けられない」。停止・エラー後の判断を検証するテストだけ上書きする（#2673）。
})

afterEach(() => {
  cleanup()
  applyLanguage("ja")
  vi.clearAllMocks()
  activeProjectMock.current = { name: "ProjA", path: "/proj/a" }
  projectTypeMock.current = null
  tabNoticeMock.current = { count: 0, label: "" }
  selectedPathsMock.current = []
  importAttachmentMock.mockReset()
})

// husky chat の 1 ターンを、指定本文で resolve する形にモックする。
function mockTurn(replyText: string) {
  runHuskyChatMock.mockReturnValue({
    promise: Promise.resolve({ sessionId: "sess-1", text: replyText }),
    cancel: vi.fn(),
  })
}

// 復元会話の開始時刻。一覧は開始の年月でまとめ、当月だけを開いて出す（#173）ので、行を見るテストは当月にする。
const thisMonthAt = (day: number, hour: number) => {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, "0")
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(day)}T${pad(hour)}:00:00`
}

// Radix Tabs は fireEvent.click では切り替わらない（pointer event を要する）ため userEvent を使う。
async function switchToWork(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
  // サジェストボタンの accessible name は画面に見えるタイトルと一致する。
  // タイトル文字列は会話リストにも出るため、一意な role+name で待つ。
  await screen.findByRole("button", { name: "案件の学びのまとめ" })
}

describe("ハスキーの履歴取得状態", () => {
  it("取得中と空の結果を区別する", async () => {
    let finish!: (rows: never[]) => void
    loadHuskyChatsMock.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)
    const loading = screen.getByText("履歴を読み込み中…")
    expect(loading.getAttribute("role")).toBe("status")
    expect(loading.querySelector("svg.animate-spin")?.getAttribute("aria-hidden")).toBe("true")
    await act(async () => finish([]))
    expect(screen.queryByText("履歴を読み込み中…")).toBeNull()
    expect(screen.getByText("過去の会話はありません")).toBeTruthy()
    expect(screen.getByText("過去の会話はありません").querySelector("svg")).toBeNull()
  })

  it("取得失敗を空の結果と区別する", async () => {
    loadHuskyChatsMock.mockRejectedValue(new Error("failed"))
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)
    expect(await screen.findByText("会話履歴を読み込めませんでした")).toBeTruthy()
    expect(screen.getByText("会話履歴を読み込めませんでした").querySelector("svg")).toBeNull()
    expect(screen.queryByText("過去の会話はありません")).toBeNull()
  })

  it("別プロジェクトの遅れた結果が現在の取得状態を変えない", async () => {
    let finishA!: (rows: never[]) => void
    let finishB!: (rows: never[]) => void
    loadHuskyChatsMock.mockImplementation(({ projectDir }: { projectDir: string }) =>
      new Promise((resolve) => { if (projectDir === "/proj/a") finishA = resolve; else finishB = resolve }))
    const user = userEvent.setup()
    const view = render(<AiAgentPanel />)
    await switchToWork(user)
    activeProjectMock.current = { name: "ProjB", path: "/proj/b" }
    view.rerender(<AiAgentPanel />)
    await act(async () => finishA([]))
    expect(screen.getByText("履歴を読み込み中…")).toBeTruthy()
    await act(async () => finishB([]))
    expect(screen.getByText("過去の会話はありません")).toBeTruthy()
  })

  it("取得中に作った会話を残して履歴を復元する", async () => {
    let finish!: (rows: unknown[]) => void
    loadHuskyChatsMock.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    mockTurn("新しい応答")
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.click(screen.getByPlaceholderText(/メッセージを入力/))
    await user.paste("新しい質問")
    await user.click(screen.getByRole("button", { name: "送信" }))
    await screen.findByText("新しい応答")
    await act(async () => finish([{ session_id: "old-chat", title: "以前の質問", started_at: thisMonthAt(1, 9), turns: [{ at: thisMonthAt(1, 9), prompt: "以前の質問", reply: "以前の応答" }] }]))
    expect(screen.getByRole("button", { name: "新しい質問" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "以前の質問" })).toBeTruthy()
    expect(screen.queryByText("履歴を読み込み中…")).toBeNull()
  })
})


describe("チャットのファイル貼り付け（#2534）", () => {
  it("画像pasteを取り込み、ファイルなしpasteは妨げない", async () => {
    const user = userEvent.setup()
    importAttachmentMock.mockResolvedValue({ id: "x", relPath: "2_Data/ChatAttachments/x/clip.png", name: "clip.png", bytes: 5, mime: "image/png" })
    render(<AiAgentPanel />)
    await switchToWork(user)
    const composer = screen.getByPlaceholderText(/メッセージを入力/)
    const image = new File(["image"], "clip.png", { type: "image/png" })
    expect(fireEvent.paste(composer, { clipboardData: { files: [image], items: [], getData: () => "" } })).toBe(false)
    await waitFor(() => expect(importAttachmentMock).toHaveBeenCalledWith("/proj/a", expect.any(String), image, 1, 5))
    expect(fireEvent.paste(composer, { clipboardData: { files: [], items: [], getData: () => "" } })).toBe(true)
    expect(screen.getByText("プロジェクトに保存済み")).toBeTruthy()
  })

  it.each(["選択", "ドロップ"])("%sから保存完了後だけ送信し、保存済みパスをHuskyへ渡す", async (source) => {
    mockTurn("画像を確認しました")
    const user = userEvent.setup()
    let finish!: (value: { id: string; relPath: string; name: string; bytes: number; mime: string }) => void
    importAttachmentMock.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    render(<AiAgentPanel />)
    await switchToWork(user)
    const file = new File(["image"], "図.png", { type: "image/png" })
    const picker = document.querySelector('input[type="file"]') as HTMLInputElement
    if (source === "選択") await user.upload(picker, file)
    else fireEvent.drop(screen.getByPlaceholderText(/メッセージを入力/), { dataTransfer: { types: ["Files"], files: [file], items: [] } })
    expect(screen.getByText("保存中")).toBeTruthy()
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(true)
    await act(async () => finish({ id: "x", relPath: "2_Data/ChatAttachments/x/図.png", name: "図.png", bytes: 5, mime: "image/png" }))
    expect(screen.getByText("プロジェクトに保存済み")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "送信" }))
    await waitFor(() => expect(runHuskyChatMock).toHaveBeenCalledWith(expect.objectContaining({
      prompt: expect.stringContaining("2_Data/ChatAttachments/x/図.png"),
    })))
    expect(screen.getByText("画像を確認しました")).toBeTruthy()
  })

  it("保存途中にprojectを切り替えても別projectの下書きへ混ざらない", async () => {
    const user = userEvent.setup()
    let finish!: (value: { id: string; relPath: string; name: string; bytes: number; mime: string }) => void
    importAttachmentMock.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const view = render(<AiAgentPanel />)
    await switchToWork(user)
    const picker = document.querySelector('input[type="file"]') as HTMLInputElement
    await user.upload(picker, new File(["a"], "a.png", { type: "image/png" }))
    expect(screen.getByText("保存中")).toBeTruthy()
    activeProjectMock.current = { name: "ProjB", path: "/proj/b" }
    view.rerender(<AiAgentPanel />)
    await act(async () => finish({ id: "x", relPath: "2_Data/ChatAttachments/x/a.png", name: "a.png", bytes: 1, mime: "image/png" }))
    expect(screen.queryByText("プロジェクトに保存済み")).toBeNull()
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(true)
  })

  it("保存失敗時は送信を止め、再試行で回復する", async () => {
    const user = userEvent.setup()
    importAttachmentMock.mockRejectedValueOnce(new Error("write_attachment: disk full"))
      .mockResolvedValueOnce({ id: "x", relPath: "2_Data/ChatAttachments/x/a.txt", name: "a.txt", bytes: 1, mime: "text/plain" })
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement,
      new File(["a"], "a.txt", { type: "text/plain" }))
    expect(await screen.findByText("失敗: write_attachment: disk full")).toBeTruthy()
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(true)
    await user.click(screen.getByRole("button", { name: "再試行" }))
    expect(await screen.findByText("プロジェクトに保存済み")).toBeTruthy()
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(false)
  })
})

describe("ドロップ拒否を既存の添付下書きへ統合（#3123）", () => {
  it.each([
    ["通常チャット", null, "送信"],
    ["basic", "案件の学びのまとめ", "開始する"],
  ] as const)("%sでフォルダ混在を拒否し、解除するまで送信を止める", async (_name, launcher, sendLabel) => {
    const user = userEvent.setup()
    readProjectFileMock.mockResolvedValue("# index")
    render(<AiAgentPanel />)
    await switchToWork(user)
    if (launcher) await user.click(screen.getByRole("button", { name: launcher }))
    const input = screen.getByRole("textbox")
    await user.type(input, "資料を確認")
    const send = screen.getByRole("button", { name: sendLabel })
    expect(send.hasAttribute("disabled")).toBe(false)
    fireEvent.drop(input, { dataTransfer: {
      types: ["Files"], files: [new File(["a"], "正常.txt")],
      items: [{ kind: "file", webkitGetAsEntry: () => ({ isDirectory: true, name: "資料フォルダ" }) }],
    } })
    expect(screen.getByText("資料フォルダ")).toBeTruthy()
    expect(screen.getByText(/失敗: unsupported_file_type: フォルダ/)).toBeTruthy()
    expect(send.hasAttribute("disabled")).toBe(true)
    expect(screen.queryByRole("button", { name: "再試行" })).toBeNull()
    expect(importAttachmentMock).not.toHaveBeenCalled()
    await user.click(send)
    expect(runHuskyChatMock).not.toHaveBeenCalled()
    expect(appLogMock).toHaveBeenCalledWith("[chat_attachment] status=refused reason=unsupported_file_type")
    const file = new File(["a"], "正常.txt")
    importAttachmentMock.mockResolvedValueOnce({ id: "x", relPath: "2_Data/ChatAttachments/x/正常.txt", name: "正常.txt", bytes: 1, mime: "text/plain" })
    fireEvent.drop(input, { dataTransfer: { types: ["Files"], files: [file], items: [] } })
    expect(await screen.findByText("プロジェクトに保存済み")).toBeTruthy()
    expect(importAttachmentMock).toHaveBeenCalledExactlyOnceWith("/proj/a", expect.any(String), file, 1, 1)
    expect(send.hasAttribute("disabled")).toBe(true)
    await user.click(screen.getByRole("button", { name: "資料フォルダ を添付から外す" }))
    expect(send.hasAttribute("disabled")).toBe(false)
    expect(screen.queryByText("資料フォルダ")).toBeNull()
    expect(screen.getByText("正常.txt")).toBeTruthy()
  })

  it("ファイルを取得できないdropも送信を止め、別projectへ拒否状態を混ぜない", async () => {
    const user = userEvent.setup()
    const view = render(<AiAgentPanel />)
    await switchToWork(user)
    const input = screen.getByRole("textbox")
    await user.type(input, "資料を確認")
    fireEvent.drop(input, { dataTransfer: { types: ["Files"], files: [], items: [] } })
    expect(screen.getByText(/失敗: unsupported_file_type: ファイルを取得できません/)).toBeTruthy()
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(true)
    activeProjectMock.current = { name: "ProjB", path: "/proj/b" }
    view.rerender(<AiAgentPanel />)
    expect(screen.queryByText("ドロップした項目")).toBeNull()
    await user.type(screen.getByRole("textbox"), "別の依頼")
    expect(screen.getByRole("button", { name: "送信" }).hasAttribute("disabled")).toBe(false)
    expect(importAttachmentMock).not.toHaveBeenCalled()
  })
})

describe("共通ランチャーの添付（#2842）", () => {
  it.each(["貼り付け", "ドロップ"])("basicの%sから保存後に起動文・ツリーパスと一度ずつ送る", async (source) => {
    mockTurn("確認しました")
    const user = userEvent.setup()
    selectedPathsMock.current = ["2_Data/context.md"]
    let finish!: (value: { id: string; relPath: string; name: string; bytes: number; mime: string }) => void
    importAttachmentMock.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    const input = screen.getByPlaceholderText(/需要予測モデルの精度改善/)
    await user.type(input, "需要予測の経緯を中心に")
    const image = new File(["image"], "clip.png", { type: "image/png" })
    if (source === "貼り付け") expect(fireEvent.paste(input, { clipboardData: { files: [image], items: [], getData: () => "" } })).toBe(false)
    else expect(fireEvent.drop(input, { dataTransfer: { types: ["Files"], files: [image], items: [] } })).toBe(false)
    expect(screen.getByRole("button", { name: "開始する" }).hasAttribute("disabled")).toBe(true)
    expect(fireEvent.paste(input, { clipboardData: { files: [], items: [], getData: () => "" } })).toBe(true)
    await act(async () => finish({ id: "x", relPath: "2_Data/ChatAttachments/x/clip.png", name: "clip.png", bytes: 5, mime: "image/png" }))
    await user.click(screen.getByRole("button", { name: "開始する" }))
    await waitFor(() => expect(runHuskyChatMock).toHaveBeenCalledTimes(1))
    const prompt = runHuskyChatMock.mock.calls[0][0].prompt as string
    expect(prompt).toContain("/project-knowledge")
    expect(prompt).toContain("需要予測の経緯を中心に")
    expect(prompt.match(/2_Data\/ChatAttachments\/x\/clip.png/g)).toHaveLength(1)
    expect(prompt.match(/2_Data\/context.md/g)).toHaveLength(1)
    expect(appLogMock).toHaveBeenCalledWith(expect.stringContaining("status=attached"))
  })

  it("戻るとランチャー添付を破棄し、遅い保存完了でも通常チャットの下書きへ混ぜない", async () => {
    const user = userEvent.setup()
    let finish!: (value: { id: string; relPath: string; name: string; bytes: number; mime: string }) => void
    importAttachmentMock.mockResolvedValueOnce({ id: "original", relPath: "2_Data/ChatAttachments/original/original.png", name: "original.png", bytes: 1, mime: "image/png" })
      .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.type(screen.getByPlaceholderText(/メッセージを入力/), "元の下書き")
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, new File(["a"], "original.png", { type: "image/png" }))
    expect(await screen.findByText("original.png")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement, new File(["a"], "a.png", { type: "image/png" }))
    expect(screen.getByText("保存中")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "戻る" }))
    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    await act(async () => finish({ id: "x", relPath: "2_Data/ChatAttachments/x/a.png", name: "a.png", bytes: 1, mime: "image/png" }))
    expect(screen.queryByText("プロジェクトに保存済み")).toBeNull()
    expect(screen.getByRole("button", { name: "開始する" }).hasAttribute("disabled")).toBe(false)
    await user.click(screen.getByRole("button", { name: "戻る" }))
    expect((screen.getByPlaceholderText(/メッセージを入力/) as HTMLTextAreaElement).value).toBe("元の下書き")
    expect(screen.getByText("original.png")).toBeTruthy()
    expect(screen.getAllByText("プロジェクトに保存済み")).toHaveLength(1)
  })

  it.each(["貼り付け", "ドロップ"])("filesの%sからルーチン確認を経ても最終実行に一度だけ渡す", async (source) => {
    mockTurn("実行しました")
    const user = userEvent.setup()
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [{ name: "job", path: "3_Work/Routine/job/SKILL.md" }], misnamed: [] })
    readProjectFileMock.mockResolvedValue("# instruction")
    listMinutesMock.mockResolvedValue([])
    importAttachmentMock.mockResolvedValue({ id: "x", relPath: "2_Data/ChatAttachments/x/clip.png", name: "clip.png", bytes: 1, mime: "image/png" })
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.click(screen.getByRole("button", { name: "ルーチン業務の実行" }))
    const input = screen.getByPlaceholderText("依頼内容を入力してください")
    const files = [new File(["a"], "clip.png", { type: "image/png" })]
    if (source === "貼り付け") fireEvent.paste(input, { clipboardData: { files, items: [], getData: () => "" } })
    else fireEvent.drop(input, { dataTransfer: { types: ["Files"], files, items: [] } })
    expect(await screen.findByText("プロジェクトに保存済み")).toBeTruthy()
    await user.click(await screen.findByRole("button", { name: "この指示書で実行" }))
    expect(runHuskyChatMock).not.toHaveBeenCalled()
    expect(screen.getByText("プロジェクトに保存済み")).toBeTruthy()
    await user.click(await screen.findByRole("button", { name: "ルーチンを実行" }))
    await waitFor(() => expect(runHuskyChatMock).toHaveBeenCalledTimes(1))
    const prompt = runHuskyChatMock.mock.calls[0][0].prompt as string
    expect(prompt).toContain("/run-routine 3_Work/Routine/job/SKILL.md")
    expect(prompt.match(/2_Data\/ChatAttachments\/x\/clip.png/g)).toHaveLength(1)
  })

  // files 型の添付は、残っている files 型の入口（ルーチン）で確かめる（「データの棚卸し」は #3250 で外した）。
  it("files のファイル選択失敗を表示し、再試行後の保存済みパスで開始する", async () => {
    mockTurn("実行しました")
    const user = userEvent.setup()
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [{ name: "job", path: "3_Work/Routine/job/SKILL.md" }], misnamed: [] })
    readProjectFileMock.mockResolvedValue("# instruction")
    listMinutesMock.mockResolvedValue([])
    importAttachmentMock.mockRejectedValueOnce(new Error("write_attachment: disk full"))
      .mockResolvedValueOnce({ id: "x", relPath: "2_Data/ChatAttachments/x/report.pdf", name: "report.pdf", bytes: 3, mime: "application/pdf" })
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.click(screen.getByRole("button", { name: "ルーチン業務の実行" }))
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement,
      new File(["pdf"], "report.pdf", { type: "application/pdf" }))
    expect(await screen.findByText("失敗: write_attachment: disk full")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "再試行" }))
    expect(await screen.findByText("プロジェクトに保存済み")).toBeTruthy()
    await user.click(await screen.findByRole("button", { name: "この指示書で実行" }))
    await user.click(await screen.findByRole("button", { name: "ルーチンを実行" }))
    await waitFor(() => expect(runHuskyChatMock).toHaveBeenCalledTimes(1))
    expect(runHuskyChatMock.mock.calls[0][0].prompt).toContain("2_Data/ChatAttachments/x/report.pdf")
  })

  // #3389: ルーチンの作成は通常のターンとして送り、何ターン目で作成が終わってもカードを出さない。
  // 押す前の入力（依頼内容・参考資料）は今までどおり依頼に含まれる（AC-6）。逆質問だけで終わった
  // ターンでも応答本文は消えない（AC-3・#1392）。
  it("#3389 作成は依頼と添付を送り、質問のターンも作成を終えたターンも本文だけを描く", async () => {
    const user = userEvent.setup()
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [], misnamed: [] })
    listMinutesMock.mockResolvedValue([])
    importAttachmentMock.mockResolvedValue({ id: "x", relPath: "2_Data/ChatAttachments/x/weekly.xlsx", name: "weekly.xlsx", bytes: 3, mime: "application/octet-stream" })
    mockTurn("ルーチンの名前は weekly-report でよいですか？")
    render(<AiAgentPanel />)
    await switchToWork(user)
    await user.click(screen.getByRole("button", { name: "ルーチン業務の実行" }))
    const create = await screen.findByRole("button", { name: "指示書を作成する" })
    expect(create.hasAttribute("disabled")).toBe(true)
    await user.upload(document.querySelector('input[type="file"]') as HTMLInputElement,
      new File(["xlsx"], "weekly.xlsx", { type: "application/octet-stream" }))
    expect(await screen.findByText("プロジェクトに保存済み")).toBeTruthy()
    await user.type(screen.getByPlaceholderText("依頼内容を入力してください"), "週次報告を作る")
    await user.click(create)

    await waitFor(() => expect(runHuskyChatMock).toHaveBeenCalledTimes(1))
    const sent = runHuskyChatMock.mock.calls[0][0].prompt as string
    expect(sent).toContain("/make-routine 週次報告を作る")
    expect(sent).toContain("2_Data/ChatAttachments/x/weekly.xlsx")
    expect(await screen.findByText("ルーチンの名前は weekly-report でよいですか？")).toBeTruthy()
    expect(screen.queryByText(/指示書が見つかりませんでした/)).toBeNull()

    mockTurn("作成しました。保存先: `3_Work/Routine/weekly-report/SKILL.md`")
    await user.type(screen.getByPlaceholderText(/メッセージを入力/), "はい")
    await user.click(screen.getByRole("button", { name: "送信" }))
    expect(await screen.findByText(/作成しました。保存先/)).toBeTruthy()
    expect(screen.queryByText(/weekly-report \/ SKILL.md/)).toBeNull()
    expect(screen.queryByRole("button", { name: "ルーチンを実行" })).toBeNull()
    // 作成結果を探す走査も、定義の本文の読み取りもしない。
    expect(findRoutineCandidatesMock).toHaveBeenCalledTimes(1)
    expect(readProjectFileMock).not.toHaveBeenCalled()
  })
})

describe("レインボーグロー廃止（#2273）", () => {
  it("犬タブ・新しい会話・composerをニュートラルな既存部品で描画する", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)

    expect(screen.getByRole("tablist").className).not.toContain("aui-rainbow-border")

    await switchToWork(user)
    expect(screen.getByRole("heading", { name: /作業支援AI.*ハスキー/ })).toBeTruthy()
    const newChat = screen.getByRole("button", { name: "新しい会話" })
    expect(newChat.className).not.toContain("aui-rainbow-solid")
    expect(newChat.getAttribute("data-variant")).toBe("outline")

    const composer = screen.getByPlaceholderText(/メッセージを入力/).parentElement!
    expect(composer.className).not.toContain("aui-composer-attachment-dropzone")
    expect(composer.className).toContain("border-border")
    expect(composer.className).toContain("bg-background")
  })
})

describe("会話の幅（#2781）", () => {
  it("見出し・おすすめ操作と入力欄が、最大 768px の中央寄せの枠に入る", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    const column = screen.getByRole("heading", { name: /作業支援AI.*ハスキー/ }).closest(".max-w-3xl")
    expect(column?.className).toContain("mx-auto")
    // おすすめ操作の 2 列（@md:）は外側のコンテナ幅で決まるので、枠の内側にある。
    expect(column?.querySelector("ul[aria-label]")).toBeTruthy()
    expect(screen.getByPlaceholderText(/メッセージを入力/).closest(".max-w-3xl")?.className).toContain("mx-auto")
  })
})

describe("犬タブの選択状態（#3270）", () => {
  it("画像を静止化しても表示中の Pane にだけ active を渡す", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)

    const meetingTab = screen.getByRole("tab", { name: /情報収集AI/ })
    const workTab = screen.getByRole("tab", { name: /作業支援AI/ })
    expect(meetingTab.getAttribute("aria-selected")).toBe("true")
    expect(screen.getAllByTestId("agent-avatar-meeting").filter((node) => node.dataset.active === "true")).toHaveLength(1)

    await switchToWork(user)
    expect(workTab.getAttribute("aria-selected")).toBe("true")
    expect(screen.getAllByTestId(/^agent-avatar-/).filter((node) => node.dataset.active === "true")).toHaveLength(0)

    await user.click(screen.getByRole("tab", { name: /文脈整備AI/ }))
    expect(screen.getAllByTestId("agent-avatar-plan").filter((node) => node.dataset.active === "true")).toHaveLength(1)
  })

  it.each([
    ["返事待ちの依頼がある", { count: 1, label: "確認待ちの依頼 1 件" }],
    ["返事待ちの依頼が無い", { count: 0, label: "確認待ちの依頼 0 件" }],
  ] as const)("Issue #124 AC-5: %s案件でも、どのタブも選ぶと選択中の印が付き、ほかを選ぶと外れる", async (_, notice) => {
    listMinutesMock.mockResolvedValue([])
    tabNoticeMock.current = notice
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    const tabs = [/情報収集AI/, /作業支援AI/, /文脈整備AI/].map((name) => screen.getByRole("tab", { name }))
    for (const chosen of tabs) {
      await user.click(chosen)
      for (const tab of tabs) {
        expect(tab.getAttribute("data-state")).toBe(tab === chosen ? "active" : "inactive")
        expect(tab.getAttribute("aria-selected")).toBe(String(tab === chosen))
      }
    }
  })

  it("Issue #121 AC-2: Doberman のタブの数字の意味を、ポインターを重ねたとき・キーボードでフォーカスしたとき・読み上げで伝える", async () => {
    listMinutesMock.mockResolvedValue([])
    tabNoticeMock.current = { count: 1, label: "確認待ちの依頼 1 件" }
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    const tab = screen.getByRole("tab", { name: /文脈整備AI/ })
    expect(within(tab).getByLabelText("確認待ちの依頼 1 件").textContent).toBe("1")
    expect(tab.getAttribute("aria-describedby")).toBeNull()
    await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
    await user.keyboard("{ArrowRight}")
    expect(document.activeElement).toBe(tab)
    expect((await screen.findByRole("tooltip")).textContent).toBe("確認待ちの依頼 1 件")
    expect(tab.getAttribute("data-state")).toBe("active")
    await user.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull())
    await user.hover(tab)
    expect((await screen.findByRole("tooltip")).textContent).toBe("確認待ちの依頼 1 件")
  })

  it("Issue #121: 返事待ちの依頼が無ければ、どのタブにも数字も説明も出さない", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    for (const name of [/情報収集AI/, /作業支援AI/, /文脈整備AI/]) {
      const tab = screen.getByRole("tab", { name })
      await user.hover(tab)
      await user.click(tab)
      expect(tab.getAttribute("aria-describedby")).toBeNull()
    }
    expect(screen.queryByLabelText(/確認待ちの依頼/)).toBeNull()
    expect(screen.queryByRole("tooltip")).toBeNull()
  })
})

describe("ハスキーの応答描画（#1953: 成果物カードの廃止）", () => {
  it("AC-5: 完了ターンは応答本文を markdown ブロック 1 つとして描画する（カードは出ない）", async () => {
    mockTurn("この分析の件数は 28 件です")
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    const composer = screen.getByPlaceholderText(/メッセージを入力/)
    await user.type(composer, "このデータの件数は？")
    await user.click(screen.getByRole("button", { name: "送信" }))

    expect(await screen.findByText("この分析の件数は 28 件です")).toBeTruthy()
  })

  it("AC-5: 成果物を書くターンでもカード型ブロックは生成されず、FS も読みに行かない", async () => {
    // 旧経路ならここで成果物カードが出てファイルを読みに行っていた（#1188）。
    mockTurn("学びをまとめました。保存先: 3_Work/20260904_案件の学び/v1/outputs/lessons.md")
    listMinutesMock.mockResolvedValue([])

    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    await user.type(await screen.findByPlaceholderText(/需要予測モデルの精度改善/), "需要予測の改善")
    await user.click(screen.getByRole("button", { name: "開始する" }))

    expect(await screen.findByText(/学びをまとめました/)).toBeTruthy()
    // カードが読むファイルの中身は出ない。
    expect(readProjectFileMock).not.toHaveBeenCalled()
  })

  it("AC-7: 作業支援AI のサジェスト 2 件は通常幅で2列になるアイコン付きリストとして並ぶ", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    const list = screen.getByRole("list", { name: "おすすめ操作一覧" })
    expect(within(list).getAllByRole("listitem")).toHaveLength(2)
    expect(list.className).toContain("@md:grid-cols-2")
    for (const s of SUGGESTIONS.work) {
      const button = within(list).getByRole("button", { name: s.title })
      expect(button.querySelector("svg"), s.title).toBeTruthy()
      expect(button.className).not.toContain("aui-rainbow-solid")
    }
    expect(SUGGESTIONS.work).toHaveLength(2)
  })
})

describe("プロジェクト切替時にタブを維持する（#1191、#1135 の仕様撤回）", () => {
  it("作業支援AIタブを開いたままプロジェクトを切替えても、情報収集AIへ戻らない", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    const view = render(<AiAgentPanel />)

    await user.click(screen.getByRole("tab", { name: /作業支援AI/ }))
    expect(screen.getByRole("tab", { name: /作業支援AI/, selected: true })).toBeTruthy()

    switchProject(view, "ProjB", "/proj/b")

    expect(screen.getByRole("tab", { name: /作業支援AI/, selected: true })).toBeTruthy()
    expect(screen.queryByRole("tab", { name: /情報収集AI/, selected: true })).toBeNull()
  })
})

describe("会話リストの横スクロールとタイトル上限（#1731）", () => {
  it("AC-10: スクロール領域が overflow-auto、その直下が min-w-max ラッパーになっている", async () => {
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)
    // シェパード議事録とハスキー会話のレールで構造を揃える。
    // min-w-max が無いと行が親幅に潰れて truncate が発火し、横スクロールしても全文が出ない。
    const wrapper = screen.getByRole("button", { name: "新しいチャット" }).parentElement!.parentElement!
    expect(wrapper.className.split(/\s+/)).toContain("min-w-max")
    expect(wrapper.parentElement!.className.split(/\s+/)).toContain("overflow-auto")
  })

  it("#174 AC-3: 復元会話名は記録の題名をそのまま使い、無題なら本文から作らず「無題の会話」と出す", async () => {
    // 120 文字の切り詰めは題名を保存する Python 側が持つ（chat_title.fallback_title）。
    const saved = "あ".repeat(120) + "…"
    loadHuskyChatsMock.mockResolvedValue([
      { chat_key: "sk1-long", title: saved, started_at: thisMonthAt(1, 9),
        turns: [{ at: thisMonthAt(1, 9), prompt: "あ".repeat(150), reply: "応答" }] },
      { chat_key: "sk1-untitled", title: null, started_at: thisMonthAt(1, 10),
        turns: [{ at: thisMonthAt(1, 10), prompt: "本文の先頭", reply: "応答" }] },
    ])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    expect(await screen.findByText(saved)).toBeTruthy()
    expect(screen.getByText("無題の会話")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "本文の先頭" })).toBeNull()
  })

  it("AC-3: ライブ作成会話名も復元と同じ上限・同じ … 付与になる", async () => {
    // 旧実装はここだけ 24 文字。復元（40）とずれていた。
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    const prompt = "う".repeat(130)
    mockTurn("応答")
    await user.click(screen.getByPlaceholderText(/メッセージを入力/))
    await user.paste(prompt)
    await user.click(screen.getByRole("button", { name: "送信" }))

    expect(await screen.findByRole("button", { name: "う".repeat(120) + "…" })).toBeTruthy()
  })
})

describe("プロジェクト種別による常駐犬の出し分け（software_dev = シェパード + ハスキー）", () => {
  it("種別未設定（null）は従来 3 匹", () => {
    render(<AiAgentPanel />)
    expect(screen.getByRole("tab", { name: /情報収集AI/ })).toBeTruthy()
    expect(screen.getByRole("tab", { name: /作業支援AI/ })).toBeTruthy()
  })

  it("software_dev はシェパードとハスキーのみ", () => {
    projectTypeMock.current = "software_dev"
    render(<AiAgentPanel />)
    expect(screen.getByRole("tab", { name: /情報収集AI/ })).toBeTruthy()
    expect(screen.getByRole("tab", { name: /作業支援AI/ })).toBeTruthy()
  })
})

describe("ターン境界と発火済みカード（#1416）", () => {
  it("AC-5: silent サジェストは操作チップをターンの起点として残し、その下にカードを出す", async () => {
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))

    // ランチャーカードが出る（従来どおり）。
    expect(await screen.findByPlaceholderText(/需要予測モデルの精度改善/)).toBeTruthy()
    // 加えて、操作チップがターンの起点として残る。会話リストの行タイトル・カード見出しと
    // 合わせて 3 箇所（バグ時はチップが無く 2 箇所で、スレッド上に「自分が操作した」痕跡がゼロになる）。
    expect(screen.getAllByText("案件の学びのまとめ")).toHaveLength(3)
  })

  it("AC-6: ランチャーカードの送信も 1 度きりで、2 本目のターンを起動しない", async () => {
    mockTurn("学びをまとめました")
    listMinutesMock.mockResolvedValue([])
    const user = userEvent.setup()
    render(<AiAgentPanel />)
    await switchToWork(user)

    await user.click(screen.getByRole("button", { name: "案件の学びのまとめ" }))
    await user.type(await screen.findByPlaceholderText(/需要予測モデルの精度改善/), "需要予測の改善")
    await user.click(screen.getByRole("button", { name: "開始する" }))
    expect(await screen.findByText("学びをまとめました")).toBeTruthy()

    // 送信済みのランチャーは無効化される（バグ時は同じ入力で何本でも走る）。
    const sent = screen.getByRole("button", { name: "送信済み" })
    expect(sent.hasAttribute("disabled")).toBe(true)
    expect(runHuskyChatMock.mock.calls.length).toBe(1)
  })
})

function switchProject(view: ReturnType<typeof render>, name: string, path: string) {
  activeProjectMock.current = { name, path }
  view.rerender(<AiAgentPanel />)
}
