// @vitest-environment jsdom
// #1953: 返答文中のプロジェクト相対パスをリンクにし、プレビュー / Finder で開く導線
// （AC-8 / AC-15 / AC-16）。desktop は Tauri アプリでブラウザ経由の [UI] 検証ができないため、
// 画面上の観測もここで担保する（markdown-doc.test.tsx と同じ前例）。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

const { invokeMock } = vi.hoisted(() => ({ invokeMock: vi.fn() }))
vi.mock("@tauri-apps/api/core", async (importOriginal) => ({
  ...await importOriginal<typeof import("@tauri-apps/api/core")>(),
  invoke: invokeMock,
}))

const { activeProjectMock, readProjectFileMock, showProjectEntryMock, previewDialogMock } = vi.hoisted(() => ({
  activeProjectMock: { current: { name: "ProjA", path: "/proj/a" } as { name: string; path: string } | null },
  readProjectFileMock: vi.fn(),
  showProjectEntryMock: vi.fn().mockResolvedValue(undefined),
  previewDialogMock: vi.fn(),
}))
vi.mock("@/components/layout", () => ({ useActiveProject: () => activeProjectMock.current }))
// 移った作業の場所を試す tryWorkPlaces（#3308）は本物を使い、読み取りだけを差し替える。
vi.mock("@/lib/project-files", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/project-files")>(),
  readProjectFile: readProjectFileMock,
}))
vi.mock("@/lib/reveal", () => ({ showProjectEntry: showProjectEntryMock }))
// プレビューダイアログは useProjectFile（Tauri invoke）を持つので、呼ばれた引数だけを観測する。
vi.mock("@/components/markdown-preview-dialog", () => ({
  MarkdownPreviewDialog: (props: { projectDir: string; relPath: string }) => {
    previewDialogMock(props)
    return <div>プレビュー: {props.relPath}</div>
  },
}))

// 既定のブラウザへ渡す口（#155）。渡った URL を観測する。
const { openUrlMock } = vi.hoisted(() => ({ openUrlMock: vi.fn() }))
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: openUrlMock, revealItemInDir: vi.fn() }))

// 画像の部品は Tauri invoke（read_project_image）を持つので、何を描こうとしたかだけを観測する（#2962）。
const { imageDialogMock } = vi.hoisted(() => ({ imageDialogMock: vi.fn() }))
vi.mock("@/components/project-image", () => ({
  ProjectImageThumbnail: (props: { relPath: string; alt?: string }) => <span data-testid="thumbnail">{props.relPath}</span>,
  ImagePreviewDialog: (props: { projectDir: string; relPath: string }) => {
    imageDialogMock(props)
    return <div>画像プレビュー: {props.relPath}</div>
  },
}))

import { MarkdownText } from "@/components/markdown-text"
import { i18n } from "@/lib/i18n"

afterEach(async () => {
  cleanup()
  await i18n.changeLanguage("ja")
  vi.clearAllMocks()
  openUrlMock.mockReset().mockResolvedValue(undefined)
  showProjectEntryMock.mockReset().mockResolvedValue(undefined)
  activeProjectMock.current = { name: "ProjA", path: "/proj/a" }
})

const PLAN = "3_Work/20260904_1030_売上分析/v1/plan.md"

/** パスのリンクを開き、メニュー項目を押す。 */
async function choose(user: ReturnType<typeof userEvent.setup>, path: string, item: string) {
  await user.click(screen.getByRole("button", { name: path }))
  await user.click(await screen.findByRole("menuitem", { name: item }))
}

