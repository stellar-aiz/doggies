// @vitest-environment jsdom
// #1466: .md カードの折りたたみ既定と、「保存できない表示では編集させない」不変条件。
// #1918: 本文が controlled になったこと（props で決まり、変化に追随する）。所有者ごしの
// 挙動（読み込み・保存・主体の切替）は project-file-doc.test.tsx が持つ。
// Tauri アプリのため画面キャプチャ経路が使えず、[UI] 相当の観測も本 DOM テストで担保する
// （routine-folder-picker.test.tsx と同じ前例）。
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen } from "@testing-library/react"

// react-markdown の描画は本テストの関心外。素の div に落として本文文字列を観測する。
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

import { MarkdownDoc } from "@/components/ai-agent/markdown-doc"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const BODY = "# 本文（ここが中身）"

describe("MarkdownDoc の折りたたみ（#1466 AC-9）", () => {
  it("defaultOpen を渡さなければ本文を描画せず aria-expanded=false", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} />)

    expect(screen.getByRole("button", { name: "findings.md" }).getAttribute("aria-expanded")).toBe("false")
    expect(screen.queryByText(BODY)).toBeNull()
  })

  it("defaultOpen を渡すと本文を描画し aria-expanded=true", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} defaultOpen />)

    expect(screen.getByRole("button", { name: "findings.md" }).getAttribute("aria-expanded")).toBe("true")
    expect(screen.getByText(BODY)).toBeTruthy()
  })

  it("見出しのクリックで開き、もう一度クリックで閉じる", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} />)
    const header = screen.getByRole("button", { name: "findings.md" })

    fireEvent.click(header)
    expect(screen.getByText(BODY)).toBeTruthy()

    fireEvent.click(header)
    expect(screen.queryByText(BODY)).toBeNull()
  })

  it("カードが複数並んでも開くのは押した 1 枚だけ", () => {
    render(
      <>
        <MarkdownDoc filename="findings.md" value="findings の中身" />
        <MarkdownDoc filename="data-quality.md" value="data-quality の中身" />
      </>
    )

    fireEvent.click(screen.getByRole("button", { name: "findings.md" }))

    expect(screen.getByText("findings の中身")).toBeTruthy()
    expect(screen.queryByText("data-quality の中身")).toBeNull()
  })
})

describe("MarkdownDoc の本文は controlled（#1918 AC-6）", () => {
  it("本文は props で決まる（プレビューも編集欄も value を映す）", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} defaultOpen onChange={vi.fn()} onSave={vi.fn()} />)

    expect(screen.getByText(BODY)).toBeTruthy()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(BODY)
  })

  it("マウント後に value が変わったら追随する（旧 useState(markdown) の握り込みが無い）", () => {
    const { rerender } = render(<MarkdownDoc filename="findings.md" value="初期本文" defaultOpen />)
    expect(screen.getByText("初期本文")).toBeTruthy()

    rerender(<MarkdownDoc filename="findings.md" value="外から差し替わった本文" defaultOpen />)

    expect(screen.getByText("外から差し替わった本文")).toBeTruthy()
    expect(screen.queryByText("初期本文")).toBeNull()
  })

  it("編集中の value 差し替えにも追随する（編集欄が古い本文を握り続けない）", () => {
    const { rerender } = render(
      <MarkdownDoc filename="findings.md" value="初期本文" onChange={vi.fn()} onSave={vi.fn()} />
    )
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("初期本文")

    rerender(<MarkdownDoc filename="findings.md" value="犬が書いた本文" onChange={vi.fn()} onSave={vi.fn()} />)

    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("犬が書いた本文")
  })

  it("入力は onChange へ渡すだけで、自分では本文を持たない", () => {
    const onChange = vi.fn()
    render(<MarkdownDoc filename="findings.md" value={BODY} onChange={onChange} onSave={vi.fn()} />)

    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# 修正後" } })

    expect(onChange).toHaveBeenCalledWith("# 修正後")
    // 親が value を更新しない限り表示は変わらない（＝カードは本文の所有者ではない）。
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(BODY)
  })
})

