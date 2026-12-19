import { PaneLayoutProvider, usePaneLayout } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1243: 右ペインツリーのフォルダ行に「Finder / Explorer で開く」ボタンを足した回帰を守る。
// ① フォルダ行にはボタンが出て、クリックするとプロジェクトと行の絶対パスで openFolderContents を呼ぶ（#3184 でフォルダの中身を開く）
// ② ファイル行にはボタンを出さない（本 Issue のスコープはフォルダのみ）
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { useEffect } from "react"
import type { TreeNode } from "@/lib/tree"

const { listTreeMock, listProjectDirMock, recordTreeTimingMock, DirListErrorMock, openFolderContentsMock, focusState, onFocusChangedMock } = vi.hoisted(() => {
  // window focus ハンドラを捕捉して、テストから focus 復帰を模擬できるようにする（#1334）。
  const focusState = { handler: null as null | ((e: { payload: boolean }) => void) }
  class DirListErrorMock extends Error {
    kind: string
    constructor(kind: string, message: string) {
      super(message)
      this.kind = kind
    }
  }
  return {
    listTreeMock: vi.fn(),
    listProjectDirMock: vi.fn(),
    recordTreeTimingMock: vi.fn(),
    DirListErrorMock,
    // 呼び出し側が .catch で失敗を拾う（#1287）ため、Promise を返すモックにする。
    openFolderContentsMock: vi.fn().mockResolvedValue(undefined),
    focusState,
    onFocusChangedMock: vi.fn((h: (e: { payload: boolean }) => void) => {
      focusState.handler = h
      return Promise.resolve(() => {})
    }),
  }
})
vi.mock("@/lib/tree", () => ({
  listTree: listTreeMock,
  listProjectDir: listProjectDirMock,
  recordTreeTiming: recordTreeTimingMock,
  DirListError: DirListErrorMock,
}))
vi.mock("@/lib/reveal", () => ({ openFolderContents: openFolderContentsMock }))
const { invokeMock } = vi.hoisted(() => ({ invokeMock: vi.fn() }))
vi.mock("@tauri-apps/api/core", () => ({ invoke: invokeMock }))
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({ onFocusChanged: onFocusChangedMock }),
}))

const { readProjectFileMock, readProjectPreviewMock, openProjectFileMock } = vi.hoisted(() => ({
  readProjectFileMock: vi.fn(),
  readProjectPreviewMock: vi.fn(),
  openProjectFileMock: vi.fn(),
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    readProjectFile: readProjectFileMock,
    writeProjectFile: vi.fn(),
    readProjectPreview: readProjectPreviewMock,
    openProjectFile: openProjectFileMock,
  })
})
// AC-9（#3140）: 表の html 行の onClick を 'open' に変えたときの動きを、この差し替えで確かめる。
const { htmlOpensDirectly } = vi.hoisted(() => ({ htmlOpensDirectly: { current: false } }))
vi.mock("@/lib/project-paths", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/project-paths")>()
  return {
    ...actual,
    fileKindOf: (path: string) => {
      const kind = actual.fileKindOf(path)
      return kind && htmlOpensDirectly.current && /\.html?$/i.test(path) ? { ...kind, onClick: "open" as const } : kind
    },
  }
})
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn().mockResolvedValue(undefined), recordAppDiagnostic: vi.fn() }))
const { imageDialogMock } = vi.hoisted(() => ({ imageDialogMock: vi.fn() }))
vi.mock("@/components/project-image", () => ({
  ImagePreviewDialog: (props: { projectDir: string; relPath: string }) => {
    imageDialogMock(props)
    return <div>画像プレビュー: {props.relPath}</div>
  },
}))
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

// AI 添付パス（#1924: アイコン自体が添付トグルを担う）。既定は未添付で、添付済み表示を
// 検証するテストだけ selectedPathsMock.current を書き換える。
const { selectedPathsMock, toggleMock } = vi.hoisted(() => ({
  selectedPathsMock: { current: [] as string[] },
  toggleMock: vi.fn(),
}))
vi.mock("@/components/layout", () => ({
  useSelectedPaths: () => ({
    paths: selectedPathsMock.current,
    toggle: toggleMock,
    clear: vi.fn(),
    openTree: vi.fn(),
  }),
}))

import { ProjectTree as PaneTestProjectTree } from "@/components/project-tree"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  selectedPathsMock.current = []
  htmlOpensDirectly.current = false
})

const PROJECT = { name: "ProjA", path: "/abs/proj/a" }
const TREE: TreeNode[] = [
  { type: "folder", name: "2_Data", children: [{ type: "file", name: "notes.md" }] },
]

/** 入れ子のツリーから、相対パスの直下を返す（Rust の list_project_dir の代わり）。 */
function listingOf(tree: TreeNode[], rel: string) {
  let nodes = tree
  for (const name of rel ? rel.split("/") : []) {
    nodes = nodes.find((n) => n.name === name)?.children ?? []
  }
  return { entries: nodes.map(({ name, type }) => ({ name, type })) }
}

/** 通常表示（枝ごと）と全体の列挙（検索・すべて開く）の両方を同じツリーで応える。 */
function serveTree(tree: TreeNode[]) {
  listProjectDirMock.mockImplementation(async (_dir: string, rel: string) => listingOf(tree, rel))
  listTreeMock.mockResolvedValue(tree)
}

function rootCalls() {
  return listProjectDirMock.mock.calls.filter(([, rel]) => rel === "").length
}

describe("ProjectTree のフォルダを開くボタン（#1243）", () => {
  it("フォルダ行のボタンをクリックするとプロジェクトと行の絶対パスで openFolderContents を呼ぶ", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)

    const buttons = await screen.findAllByTitle("Finder / Explorer で開く")
    // フォルダは 1 つだけなのでボタンも 1 つ（ファイル行には出ない）。
    expect(buttons).toHaveLength(1)

    fireEvent.click(buttons[0])
    expect(openFolderContentsMock).toHaveBeenCalledWith("/abs/proj/a", "/abs/proj/a/2_Data")
  })
})