describe("AC-8: 返答文中のパスがリンクになる", () => {
  it("素の本文中のプロジェクト相対パスがリンクになり、クリックでメニューが出る", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{`計画を作成しました。保存先: ${PLAN}`}</MarkdownText>)

    await user.click(screen.getByRole("button", { name: PLAN }))

    expect(await screen.findByRole("menuitem", { name: "プレビュー" })).toBeTruthy()
    expect(screen.getByRole("menuitem", { name: "フォルダを開く" })).toBeTruthy()
  })

  it("バッククォート内のパスもリンクになる（skill の「保存先」規約 #1953 AC-17）", () => {
    render(<MarkdownText>{`保存先: \`${PLAN}\``}</MarkdownText>)

    expect(screen.getByRole("button", { name: PLAN })).toBeTruthy()
  })

  it("箇条書き・表のセル内のパスもリンクになる", () => {
    render(<MarkdownText>{`- 計画: ${PLAN}\n`}</MarkdownText>)

    expect(screen.getByRole("button", { name: PLAN })).toBeTruthy()
  })

  it("プロジェクト相対パスでない文字列（URL・単語）はリンクにしない", () => {
    render(
      <MarkdownText>{"詳細は https://example.com/3_Work/t/v1/plan.md と 3_Work を参照してください"}</MarkdownText>
    )

    expect(screen.queryByRole("button")).toBeNull()
  })
})