describe("MarkdownDoc の編集・保存（#1466 AC-8 / AC-10）", () => {
  it("AC-8: onSave が無ければ編集ボタンを出さない（捨てられる編集を誘発しない）", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} defaultOpen />)

    expect(screen.queryByRole("button", { name: "編集" })).toBeNull()
    expect(screen.queryByRole("textbox")).toBeNull()
  })

  it("AC-10: 折りたたみ状態で「編集」を押すとカードが開いて Textarea が出る", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} onSave={vi.fn()} />)

    fireEvent.click(screen.getByRole("button", { name: "編集" }))

    expect(screen.getByRole("button", { name: "findings.md" }).getAttribute("aria-expanded")).toBe("true")
    expect(screen.getByRole("textbox")).toBeTruthy()
  })

  it("「保存」押下で onSave を呼ぶ", () => {
    const onSave = vi.fn()
    render(<MarkdownDoc filename="findings.md" value={BODY} onChange={vi.fn()} onSave={onSave} />)

    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))

    expect(onSave).toHaveBeenCalledTimes(1)
  })

  it("保存状態は saveState prop で描く（保存中は押せない / 保存後はスタンプ / 失敗は理由）", () => {
    const { rerender } = render(
      <MarkdownDoc
        filename="findings.md"
        value={BODY}
        onChange={vi.fn()}
        onSave={vi.fn()}
        saveState={{ status: "idle" }}
      />
    )
    fireEvent.click(screen.getByRole("button", { name: "編集" }))

    rerender(
      <MarkdownDoc
        filename="findings.md"
        value={BODY}
        onChange={vi.fn()}
        onSave={vi.fn()}
        saveState={{ status: "saving" }}
      />
    )
    expect((screen.getByRole("button", { name: "保存中…" }) as HTMLButtonElement).disabled).toBe(true)

    rerender(
      <MarkdownDoc
        filename="findings.md"
        value={BODY}
        onChange={vi.fn()}
        onSave={vi.fn()}
        saveState={{ status: "saved" }}
      />
    )
    expect(screen.getByText("保存しました")).toBeTruthy()

    rerender(
      <MarkdownDoc
        filename="findings.md"
        value={BODY}
        onChange={vi.fn()}
        onSave={vi.fn()}
        saveState={{ status: "error", error: "permission denied" }}
      />
    )
    expect(screen.getByText(/保存に失敗しました: permission denied/)).toBeTruthy()
  })
})

describe("MarkdownDoc の編集欄の行番号（#2280 AC-8）", () => {
  const numbers = () => screen.getAllByTestId("line-number").map((el) => el.textContent)

  it("論理行ごとに 1 から番号を振る（末尾の改行も 1 行と数える）", () => {
    render(<MarkdownDoc filename="findings.md" value={"# 見出し\n\n本文\n"} onChange={vi.fn()} onSave={vi.fn()} />)
    fireEvent.click(screen.getByRole("button", { name: "編集" }))

    expect(numbers()).toEqual(["1", "2", "3", "4"])
  })

  it("本文の行数が変われば番号も追随する", () => {
    const { rerender } = render(<MarkdownDoc filename="findings.md" value="1行" onChange={vi.fn()} onSave={vi.fn()} />)
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    expect(numbers()).toEqual(["1"])

    rerender(<MarkdownDoc filename="findings.md" value={"1行\n2行"} onChange={vi.fn()} onSave={vi.fn()} />)
    expect(numbers()).toEqual(["1", "2"])
  })

  it("プレビューには行番号を出さない", () => {
    render(<MarkdownDoc filename="findings.md" value={BODY} defaultOpen onChange={vi.fn()} onSave={vi.fn()} />)

    expect(screen.queryAllByTestId("line-number")).toHaveLength(0)
  })

  it("#2295: 番号と複製を明示した列へ重ね、本文列へ残り幅を渡す", () => {
    render(
      <MarkdownDoc
        filename="findings.md"
        value={"長い日本語の本文\nhttps://example.com/a-very-long-path-without-spaces"}
        onChange={vi.fn()}
        onSave={vi.fn()}
      />
    )
    fireEvent.click(screen.getByRole("button", { name: "編集" }))

    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement
    const editor = textarea.parentElement
    const lineNumbers = screen.getAllByTestId("line-number")
    const lineMirrors = screen.getAllByTestId("line-mirror")

    expect(editor?.className).toContain("grid-cols-[max-content_minmax(0,1fr)]")
    expect(textarea.style.gridColumn).toBe("2")
    expect(textarea.style.gridRow).toBe("1 / span 3")
    expect(textarea.className).toContain("min-w-0")
    expect(lineNumbers.map((el) => [el.style.gridColumn, el.style.gridRow])).toEqual([
      ["1", "1"],
      ["1", "2"],
    ])
    expect(lineMirrors.map((el) => [el.style.gridColumn, el.style.gridRow])).toEqual([
      ["2", "1"],
      ["2", "2"],
    ])
  })
})

describe("MarkdownDoc の先頭の frontmatter（#3202 AC-8）", () => {
  const MINUTES = "---\ntitle: 定例\nparticipants:\n- 山田\n---\n# 定例\n\n本文"

  it("プレビューは frontmatter を除いた本文を描き、編集欄は原文のまま見せる", () => {
    render(<MarkdownDoc filename="minutes.md" value={MINUTES} defaultOpen onChange={vi.fn()} onSave={vi.fn()} />)

    expect(screen.getByText((text) => text.startsWith("# 定例"))).toBeTruthy()
    expect(screen.queryByText((text) => text.includes("participants"))).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe(MINUTES)
  })

  it("frontmatter の無い本文はそのまま描く", () => {
    render(<MarkdownDoc filename="minutes.md" value={"---\n\n先頭が水平線\n\n---\n後半"} defaultOpen />)

    expect(screen.getByText((text) => text.startsWith("---\n\n先頭が水平線"), { normalizer: (text) => text })).toBeTruthy()
  })
})