describe("ProjectTree の .md プレビュー（#1410）", () => {
  const MIXED: TreeNode[] = [
    {
      type: "folder",
      name: "2_Data",
      children: [
        { type: "file", name: "notes.md" },
        { type: "file", name: "chart.png" },
        { type: "file", name: "sales.xls" },
      ],
    },
  ]

  // 既定は全フォルダ閉じなので、ファイル行を出すために 2_Data を開く。
  async function renderExpanded() {
    serveTree(MIXED)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("notes.md")
  }

  it("AC-1: .md のファイル行をクリックすると本文がプレビュー表示される", async () => {
    readProjectFileMock.mockResolvedValue("# 要件定義書\n\n## 背景\n受注管理を刷新する。")
    await renderExpanded()

    fireEvent.click(await screen.findByTitle("/abs/proj/a/2_Data/notes.md"))

    // 相対パスへ変換して読む（Rust 側の封じ込め検証がプロジェクト外への脱出を拒む）。
    expect(readProjectFileMock).toHaveBeenCalledWith("/abs/proj/a", "2_Data/notes.md")
    expect(await screen.findByText(/受注管理を刷新する。/)).toBeTruthy()
  })

  it("AC-1: .md の行はキーボードでも起動できる（button 要素）", async () => {
    readProjectFileMock.mockResolvedValue("# 要件定義書")
    await renderExpanded()

    const row = await screen.findByTitle("/abs/proj/a/2_Data/notes.md")
    expect(row.tagName).toBe("BUTTON")
  })

  it("AC-4: 種類ごとの動きの表（#3140）にない拡張子の行は従来どおり no-op（ダイアログもエラーも出さない）", async () => {
    await renderExpanded()

    const row = await screen.findByTitle("/abs/proj/a/2_Data/sales.xls")
    expect(row.tagName).not.toBe("BUTTON")
    fireEvent.click(row)

    expect(readProjectFileMock).not.toHaveBeenCalled()
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("AC-3: 添付トグル（#1924 でアイコン自体に統合）は全ファイル行に残り、押してもプレビューは開かない", async () => {
    await renderExpanded()

    // フォルダ 1 行 + ファイル 3 行のすべてにアイコン添付トグルが残る（プレビュー実装で添付動線を潰していない）。
    const attachButtons = await screen.findAllByTitle("AI に添付する")
    expect(attachButtons).toHaveLength(4)

    // .md の行のアイコン（DOM 順は 2_Data → notes.md → chart.png）を押しても、開くのは添付だけ。
    fireEvent.click(attachButtons[1])
    expect(readProjectFileMock).not.toHaveBeenCalled()
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("#2962 AC-3: 画像の行をクリックすると画像プレビューが相対パスで開く（.md としては読まない）", async () => {
    await renderExpanded()

    const row = await screen.findByTitle("/abs/proj/a/2_Data/chart.png")
    expect(row.tagName).toBe("BUTTON")
    fireEvent.click(row)

    expect(await screen.findByText("画像プレビュー: 2_Data/chart.png")).toBeTruthy()
    expect(imageDialogMock).toHaveBeenCalledWith(expect.objectContaining({ projectDir: "/abs/proj/a", relPath: "2_Data/chart.png" }))
    expect(readProjectFileMock).not.toHaveBeenCalled()
  })
})

describe("ProjectTree のアイコン添付トグル（#1924）", () => {
  it("未添付のファイル行はファイル種別アイコンを表示し、📎 は DOM 上に hidden で存在する（hover で切り替え）", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("notes.md")

    // 開いた状態では フォルダ（2_Data）・ファイル（notes.md）の両方が未添付で
    // 同じ title を持つため、DOM 順（フォルダ → 子ファイル）でファイル側を取る。
    const iconButton = (await screen.findAllByTitle("AI に添付する"))[1]
    expect(iconButton.querySelector("svg.lucide-file")).toBeTruthy()
    const paperclip = iconButton.querySelector("svg.lucide-paperclip")
    expect(paperclip).toBeTruthy()
    expect(paperclip?.classList.contains("hidden")).toBe(true)
  })

  it("添付済みのファイル行はホバー無しでも常に 📎 を表示する", async () => {
    selectedPathsMock.current = ["/abs/proj/a/2_Data/notes.md"]
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("notes.md")

    const iconButton = await screen.findByTitle("AI への添付を外す")
    const paperclip = iconButton.querySelector("svg.lucide-paperclip")
    expect(paperclip).toBeTruthy()
    expect(paperclip?.classList.contains("hidden")).toBe(false)
    expect(iconButton.querySelector("svg.lucide-file")).toBeNull()
  })

  it("ファイル行のアイコンをクリックすると行の絶対パスで toggle が呼ばれ、プレビューは開かない", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("notes.md")

    // DOM 順（フォルダ → 子ファイル）でファイル側のアイコンを取る。
    fireEvent.click((await screen.findAllByTitle("AI に添付する"))[1])
    expect(toggleMock).toHaveBeenCalledWith("/abs/proj/a/2_Data/notes.md")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("フォルダ行のアイコンをクリックしても開閉ボタンとは独立して添付だけがトグルされる", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)

    fireEvent.click(await screen.findByTitle("AI に添付する"))
    expect(toggleMock).toHaveBeenCalledWith("/abs/proj/a/2_Data")
    // フォルダはまだ閉じたまま（アイコンクリックが開閉を誘発していない）。
    expect(screen.queryByText("notes.md")).toBeNull()
  })

  // PR #2124 レビュー指摘: 切り替えはアイコン自身への hover ではなく行全体への hover で
  // 起きるべき（小さいアイコンだけが hit target だと元の発見性課題が解決しない）。
  // jsdom は :hover を評価しないため、group スコープが「行」であることをクラス名で確認する。
  it("📎 への切り替えは行全体の group（アイコン自身の group ではない）に紐づく", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("notes.md")

    const iconButton = (await screen.findAllByTitle("AI に添付する"))[1]
    // アイコン自身は独立した named group を持たない（行の group を hover トリガーに使うため）。
    expect(iconButton.className).not.toMatch(/group\/icon/)

    // ファイル種別アイコンは span でラップされ、hidden 化のクラスは span 側に付く。
    const typeIconWrapper = iconButton.querySelector("svg.lucide-file")?.parentElement
    const paperclip = iconButton.querySelector("svg.lucide-paperclip")
    expect(typeIconWrapper?.getAttribute("class")).toContain("group-hover:hidden")
    expect(paperclip?.getAttribute("class")).toContain("group-hover:block")

    // 行全体（アイコンより上の祖先）が group を持つ。
    const row = iconButton.parentElement
    expect(row?.className).toContain("group ")
  })
})

describe("ProjectTree の再取得（#1334・#1656）", () => {
  const TREE_MORE: TreeNode[] = [
    ...TREE,
    { type: "folder", name: "3_New", children: [] },
  ]

  it("更新ボタンで表示中の範囲を取り直し新規項目を反映する（AC-1）", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("2_Data")
    expect(rootCalls()).toBe(1)
    expect(screen.queryByText("3_New")).toBeNull()

    serveTree(TREE_MORE)
    fireEvent.click(screen.getByTitle("更新"))
    await screen.findByText("3_New")
    expect(rootCalls()).toBe(2)
  })

  it("更新中はローディング表示を出し完了後に差し替わる（AC-3）", async () => {
    serveTree(TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("2_Data")

    let resolve2!: (listing: unknown) => void
    listProjectDirMock.mockReturnValueOnce(new Promise((r) => (resolve2 = r)))
    fireEvent.click(screen.getByTitle("更新"))
    expect(screen.getByText("読み込み中…")).toBeTruthy()

    await act(async () => {
      resolve2(listingOf(TREE_MORE, ""))
    })
    await screen.findByText("3_New")
    expect(screen.queryByText("読み込み中…")).toBeNull()
  })

  it("プロジェクト未選択時は更新ボタンを出さない（AC-4）", () => {
    render(<ProjectTree project={null} onClose={() => {}} />)
    expect(screen.queryByTitle("更新")).toBeNull()
    expect(screen.getByText("左のメニューからプロジェクトを選択してください。")).toBeTruthy()
    expect(listProjectDirMock).not.toHaveBeenCalled()
  })

  it("window focus 復帰で表示中の枝を取り直し、外で足した項目が現れる（#1656 AC-8）", async () => {
    const before: TreeNode[] = [{ type: "folder", name: "2_Data", children: [{ type: "file", name: "a.md" }] }, { type: "folder", name: "9_Closed", children: [] }]
    const after: TreeNode[] = [{ type: "folder", name: "2_Data", children: [{ type: "file", name: "a.md" }, { type: "file", name: "b.md" }] }, { type: "folder", name: "9_Closed", children: [{ type: "file", name: "c.md" }] }]
    serveTree(before)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("2_Data"))
    await screen.findByText("a.md")
    expect(focusState.handler).not.toBeNull()

    // focus を失った（false）だけでは再取得しない。
    await act(async () => {
      focusState.handler!({ payload: false })
    })
    expect(rootCalls()).toBe(1)

    serveTree(after)
    await act(async () => {
      focusState.handler!({ payload: true })
    })
    await screen.findByText("b.md")
    expect(rootCalls()).toBe(2)
    // 閉じた枝は取り直さない。次に開いたときに最新になる。
    expect(listProjectDirMock.mock.calls.filter(([, rel]) => rel === "9_Closed")).toHaveLength(0)
    // silent: ローディングは出さず既存ツリーを保ったまま差し替える。
    expect(screen.queryByText("読み込み中…")).toBeNull()
    fireEvent.click(screen.getByText("9_Closed"))
    await screen.findByText("c.md")
  })

  it("[AC-10] ツリーを閉じている間は、読み直しの合図が変わっても読み取らず、開き直すと読む（Issue #354）", async () => {
    serveTree(TREE)
    let close = () => {}
    let reopen = () => {}
    function Controls() {
      const { setOpen } = usePaneLayout()
      useEffect(() => { close = () => setOpen("project-tree", false); reopen = () => setOpen("project-tree", true) }, [setOpen])
      return null
    }
    const tree = (signal: number) => <PaneLayoutProvider><Controls /><PaneTestProjectTree project={PROJECT} refreshSignal={signal} onClose={() => {}} /></PaneLayoutProvider>
    const view = render(tree(0))
    await screen.findByText("2_Data")
    expect(rootCalls()).toBe(1)
    act(() => close())
    expect(document.querySelector('[data-pane-strip="project-tree"]')).not.toBeNull()
    view.rerender(tree(1))
    view.rerender(tree(2))
    await act(async () => {})
    expect(rootCalls()).toBe(1)
    act(() => reopen())
    await screen.findByText("2_Data")
    expect(rootCalls()).toBe(2)
  })

  it("外からの読み直しの合図（refreshSignal）が変わると、表示を消さずに読み直す（#3258）", async () => {
    serveTree(TREE)
    const view = render(<ProjectTree project={PROJECT} refreshSignal={0} onClose={() => {}} />)
    await screen.findByText("2_Data")
    expect(rootCalls()).toBe(1)

    let resolve2!: (listing: unknown) => void
    listProjectDirMock.mockReturnValueOnce(new Promise((r) => (resolve2 = r)))
    view.rerender(<ProjectTree project={PROJECT} refreshSignal={1} onClose={() => {}} />)
    await act(async () => {})
    expect(rootCalls()).toBe(2)
    expect(screen.queryByText("読み込み中…")).toBeNull()
    expect(screen.getByText("2_Data")).toBeTruthy()
    await act(async () => {
      resolve2(listingOf(TREE_MORE, ""))
    })
    await screen.findByText("3_New")
  })
})