describe("AC-15: リンクからプレビュー / Finder で開く", () => {
  it("「プレビュー」で .md が MarkdownPreviewDialog に渡る", async () => {
    readProjectFileMock.mockResolvedValue("# 分析計画")
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    await choose(user, PLAN, "プレビュー")

    expect(await screen.findByText(`プレビュー: ${PLAN}`)).toBeTruthy()
    expect(previewDialogMock).toHaveBeenCalledWith(expect.objectContaining({ projectDir: "/proj/a", relPath: PLAN }))
  })

  it.each([
    ["ja", "フォルダを開く"],
    ["en", "Open folder"],
  ])("%s の「%s」はプロジェクト内の対象を表示する", async (language, label) => {
    await i18n.changeLanguage(language)
    showProjectEntryMock.mockResolvedValue(undefined)
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    await choose(user, PLAN, label)

    expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", PLAN)
  })

  it("種類ごとの動きの表（#3140）にない拡張子の「プレビュー」は Finder 表示に倒す（本文を描けないため）", async () => {
    showProjectEntryMock.mockResolvedValue(undefined)
    const deck = "3_Work/t/v1/outputs/提案.docx"
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${deck}`}</MarkdownText>)

    await choose(user, deck, "プレビュー")

    expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", deck)
    expect(previewDialogMock).not.toHaveBeenCalled()
  })
})

describe("AC-16: 存在しないパスは「見つかりません」に落ちる", () => {
  it("プレビューの読み取りが失敗しても例外にならず、案内を出す", async () => {
    readProjectFileMock.mockRejectedValue(new Error("plan.md: No such file"))
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    await choose(user, PLAN, "プレビュー")

    expect(await screen.findByText("（見つかりません）")).toBeTruthy()
    expect(previewDialogMock).not.toHaveBeenCalled()
  })

  it("Finder 表示が失敗しても例外にならず、案内を出す", async () => {
    showProjectEntryMock.mockRejectedValue(new Error("no such file"))
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    await choose(user, PLAN, "フォルダを開く")

    expect(await screen.findByText("（見つかりません）")).toBeTruthy()
  })

  it("プロジェクト未選択でも例外にならず、案内を出す", async () => {
    activeProjectMock.current = null
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    await choose(user, PLAN, "プレビュー")

    expect(await screen.findByText("（見つかりません）")).toBeTruthy()
    expect(readProjectFileMock).not.toHaveBeenCalled()
  })
})

// #2027: components を render 内でリテラル生成していたため、親が再描画されるたびに
// react-markdown が「別の型」を受け取り、描画済みサブツリーを丸ごと unmount → remount して
// いた。返答文の中に置いた state（ProjectPathLink の previewOpen）はそこで消えるので、
// 打鍵や稼働表示の更新だけでプレビューが無言で閉じた。既存テストは一度も再描画しないので
// この class をすり抜けていた。
describe("#2027: 再描画で返答文サブツリーが remount されない", () => {
  it("プレビューを開いたまま親を再描画してもダイアログが残る", async () => {
    readProjectFileMock.mockResolvedValue("# 分析計画")
    const user = userEvent.setup()
    const { rerender } = render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)
    await choose(user, PLAN, "プレビュー")
    expect(await screen.findByText(`プレビュー: ${PLAN}`)).toBeTruthy()

    // 本文は変わらず、親だけが再描画された状況（入力欄への打鍵・稼働表示の周期更新）。
    rerender(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)

    expect(screen.getByText(`プレビュー: ${PLAN}`)).toBeTruthy()
  })

  it("返答文の末尾に段落が追記された再描画でもダイアログが残る", async () => {
    readProjectFileMock.mockResolvedValue("# 分析計画")
    const user = userEvent.setup()
    const { rerender } = render(<MarkdownText>{`保存先: ${PLAN}`}</MarkdownText>)
    await choose(user, PLAN, "プレビュー")
    expect(await screen.findByText(`プレビュー: ${PLAN}`)).toBeTruthy()

    rerender(<MarkdownText>{`保存先: ${PLAN}\n\n続けて集計します。`}</MarkdownText>)

    expect(screen.getByText(`プレビュー: ${PLAN}`)).toBeTruthy()
  })
})

describe("#2861: Markdown リンクで書かれた保存先もパスのリンクになる", () => {
  it("宛先がプロジェクト相対パスのリンクは、パス名のボタンになりメニューが出る（AC-1）", async () => {
    const user = userEvent.setup()
    const path = "1_Communication/Minutes/議事.md"
    render(<MarkdownText>{`保存先: [${path}](${path})`}</MarkdownText>)

    await user.click(screen.getByRole("button", { name: path }))

    expect(await screen.findByRole("menuitem", { name: "プレビュー" })).toBeTruthy()
    expect(screen.getByRole("menuitem", { name: "フォルダを開く" })).toBeTruthy()
  })

  it("URL エンコードされた宛先は元のパスに戻してボタンにする（AC-2）", () => {
    render(<MarkdownText>{"[議事録](1_Communication/Minutes/%E8%AD%B0%E4%BA%8B.md)"}</MarkdownText>)

    expect(screen.getByRole("button", { name: "1_Communication/Minutes/議事.md" })).toBeTruthy()
  })

  it("外部 URL のリンクは素の <a> のまま（AC-3）", () => {
    render(<MarkdownText>{"[公式](https://example.com/3_Work/a.md)"}</MarkdownText>)

    expect(screen.queryByRole("button")).toBeNull()
    expect(screen.getByRole("link", { name: "公式" }).getAttribute("href")).toBe("https://example.com/3_Work/a.md")
  })
})

describe("#2962: 返答文中の画像", () => {
  const PAGE = "3_Work/t/v1/render/page_01.png"
  const ROUGH = "3_Work/t/v1/rough/sheet_rough.jpg"
  const thumbnails = () => screen.queryAllByTestId("thumbnail").map((el) => el.textContent)

  it("画像パスはリンクになり、自動では画像を表示しない", () => {
    render(<MarkdownText>{`ページ画像: ${PAGE}\n\nラフ: \`${ROUGH}\``}</MarkdownText>)

    expect(thumbnails()).toEqual([])
    expect(screen.getByRole("button", { name: PAGE })).toBeTruthy()
    expect(screen.getByRole("button", { name: ROUGH })).toBeTruthy()
  })

  it("画像記法は各位置に描き、リンクとコードブロック内のパスは自動表示しない", () => {
    const text = "意味 A\n\n![a](3_Work/x/a.png)\n\n根拠 A\n\n```text\n3_Work/x/c.png\n```\n\n意味 B\n\n![b](3_Work/x/b.png)\n\n根拠 B\n\n[保存先](3_Work/x/c.png)"
    const view = render(<MarkdownText>{text}</MarkdownText>)
    expect(thumbnails()).toEqual(["3_Work/x/a.png", "3_Work/x/b.png"])
    expect(view.container.textContent).toMatch(/意味 A.*3_Work\/x\/a\.png.*根拠 A.*意味 B.*3_Work\/x\/b\.png.*根拠 B/s)

    view.rerender(<MarkdownText>{text}</MarkdownText>)
    expect(thumbnails()).toEqual(["3_Work/x/a.png", "3_Work/x/b.png"])
  })

  it("AC-10: 外部 URL の画像記法は <img> を出さず、alt のリンクにする", () => {
    const { container } = render(<MarkdownText>{"![外部](https://example.com/x.png?q=secret)"}</MarkdownText>)

    expect(container.querySelector("img")).toBeNull()
    expect(screen.getByRole("link", { name: "外部" }).getAttribute("href")).toBe("https://example.com/x.png?q=secret")
  })

  it("標準フォルダ以外・プロジェクト直下や空白入りの画像も表示できる", () => {
    render(<MarkdownText>{"![a](image.png)\n\n![b](<assets/売上 図.png>)"}</MarkdownText>)
    expect(thumbnails()).toEqual(["image.png", "assets/売上 図.png"])
  })

  it("プロジェクト外へのパスは画像として読まない", () => {
    render(<MarkdownText>{"![a](../secret.png)\n\n![b](/etc/secret.png)\n\n![c](%2e%2e/secret.png)"}</MarkdownText>)
    expect(thumbnails()).toEqual([])
  })

  it("AC-15: .md 相対の画像記法は読まず、alt テキストだけを出す", () => {
    const { container } = render(<MarkdownText>{"![図](./img.png)"}</MarkdownText>)

    expect(container.querySelector("img")).toBeNull()
    expect(thumbnails()).toEqual([])
    expect(screen.getByText("図")).toBeTruthy()
  })

  it("AC-7: 画像パスの「プレビュー」は Finder ではなく画像プレビューを開く", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${PAGE}`}</MarkdownText>)

    await choose(user, PAGE, "プレビュー")

    expect(await screen.findByText(`画像プレビュー: ${PAGE}`)).toBeTruthy()
    expect(imageDialogMock).toHaveBeenCalledWith(expect.objectContaining({ projectDir: "/proj/a", relPath: PAGE }))
    expect(showProjectEntryMock).not.toHaveBeenCalled()
    expect(readProjectFileMock).not.toHaveBeenCalled()
  })
})

describe("#3308 AC-18: 月・年のフォルダへ移った作業へのリンク", () => {
  const OLD = "3_Work/20261003_0900_市場調査/v1/outputs/findings.md"
  const MOVED = "3_Work/202610/20261003_0900_市場調査/v1/outputs/findings.md"
  const missing = new Error("not found")

  it("書かれた場所に無ければ、名前の日付の月のフォルダの場所をプレビューで開く", async () => {
    readProjectFileMock.mockImplementation(async (_dir: string, path: string) => {
      if (path === MOVED) return "# 調査"
      throw missing
    })
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${OLD}`}</MarkdownText>)

    await choose(user, OLD, "プレビュー")

    expect(await screen.findByText(`プレビュー: ${MOVED}`)).toBeTruthy()
    expect(readProjectFileMock.mock.calls.map(([, path]) => path)).toEqual([OLD, MOVED])
    expect(screen.queryByText("（見つかりません）")).toBeNull()
  })

  it("整理後の Office 成果物のリンクは実際の場所を既定のアプリに渡す", async () => {
    const old = OLD.replace("findings.md", "報告.pptx")
    const moved = MOVED.replace("findings.md", "報告.pptx")
    invokeMock.mockImplementation(async (command: string, args?: { relPath?: string }) =>
      command === "project_entry_exists" && args?.relPath === moved)
    const user = userEvent.setup()
    render(<MarkdownText>{old}</MarkdownText>)

    await choose(user, old, "プレビュー")
    expect(await screen.findByRole("heading", { name: moved })).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "既定のアプリで開く" }))
    expect(invokeMock).toHaveBeenCalledWith("open_project_file", { projectDir: "/proj/a", relPath: moved })
  })

  it("去年の作業は年・月のフォルダの場所を「フォルダを開く」で開く", async () => {
    const old = "3_Work/20251203_1000_売上分析/v1/outputs/deck.pptx"
    const moved = "3_Work/2025/202512/20251203_1000_売上分析/v1/outputs/deck.pptx"
    showProjectEntryMock.mockImplementation(async (_dir: string, path: string) => {
      if (path !== moved) throw missing
    })
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${old}`}</MarkdownText>)

    await choose(user, old, "フォルダを開く")

    await vi.waitFor(() => expect(showProjectEntryMock).toHaveBeenCalledTimes(3))
    expect(showProjectEntryMock.mock.calls.map(([, path]) => path)).toEqual([
      old,
      "3_Work/202512/20251203_1000_売上分析/v1/outputs/deck.pptx",
      moved,
    ])
    expect(screen.queryByText("（見つかりません）")).toBeNull()
  })

  it("どこにも無ければ、今までどおり「見つかりません」に落ちる", async () => {
    readProjectFileMock.mockRejectedValue(missing)
    const user = userEvent.setup()
    render(<MarkdownText>{`保存先: ${OLD}`}</MarkdownText>)

    await choose(user, OLD, "プレビュー")

    expect(await screen.findByText("（見つかりません）")).toBeTruthy()
    expect(readProjectFileMock).toHaveBeenCalledTimes(3)
    expect(previewDialogMock).not.toHaveBeenCalled()
  })
})

describe("#3628: 末尾に / の付いたフォルダの保存先", () => {
  const folder = "3_Work/sample/v1/outputs"
  describe.each([
    ["インライン code", (written: string) => `保存先: \`${written}\``],
    ["Markdown リンク", (written: string) => `保存先: [${written}](${written})`],
  ])("%s", (_form, markdown) => {
    it.each([`${folder}/`, folder])("%s は表記のまま出し、「フォルダを開く」でフォルダの中身を開く", async (written) => {
      const user = userEvent.setup()
      render(<MarkdownText>{markdown(written)}</MarkdownText>)

      await choose(user, written, "フォルダを開く")

      await vi.waitFor(() => expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", folder))
      expect(screen.queryByText("（見つかりません）")).toBeNull()
    })
  })

  it("フォルダの「プレビュー」も中身を開く（本文を描けないため）", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{"`3_Work/sample/v1/outputs/`"}</MarkdownText>)

    await choose(user, "3_Work/sample/v1/outputs/", "プレビュー")

    await vi.waitFor(() => expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", folder))
  })

  it("標準フォルダ名だけ・ふつうのコードはリンクにしない", () => {
    render(
      <MarkdownText>{"`3_Work/` と `npm run build` と `3_Work/a//`"}</MarkdownText>,
    )

    expect(screen.queryByRole("button")).toBeNull()
    expect(screen.getByText("npm run build").tagName).toBe("CODE")
  })

  it("地の文の 3_Work のフォルダは今までどおり末尾の / を外してリンクにする", () => {
    render(<MarkdownText>{"保存先は 3_Work/sample/v1/outputs/ です"}</MarkdownText>)

    expect(screen.getByRole("button", { name: "3_Work/sample/v1/outputs" })).toBeTruthy()
  })
})

describe("Issue #143: 作業名に全角の括弧・中黒・空白がある成果物のリンク", () => {
  const BRACKET = "3_Work/20261211_1326_コメント第2章（旧p13-17）対応/v1/outputs/a.pptx"
  const SPACE = "3_Work/20261211_1105_提案書 第1章の再構成/v1/outputs/a.pptx"

  it("全角の括弧を含む宛先のリンクは、メニューの出るパスのボタンになる（AC-5）", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{`[a.pptx](${BRACKET})`}</MarkdownText>)

    expect(screen.queryByRole("link")).toBeNull()
    await user.click(screen.getByRole("button", { name: BRACKET }))
    expect(await screen.findByRole("menuitem", { name: "プレビュー" })).toBeTruthy()
  })

  it("<> で囲んだ空白入りの宛先は、空白を含む全体のパスを開く（AC-6）", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{`[a.pptx](<${SPACE}>)`}</MarkdownText>)

    await choose(user, SPACE, "フォルダを開く")

    await vi.waitFor(() => expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", SPACE))
  })

  it("バッククォートで囲んだ空白入りのパスもボタンになる（AC-7）", () => {
    render(<MarkdownText>{`保存先: \`${SPACE}\``}</MarkdownText>)

    expect(screen.getByRole("button", { name: SPACE })).toBeTruthy()
  })

  it("外部 URL とプロジェクトの外を指す宛先はボタンにならない（AC-8）", () => {
    render(<MarkdownText>{"[x](https://example.com/3_Work/a.md) と [y](3_Work/../../etc/a.md)"}</MarkdownText>)

    expect(screen.queryByRole("button")).toBeNull()
    expect(screen.getAllByRole("link")).toHaveLength(2)
  })
})