describe("ProjectTree の遅延表示（#1656）", () => {
  const PROJECT_TREE: TreeNode[] = [
    { type: "folder", name: "1_Communication", children: [{ type: "folder", name: "Minutes", children: [{ type: "file", name: "20261101_minutes.md" }] }] },
    { type: "folder", name: "3_Work", children: [{ type: "folder", name: "20261101_1000_分析", children: [{ type: "file", name: "deep.md" }] }] },
    { type: "file", name: "README.md" },
  ]

  it("AC-6: 初回はルートだけを列挙し、開いたフォルダの直下だけを足す。全体の列挙はしない", async () => {
    serveTree(PROJECT_TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("3_Work")
    expect(listProjectDirMock.mock.calls).toEqual([["/abs/proj/a", ""]])
    expect(listTreeMock).not.toHaveBeenCalled()
    expect(screen.queryByText("20261101_1000_分析")).toBeNull()

    fireEvent.click(screen.getByText("3_Work"))
    await screen.findByText("20261101_1000_分析")
    expect(listProjectDirMock.mock.calls.map(([, rel]) => rel)).toEqual(["", "3_Work"])
    expect(screen.queryByText("deep.md")).toBeNull()
  })

  it("空のフォルダを開くと「空のフォルダです」が出て、開いた状態のまま残る（戻ったように見せない）", async () => {
    serveTree([{ type: "folder", name: "9_FinalOutput", children: [] }, ...PROJECT_TREE])
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("9_FinalOutput"))

    expect(await screen.findByText("空のフォルダです")).toBeTruthy()
    expect(screen.getByText("9_FinalOutput").closest("button")?.getAttribute("aria-expanded")).toBe("true")
    expect(screen.queryByText("読み込み中…")).toBeNull()
  })

  it("中身のあるフォルダには「空のフォルダです」を出さない", async () => {
    serveTree(PROJECT_TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("3_Work"))
    await screen.findByText("20261101_1000_分析")
    expect(screen.queryByText("空のフォルダです")).toBeNull()
  })

  it("検索中は空のフォルダの表示を出さない（全体の列挙は深さで中身を省くことがあり、空と言い切れない）", async () => {
    serveTree([{ type: "folder", name: "9_FinalOutput", children: [] }, ...PROJECT_TREE])
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("9_FinalOutput")
    fireEvent.change(screen.getByPlaceholderText("ファイル・フォルダを検索"), { target: { value: "Final" } })
    await waitFor(() => expect(listTreeMock).toHaveBeenCalled())
    expect(await screen.findByText("9_FinalOutput")).toBeTruthy()
    expect(screen.queryByText("空のフォルダです")).toBeNull()
  })

  it("AC-6: 取得中の同じ枝を閉じて開き直しても、要求は 1 回にまとまる", async () => {
    serveTree(PROJECT_TREE)
    let release!: () => void
    listProjectDirMock.mockImplementation((_dir: string, rel: string) =>
      rel === "3_Work" ? new Promise((r) => (release = () => r(listingOf(PROJECT_TREE, rel)))) : Promise.resolve(listingOf(PROJECT_TREE, rel))
    )
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    const folder = await screen.findByText("3_Work")
    fireEvent.click(folder)
    fireEvent.click(folder)
    fireEvent.click(folder)
    await act(async () => {})
    expect(listProjectDirMock.mock.calls.filter(([, rel]) => rel === "3_Work")).toHaveLength(1)
    await act(async () => release())
    await screen.findByText("20261101_1000_分析")
  })

  it("AC-7: 遅い枝の完了を待たずに最上段が出ていて、別の枝を操作できる", async () => {
    serveTree(PROJECT_TREE)
    listProjectDirMock.mockImplementation((_dir: string, rel: string) =>
      rel === "3_Work" ? new Promise(() => {}) : Promise.resolve(listingOf(PROJECT_TREE, rel))
    )
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("3_Work"))
    expect(screen.getByRole("status").textContent).toContain("読み込み中…")
    fireEvent.click(screen.getByText("1_Communication"))
    fireEvent.click(await screen.findByText("Minutes"))
    expect(await screen.findByText("20261101_minutes.md")).toBeTruthy()
  })

  it("AC-8: 遅い要求中に別案件へ切り替えても、前の案件の結果は混ざらない", async () => {
    let releaseA!: () => void
    listProjectDirMock.mockImplementation((dir: string, rel: string) =>
      dir === "/abs/proj/a"
        ? new Promise((r) => (releaseA = () => r({ entries: [{ name: "A_only", type: "folder" }] })))
        : Promise.resolve(listingOf([{ type: "folder", name: "B_only", children: [] }], rel))
    )
    const view = render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    view.rerender(<ProjectTree project={{ name: "ProjB", path: "/abs/proj/b" }} onClose={() => {}} />)
    await screen.findByText("B_only")
    await act(async () => releaseA())
    expect(screen.queryByText("A_only")).toBeNull()
    expect(recordTreeTimingMock).toHaveBeenCalledWith(expect.objectContaining({ action: "render", outcome: "stale" }))
  })

  it("AC-9: 検索は全体の列挙を 1 回だけ使い、未展開の子孫も見える。解除すると元の開き方に戻る", async () => {
    serveTree(PROJECT_TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("1_Communication"))
    await screen.findByText("Minutes")

    const input = screen.getByPlaceholderText("ファイル・フォルダを検索")
    fireEvent.change(input, { target: { value: "d" } })
    fireEvent.change(input, { target: { value: "de" } })
    fireEvent.change(input, { target: { value: "deep" } })
    expect(await screen.findByText("deep.md")).toBeTruthy()
    expect(listTreeMock).toHaveBeenCalledTimes(1)
    expect(screen.queryByText("Minutes")).toBeNull()

    fireEvent.change(input, { target: { value: "" } })
    expect(await screen.findByText("Minutes")).toBeTruthy()
    expect(screen.queryByText("20261101_1000_分析")).toBeNull()
  })

  it("AC-9: すべて開くは全体の列挙で未展開の子孫まで開き、すべて閉じるで閉じる", async () => {
    serveTree(PROJECT_TREE)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("3_Work")
    fireEvent.click(screen.getByTitle("すべて開く"))
    expect(await screen.findByText("deep.md")).toBeTruthy()
    expect(screen.getByText("20261101_minutes.md")).toBeTruthy()
    expect(listTreeMock).toHaveBeenCalledTimes(1)
    // 全体の列挙で読めた枝は、枝ごとに取り直さない。
    expect(listProjectDirMock.mock.calls.map(([, rel]) => rel)).toEqual([""])

    fireEvent.click(screen.getByTitle("すべて閉じる"))
    expect(screen.queryByText("deep.md")).toBeNull()
    expect(screen.getByText("3_Work")).toBeTruthy()
  })

  describe("すべて開くで、全体の列挙が 0 件と言うフォルダ（空・読めない・辿らなかったのどれか分からない）", () => {
    // 全体の列挙（list-tree）は、読めなかったフォルダや議事録の下のリンクも子 0 件で返す。
    // 0 件の枝は埋めず、個別の取得（list_project_dir）の結果で空・失敗・中身を出す。
    const FULL: TreeNode[] = [
      { type: "folder", name: "1_Communication", children: [{ type: "folder", name: "Minutes", children: [{ type: "folder", name: "archive", children: [] }] }] },
      { type: "folder", name: "2_Data", children: [{ type: "folder", name: "raw", children: [] }] },
      { type: "folder", name: "3_Work", children: [{ type: "folder", name: "locked", children: [] }] },
    ]
    // 個別に取ると: archive はリンクの先に中身がある、raw は本当に空、locked は読めない。
    const INDIVIDUAL: TreeNode[] = [
      { type: "folder", name: "1_Communication", children: [{ type: "folder", name: "Minutes", children: [{ type: "folder", name: "archive", children: [{ type: "file", name: "20261001_議事録.md" }] }] }] },
      { type: "folder", name: "2_Data", children: [{ type: "folder", name: "raw", children: [] }] },
      { type: "folder", name: "3_Work", children: [{ type: "folder", name: "locked", children: [] }] },
    ]
    const serveSplit = () => {
      listTreeMock.mockResolvedValue(FULL)
      listProjectDirMock.mockImplementation(async (_dir: string, rel: string) => {
        if (rel === "3_Work/locked") throw new DirListErrorMock("read", "Access is denied. (os error 5)")
        return listingOf(INDIVIDUAL, rel)
      })
    }
    const calledFor = (rel: string) => listProjectDirMock.mock.calls.filter(([, r]) => r === rel).length

    it("0 件の枝だけを個別に取り、空・中身・失敗をそれぞれ出す（空と決めつけない）", async () => {
      serveSplit()
      render(<ProjectTree project={PROJECT} onClose={() => {}} />)
      await screen.findByText("3_Work")
      fireEvent.click(screen.getByTitle("すべて開く"))

      expect(await screen.findByText("20261001_議事録.md")).toBeTruthy()
      expect(await screen.findByText(/Access is denied/)).toBeTruthy()
      expect(await screen.findAllByText("空のフォルダです")).toHaveLength(1)
      // 中身のある枝（1_Communication・Minutes・2_Data・3_Work）は全体の列挙で足り、取り直さない。
      expect(calledFor("2_Data")).toBe(0)
      expect(calledFor("1_Communication/Minutes")).toBe(0)
      expect(calledFor("2_Data/raw")).toBe(1)
      expect(calledFor("1_Communication/Minutes/archive")).toBe(1)
      expect(calledFor("3_Work/locked")).toBe(1)
    })

    it("先に個別に開いて取ってあった枝は、全体の列挙の 0 件で上書きしない", async () => {
      serveSplit()
      render(<ProjectTree project={PROJECT} onClose={() => {}} />)
      fireEvent.click(await screen.findByText("1_Communication"))
      fireEvent.click(await screen.findByText("Minutes"))
      fireEvent.click(await screen.findByText("archive"))
      expect(await screen.findByText("20261001_議事録.md")).toBeTruthy()

      fireEvent.click(screen.getByTitle("すべて開く"))
      await waitFor(() => expect(listTreeMock).toHaveBeenCalledTimes(1))
      await screen.findByText("raw")
      expect(screen.getByText("20261001_議事録.md")).toBeTruthy()
      expect(calledFor("1_Communication/Minutes/archive")).toBe(1)
    })

    it("個別の取得の途中ですべて開くを押しても、偽の「空」を出さず、要求も 1 回のまま、個別の結果を出す", async () => {
      serveSplit()
      let resolveArchive: (value: { entries: { name: string; type: "file" | "folder" }[] }) => void = () => {}
      const pending = new Promise<{ entries: { name: string; type: "file" | "folder" }[] }>((r) => (resolveArchive = r))
      listProjectDirMock.mockImplementation(async (_dir: string, rel: string) => {
        if (rel === "1_Communication/Minutes/archive") return pending
        if (rel === "3_Work/locked") throw new DirListErrorMock("read", "Access is denied. (os error 5)")
        return listingOf(INDIVIDUAL, rel)
      })
      render(<ProjectTree project={PROJECT} onClose={() => {}} />)
      // 先に archive を個別に開き、その取得を止めたままにする。
      fireEvent.click(await screen.findByText("1_Communication"))
      fireEvent.click(await screen.findByText("Minutes"))
      fireEvent.click(await screen.findByText("archive"))
      await waitFor(() => expect(calledFor("1_Communication/Minutes/archive")).toBe(1))

      // 取得の途中で「すべて開く」。全体の列挙は archive を 0 件と言うが、空とは出さない。
      fireEvent.click(screen.getByTitle("すべて開く"))
      await waitFor(() => expect(listTreeMock).toHaveBeenCalledTimes(1))
      await screen.findByText("raw")
      expect(await screen.findAllByText("空のフォルダです")).toHaveLength(1) // raw だけ
      expect(await screen.findByText(/Access is denied/)).toBeTruthy() // locked は失敗で片付いた
      expect(screen.getAllByText("読み込み中…")).toHaveLength(1) // 残るのは archive の取得中だけ
      expect(screen.queryByText("20261001_議事録.md")).toBeNull()
      expect(calledFor("1_Communication/Minutes/archive")).toBe(1)

      await act(async () => resolveArchive(listingOf(INDIVIDUAL, "1_Communication/Minutes/archive")))
      expect(await screen.findByText("20261001_議事録.md")).toBeTruthy()
      expect(screen.getAllByText("空のフォルダです")).toHaveLength(1)
      expect(calledFor("1_Communication/Minutes/archive")).toBe(1)
    })
  })

  it("AC-11: 枝の取得に失敗しても他の枝は操作でき、失敗した枝だけを再試行できる", async () => {
    serveTree(PROJECT_TREE)
    let failOnce = true
    listProjectDirMock.mockImplementation(async (_dir: string, rel: string) => {
      if (rel === "3_Work" && failOnce) {
        failOnce = false
        throw new DirListErrorMock("read", "Access is denied. (os error 5)")
      }
      return listingOf(PROJECT_TREE, rel)
    })
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByText("3_Work"))
    expect(await screen.findByText(/Access is denied/)).toBeTruthy()

    fireEvent.click(screen.getByText("1_Communication"))
    expect(await screen.findByText("Minutes")).toBeTruthy()

    fireEvent.click(screen.getByText("再試行"))
    expect(await screen.findByText("20261101_1000_分析")).toBeTruthy()
    expect(listProjectDirMock.mock.calls.filter(([, rel]) => rel === "3_Work")).toHaveLength(2)
    expect(listProjectDirMock.mock.calls.filter(([, rel]) => rel === "")).toHaveLength(1)
  })

  it("AC-11: ルートの失敗は再試行でき、初回表示の所要時間と成否を applog へ渡す", async () => {
    listProjectDirMock.mockRejectedValueOnce(new DirListErrorMock("missing", "The system cannot find the path specified. (os error 3)"))
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    expect(await screen.findByText(/cannot find the path/)).toBeTruthy()
    expect(recordTreeTimingMock).toHaveBeenCalledWith(expect.objectContaining({ action: "render", outcome: "failed", kind: "missing" }))

    serveTree(TREE)
    fireEvent.click(screen.getByText("再試行"))
    await screen.findByText("2_Data")
    const timing = recordTreeTimingMock.mock.calls.map(([f]) => f)
    expect(timing).toContainEqual(expect.objectContaining({ action: "render", outcome: "failed" }))
    // 記録は語と数だけ（案件名・パス・ファイル名を渡さない）。
    expect(JSON.stringify(timing)).not.toMatch(/proj|2_Data|ProjA/)
  })

  it("AC-1: 読み込みが 15 秒を超えると、経過時間と考えられる理由に切り替わる", async () => {
    vi.useFakeTimers()
    try {
      listProjectDirMock.mockReturnValue(new Promise(() => {}))
      render(<ProjectTree project={PROJECT} onClose={() => {}} />)
      expect(screen.getByText("読み込み中…")).toBeTruthy()
      await act(async () => {
        vi.advanceTimersByTime(14_000)
      })
      expect(screen.getByText("読み込み中…")).toBeTruthy()
      await act(async () => {
        vi.advanceTimersByTime(2_000)
      })
      expect(screen.getByRole("status").textContent).toMatch(/時間がかかっています（16 秒経過）/)
      // 更新ボタンが再試行の導線を兼ねる。
      expect(screen.getByTitle("更新")).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it("constructor や __proto__ という名前のフォルダも、ほかのフォルダと同じく開ける", async () => {
    const tricky: TreeNode[] = [
      { type: "folder", name: "__proto__", children: [{ type: "file", name: "p.md" }] },
      { type: "folder", name: "constructor", children: [{ type: "file", name: "c.md" }] },
      { type: "folder", name: "toString", children: [{ type: "file", name: "t.md" }] },
    ]
    serveTree(tricky)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    // 開く前は読み込み中にも失敗にもならず、閉じたフォルダとして並ぶ。
    fireEvent.click(await screen.findByText("constructor"))
    expect(await screen.findByText("c.md")).toBeTruthy()
    fireEvent.click(screen.getByText("__proto__"))
    expect(await screen.findByText("p.md")).toBeTruthy()
    fireEvent.click(screen.getByText("toString"))
    expect(await screen.findByText("t.md")).toBeTruthy()
    expect(listProjectDirMock.mock.calls.map(([, rel]) => rel)).toEqual(["", "constructor", "__proto__", "toString"])

    // 「すべて開く」の取り込み（全体の列挙から枝を埋める）でも同じ名前を扱える。
    fireEvent.click(screen.getByTitle("すべて閉じる"))
    fireEvent.click(screen.getByTitle("すべて開く"))
    expect(await screen.findByText("p.md")).toBeTruthy()
    expect(screen.getByText("c.md")).toBeTruthy()
  })
})

describe("ProjectTree の重なった読み直し（#1656）", () => {
  type Pending = { dir: string; rel: string; resolve: (listing: unknown) => void }

  /** 列挙を手で返す。届いた順に pending に積む。 */
  function holdListings() {
    const pending: Pending[] = []
    listProjectDirMock.mockImplementation(
      (dir: string, rel: string) => new Promise((resolve) => pending.push({ dir, rel, resolve }))
    )
    return pending
  }

  const folders = (...names: string[]) => ({ entries: names.map((name) => ({ name, type: "folder" })) })

  async function focus() {
    await act(async () => {
      focusState.handler!({ payload: true })
    })
  }

  it("遅い応答の間に focus が何度来ても同じ枝は 1 本だけ読み、終わったら最新の読み直しを 1 回だけ出す", async () => {
    const pending = holdListings()
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    expect(pending).toHaveLength(1)

    await focus()
    await focus()
    await focus()
    expect(pending).toHaveLength(1)

    // 最初の応答（focus より前に出た要求）はまず表示し、続けて最新の世代で 1 回だけ取り直す。
    await act(async () => pending[0].resolve(folders("old")))
    expect(screen.getByText("old")).toBeTruthy()
    expect(pending).toHaveLength(2)

    // 2 本目の途中でまた focus が来ても重ねない。
    await focus()
    expect(pending).toHaveLength(2)
    await act(async () => pending[1].resolve(folders("middle")))
    expect(screen.getByText("middle")).toBeTruthy()
    expect(pending).toHaveLength(3)

    await act(async () => pending[2].resolve(folders("newest")))
    expect(screen.getByText("newest")).toBeTruthy()
    expect(screen.queryByText("old")).toBeNull()
    await act(async () => {})
    expect(pending).toHaveLength(3)
    expect(pending.every((p) => p.rel === "")).toBe(true)
  })

  it("開いている枝も focus の間は 1 本ずつ読み、最新の内容に追いつく", async () => {
    const pending = holdListings()
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    await act(async () => pending[0].resolve(folders("2_Data")))
    fireEvent.click(screen.getByText("2_Data"))
    await act(async () => {})
    expect(pending.map((p) => p.rel)).toEqual(["", "2_Data"])

    await focus()
    await focus()
    // 2_Data は取得中なので重ねない。ルートは取得が終わっているので 1 本だけ出す。
    expect(pending.map((p) => p.rel)).toEqual(["", "2_Data", ""])

    await act(async () => pending[1].resolve({ entries: [{ name: "a.md", type: "file" }] }))
    expect(screen.getByText("a.md")).toBeTruthy()
    expect(pending.map((p) => p.rel)).toEqual(["", "2_Data", "", "2_Data"])
    // ルートの 2 本目は 1 回目の focus の世代なので、2 回目の focus の世代でもう 1 本だけ出す。
    await act(async () => pending[2].resolve(folders("2_Data")))
    expect(pending.map((p) => p.rel)).toEqual(["", "2_Data", "", "2_Data", ""])
    await act(async () => pending[3].resolve({ entries: [{ name: "b.md", type: "file" }] }))
    await act(async () => pending[4].resolve(folders("2_Data")))
    expect(screen.getByText("b.md")).toBeTruthy()
    expect(screen.queryByText("a.md")).toBeNull()
    await act(async () => {})
    expect(pending).toHaveLength(5)
  })

  it("A → B → A と選び直しても、取得中の A を重ねて読まず、前の A の結果を出さない", async () => {
    const pending = holdListings()
    const B = { name: "ProjB", path: "/abs/proj/b" }
    const view = render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    view.rerender(<ProjectTree project={B} onClose={() => {}} />)
    await act(async () => {})
    view.rerender(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    expect(pending.map((p) => p.dir)).toEqual(["/abs/proj/a", "/abs/proj/b"])

    // 1 回目の A の応答は捨て、2 回目の A のために読み直す。
    await act(async () => pending[0].resolve(folders("A_first")))
    expect(screen.queryByText("A_first")).toBeNull()
    expect(screen.getByRole("status").textContent).toContain("読み込み中…")
    expect(pending.map((p) => p.dir)).toEqual(["/abs/proj/a", "/abs/proj/b", "/abs/proj/a"])

    // B の応答も今の表示には混ざらない。
    await act(async () => pending[1].resolve(folders("B_only")))
    expect(screen.queryByText("B_only")).toBeNull()

    await act(async () => pending[2].resolve(folders("A_second")))
    expect(screen.getByText("A_second")).toBeTruthy()
    expect(pending).toHaveLength(3)
  })

  it("A で読み終えた表示は、B を経て戻ったときに持ち越さず読み直す", async () => {
    const pending = holdListings()
    const B = { name: "ProjB", path: "/abs/proj/b" }
    const view = render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    await act(async () => pending[0].resolve(folders("A_first")))
    view.rerender(<ProjectTree project={B} onClose={() => {}} />)
    view.rerender(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await act(async () => {})
    expect(screen.queryByText("A_first")).toBeNull()
    expect(pending.map((p) => p.dir)).toEqual(["/abs/proj/a", "/abs/proj/b", "/abs/proj/a"])
    await act(async () => pending[2].resolve(folders("A_second")))
    expect(screen.getByText("A_second")).toBeTruthy()
  })

  it("検索中の全体の列挙も focus で重ねず、終わってから最新の世代で 1 回だけ取り直す", async () => {
    serveTree(TREE)
    const full: ((tree: TreeNode[]) => void)[] = []
    listTreeMock.mockImplementation(() => new Promise((resolve) => full.push(resolve)))
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    await screen.findByText("2_Data")
    fireEvent.change(screen.getByPlaceholderText("ファイル・フォルダを検索"), { target: { value: "md" } })
    await act(async () => {})
    expect(full).toHaveLength(1)

    await focus()
    await focus()
    expect(full).toHaveLength(1)

    await act(async () => full[0]([{ type: "file", name: "old.md" }]))
    expect(screen.getByText("old.md")).toBeTruthy()
    expect(full).toHaveLength(2)
    await act(async () => full[1]([{ type: "file", name: "new.md" }]))
    expect(screen.getByText("new.md")).toBeTruthy()
    expect(screen.queryByText("old.md")).toBeNull()
    await act(async () => {})
    expect(full).toHaveLength(2)
  })
})

// #1994: 開く=無印 / 閉じる=キャレット付きに揃え、「ツリーを閉じる」を X から Panel 系へ移した。
describe("ProjectTree の閉じるボタン（#1994）", () => {
  it("Panel 系のキャレット付きアイコンを描き、クリックで onClose を呼ぶ", async () => {
    serveTree(TREE)
    const onClose = vi.fn()
    render(<ProjectTree project={PROJECT} onClose={onClose} />)
    await screen.findByText("2_Data")

    const close = screen.getByTitle("ツリーを閉じる")
    expect(close.querySelector("svg")?.classList.contains("lucide-panel-right-close")).toBe(true)
    // 一括開閉（ツリーノードの展開/折りたたみ）は別カテゴリなので今回の対象外。
    expect(screen.getByTitle("すべて開く").querySelector("svg")?.classList.contains("lucide-chevrons-up-down")).toBe(true)
    expect(screen.getByTitle("すべて閉じる").querySelector("svg")?.classList.contains("lucide-chevrons-down-up")).toBe(true)

    fireEvent.click(close)
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

const ProjectTree = (props: import("react").ComponentProps<typeof PaneTestProjectTree>) => <PaneLayoutProvider><PaneTestProjectTree {...props} /></PaneLayoutProvider>

describe("ProjectTree の共通の画面（#3140）", () => {
  const KINDS: TreeNode[] = [
    {
      type: "folder",
      name: "3_Work",
      children: [
        { type: "file", name: "minutes.pdf" },
        { type: "file", name: "diagram.html" },
        { type: "file", name: "REPORT.HTM" },
        { type: "file", name: "deck.pptx" },
        { type: "file", name: "tool.exe" },
      ],
    },
  ]

  async function renderExpanded() {
    serveTree(KINDS)
    render(<ProjectTree project={PROJECT} onClose={() => {}} />)
    fireEvent.click(await screen.findByTitle("開く"))
    // 子は開いたときに取得する（#1656）。
    await screen.findByText("minutes.pdf")
  }

  it("AC-1: 表にある種類をクリックすると、相対パスの見出しの共通の画面が開く", async () => {
    // PDF は無害化のレイヤーの入口（read_project_pdf）から読む（#3337）。
    invokeMock.mockResolvedValue(new TextEncoder().encode('{"view":"as_is"}\n%PDF').buffer)
    await renderExpanded()

    fireEvent.click(await screen.findByTitle("/abs/proj/a/3_Work/minutes.pdf"))

    expect(await screen.findByRole("heading", { name: "3_Work/minutes.pdf" })).toBeTruthy()
    expect(invokeMock).toHaveBeenCalledWith("read_project_pdf", expect.objectContaining({ projectDir: "/abs/proj/a", relPath: "3_Work/minutes.pdf" }))
    expect(readProjectPreviewMock).not.toHaveBeenCalled()
  })

  it("HTML も共通の画面をいったん開き、すぐには既定のアプリで開かない（#2806 の合意の変更）", async () => {
    await renderExpanded()

    fireEvent.click(await screen.findByTitle("/abs/proj/a/3_Work/diagram.html"))

    expect(await screen.findByRole("heading", { name: "3_Work/diagram.html" })).toBeTruthy()
    expect(openProjectFileMock).not.toHaveBeenCalled()
  })

  it("AC-9: 表の html 行を「すぐ既定のアプリで開く」に変えると、画面を出さずに開く", async () => {
    htmlOpensDirectly.current = true
    openProjectFileMock.mockResolvedValue(undefined)
    await renderExpanded()

    fireEvent.click(await screen.findByTitle("/abs/proj/a/3_Work/diagram.html"))
    fireEvent.click(await screen.findByTitle("/abs/proj/a/3_Work/REPORT.HTM"))

    expect(openProjectFileMock).toHaveBeenNthCalledWith(1, "/abs/proj/a", "3_Work/diagram.html")
    expect(openProjectFileMock).toHaveBeenNthCalledWith(2, "/abs/proj/a", "3_Work/REPORT.HTM")
    expect(screen.queryByRole("dialog")).toBeNull()
  })

  it("AC-9: すぐ開けなかったら、行に案内を出す（無反応にしない）", async () => {
    htmlOpensDirectly.current = true
    openProjectFileMock.mockRejectedValue({ kind: "open", message: "no app" })
    await renderExpanded()

    fireEvent.click(await screen.findByTitle("/abs/proj/a/3_Work/diagram.html"))

    expect((await screen.findByRole("alert")).textContent).toBe("開けませんでした")
  })

  it("AC-10: 表にない拡張子は今どおり何も起きない", async () => {
    await renderExpanded()

    const row = await screen.findByTitle("/abs/proj/a/3_Work/tool.exe")
    expect(row.tagName).not.toBe("BUTTON")
    fireEvent.click(row)

    expect(screen.queryByRole("dialog")).toBeNull()
    expect(openProjectFileMock).not.toHaveBeenCalled()
  })
})