describe("#155: 返答文の Web リンクを既定のブラウザで開く", () => {
  const logLines = () =>
    invokeMock.mock.calls.filter(([cmd]) => cmd === "app_log_write").map(([, args]) => (args as { message: string }).message)

  it("AC-3: Markdown リンクと裸の URL は、クエリとフラグメントを保ったまま各 1 回だけ渡る", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{"根拠は [出典](https://example.com/a?b=1&c=2#sec) と http://example.org/x?y=z#frag です"}</MarkdownText>)
    await user.click(screen.getByRole("link", { name: "出典" }))
    expect(openUrlMock).toHaveBeenCalledTimes(1)
    expect(openUrlMock).toHaveBeenLastCalledWith("https://example.com/a?b=1&c=2#sec")
    await user.click(screen.getByRole("link", { name: "http://example.org/x?y=z#frag" }))
    expect(openUrlMock).toHaveBeenCalledTimes(2)
    expect(openUrlMock).toHaveBeenLastCalledWith("http://example.org/x?y=z#frag")
  })

  it("AC-3: 外部画像の代わりのリンクも既定のブラウザへ渡る", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{"![外部](https://example.com/x.png?q=1)"}</MarkdownText>)
    await user.click(screen.getByRole("link", { name: "外部" }))
    expect(openUrlMock.mock.calls).toEqual([["https://example.com/x.png?q=1"]])
  })

  it("AC-3: file:・javascript:・不正な URL・相対の宛先は渡らない", async () => {
    const user = userEvent.setup()
    render(
      <MarkdownText>
        {"[f](file:///C:/Windows/System32/calc.exe) [j](javascript:alert(1)) [bad](https://) [rel](notes/a.html) [mail](mailto:a@example.com)"}
      </MarkdownText>,
    )
    for (const name of ["f", "j", "bad", "rel", "mail"]) {
      const el = screen.queryByRole("link", { name }) ?? screen.getByText(name)
      await user.click(el)
    }
    expect(openUrlMock).not.toHaveBeenCalled()
  })

  it("AC-1: 押しても会話の画面に新しい窓を開かせない（既定の遷移を止める）", () => {
    render(<MarkdownText>{"[出典](https://example.com/a)"}</MarkdownText>)
    const link = screen.getByRole("link", { name: "出典" })
    expect(link.getAttribute("target")).toBeNull()
    const event = new MouseEvent("click", { bubbles: true, cancelable: true })
    link.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })

  it("AC-4: 同じ回答の成果物リンクはプロジェクト内の操作のままで、ブラウザへ渡らない", async () => {
    const user = userEvent.setup()
    render(<MarkdownText>{`[出典](https://example.com/a) と [${PLAN}](${PLAN})`}</MarkdownText>)
    await choose(user, PLAN, "フォルダを開く")
    expect(showProjectEntryMock).toHaveBeenCalledWith("/proj/a", PLAN)
    expect(openUrlMock).not.toHaveBeenCalled()
  })

  it("AC-5: 開けなければ案内を出し、applog に理由を残すが URL 全文は残さない", async () => {
    const user = userEvent.setup()
    openUrlMock.mockRejectedValue("Not allowed to open url https://example.com/private/path?token=SECRET#frag")
    render(<MarkdownText>{"[出典](https://example.com/private/path?token=SECRET#frag)"}</MarkdownText>)
    await user.click(screen.getByRole("link", { name: "出典" }))
    expect((await screen.findByRole("alert")).textContent).toBe("ブラウザで開けませんでした")
    const lines = logLines()
    expect(lines).toEqual(["[web-link] failed scheme=https host=example.com reason=not_allowed"])
    expect(lines.join("\n")).not.toMatch(/private|token|SECRET|frag/)
  })

  it("AC-5: OS が開けなかった失敗は open_failed として残る", async () => {
    const user = userEvent.setup()
    openUrlMock.mockRejectedValue(new Error("Failed to launch the default browser"))
    render(<MarkdownText>{"[出典](https://example.com/a)"}</MarkdownText>)
    await user.click(screen.getByRole("link", { name: "出典" }))
    await screen.findByRole("alert")
    expect(logLines()).toEqual(["[web-link] failed scheme=https host=example.com reason=open_failed"])
  })
})
