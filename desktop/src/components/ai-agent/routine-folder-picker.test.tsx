// @vitest-environment jsdom
// #1389・#3381: 「ルーチン業務の実行」カードが、規則に合わない定義を沈黙させず警告することを検証する。
// #1466: 候補一覧からフルパス表示を落とし、目玉プレビューで編集・保存できることを検証する。
// #1919: 走査結果は在り処だけを運び、プレビューの本文は useProjectFile が読む。
// FS 走査（findRoutineCandidates）・ファイル I/O・activeProject を差し替え、描画を観測する。
// Tauri アプリのため画面キャプチャ経路は使えないので、両 Issue の [UI] 項目は本 DOM テストで
// 担保する（`docs/history/20260729_desktop-ui-uat-evidence.md` の screenshot 証跡はユーザー判断で不要とした）。
import { useState } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"

// 開いているプロジェクトはテストから差し替える（#1919 の主体切替検証で使う）。
const { activeProjectRef } = vi.hoisted(() => ({
  activeProjectRef: { current: { name: "ProjA", path: "/proj/a" } },
}))
vi.mock("@/components/layout", () => ({
  useActiveProject: () => activeProjectRef.current,
}))

vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))

const { findRoutineCandidatesMock } = vi.hoisted(() => ({
  findRoutineCandidatesMock: vi.fn(),
}))
vi.mock("@/lib/routine-artifacts", () => ({
  findRoutineCandidates: findRoutineCandidatesMock,
}))

const { readProjectFileMock, writeProjectFileMock } = vi.hoisted(() => ({
  readProjectFileMock: vi.fn(),
  writeProjectFileMock: vi.fn(),
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    readProjectFile: readProjectFileMock,
    writeProjectFile: writeProjectFileMock,
  })
})

import { applyLanguage } from "@/lib/i18n"
import { LauncherFocusProvider } from "@/components/ai-agent/launcher-focus"
import { RoutineFolderPicker } from "@/components/ai-agent/routine-folder-picker"

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  activeProjectRef.current = { name: "ProjA", path: "/proj/a" }
})

const noop = () => {}

// 走査は在り処だけを返す（本文は持たない。#1919）。
const candidate = (name: string) => ({ name, path: `3_Work/Routine/${name}/SKILL.md` })

// 規則に合わない定義はパスだけを返す（フォルダ名の違反と、Routine/ 直下の .md）。
const misnamed = (path: string) => path

describe("RoutineFolderPicker の命名違反の警告（#1389・#3381 AC-10）", () => {
  it("AC-4: 違反だけのプロジェクト → 警告・該当パス一覧・置き場所の決まりが出る", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [],
      misnamed: [
        misnamed("3_Work/Routine/日本語の名前/SKILL.md"),
        misnamed("3_Work/Routine/memo.md"),
      ],
    })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    const warning = await screen.findByText(/名前が決まりに合わないため候補にできない指示書が 2 件あります/)
    expect(warning).toBeTruthy()
    // 置き場所の決まりが名指しされている。
    expect(warning.textContent).toContain("として置くと実行できます")
    expect(screen.getByText("3_Work/Routine/")).toBeTruthy()
    // 該当パスが列挙されている。
    expect(screen.getByText("3_Work/Routine/日本語の名前/SKILL.md")).toBeTruthy()
    expect(screen.getByText("3_Work/Routine/memo.md")).toBeTruthy()
  })

  it("AC-5: 命名違反を示した上で、指示書作成の入力も案内する", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [],
      misnamed: [misnamed("3_Work/Routine/日本語の名前/SKILL.md")],
    })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    await screen.findByText(/名前が決まりに合わないため候補にできない指示書が 1 件あります/)
    expect(screen.getByText(/どんな指示書を作成したいか/)).toBeTruthy()
    expect(screen.getByRole("button", { name: "指示書を作成する" })).toBeTruthy()
  })

  it("AC-6: 正規名のみのプロジェクト → 警告は出ず、候補一覧と「この指示書で実行」が出る", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("scorecard")],
      misnamed: [],
    })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    expect(await screen.findByText(/指示書.*を 1 件見つけました/)).toBeTruthy()
    expect(screen.queryByText(/名前が決まりに合わない/)).toBeNull()
    expect(screen.getByRole("button", { name: "この指示書で実行" })).toBeTruthy()
  })

  it("違反ファイルが無く候補も 0 件のときは従来どおり作成導線を前面に出す", async () => {
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [], misnamed: [] })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    expect(await screen.findByText(/どんな指示書を作成したいか/)).toBeTruthy()
    expect(screen.queryByText(/名前が決まりに合わない/)).toBeNull()
  })
})

describe("RoutineFolderPicker を開いたときのフォーカス（#1925）", () => {
  // 走査は非同期なので、届く前に手前の要素へ飛ばさず、届いてから先頭候補へ移す。
  it("走査が返るまで待ち、先頭の候補へ移す", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("scorecard"), candidate("interview-summary")],
      misnamed: [],
    })

    render(
      <LauncherFocusProvider active>
        <RoutineFolderPicker onRun={noop} onCreate={noop} />
      </LauncherFocusProvider>
    )
    // 走査中は移す先が確定していないので、どこへも移さない。
    expect(document.activeElement).toBe(document.body)

    // プレビュー（目玉）ボタンではなく、選択そのものの行へ移す。
    const first = await screen.findByRole("button", { name: "scorecard" })
    await waitFor(() => expect(document.activeElement).toBe(first))
  })

  it("候補が無ければ候補ボタンへフォーカスを移さない", async () => {
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [], misnamed: [] })

    render(
      <LauncherFocusProvider active>
        <RoutineFolderPicker onRun={noop} onCreate={noop} />
      </LauncherFocusProvider>
    )

    await screen.findByRole("button", { name: "指示書を作成する" })
    expect(document.activeElement).toBe(document.body)
  })
})

describe("RoutineFolderPicker の候補表示と編集・保存（#1466）", () => {
  it("AC-13: 候補行にフルパスを出さず、ルーチンの名前（フォルダ名）だけを出す", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("scorecard"), candidate("interview-summary")],
      misnamed: [],
    })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    expect(await screen.findByText("scorecard")).toBeTruthy()
    expect(screen.getByText("interview-summary")).toBeTruthy()
    expect(screen.queryByText("3_Work/Routine/scorecard/SKILL.md")).toBeNull()
    expect(screen.queryByText("3_Work/Routine/interview-summary/SKILL.md")).toBeNull()
  })

  it("AC-14: 命名違反の警告ではパスを出し続ける（どれを直すべきか判る。#1389 の回帰防止）", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("scorecard")],
      misnamed: [misnamed("3_Work/Routine/日本語の名前/SKILL.md")],
    })

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    expect(await screen.findByText("3_Work/Routine/日本語の名前/SKILL.md")).toBeTruthy()
  })

  it("AC-4: 目玉プレビューから編集 → 保存で実ファイルへ書き戻る", async () => {
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [candidate("scorecard")], misnamed: [] })
    readProjectFileMock.mockResolvedValue("# 指示書")
    writeProjectFileMock.mockResolvedValue(undefined)

    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)

    fireEvent.click(await screen.findByRole("button", { name: "scorecard の SKILL.md を表示" }))
    fireEvent.click(await screen.findByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# 指示書（修正後）" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))

    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith(
        "/proj/a",
        "3_Work/Routine/scorecard/SKILL.md",
        "# 指示書（修正後）",
        { status: "ready", text: "# 指示書" }
      )
    )
    expect(await screen.findByText("保存しました")).toBeTruthy()
  })

  it("AC-5: 「この指示書で実行」は本文ではなくパスを渡す（実行先が読み直す。#1919）", async () => {
    // 旧実装は走査結果の本文コピーを実行へ渡していたため、プレビューで保存したら候補側の
    // コピーも同期する（applySaved）必要があった。パスだけを渡す形にすると、その同期ごと
    // 消える（本文の所有者は実行先の useProjectFile 1 つになる）。
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [candidate("scorecard")], misnamed: [] })
    readProjectFileMock.mockResolvedValue("# 指示書")
    writeProjectFileMock.mockResolvedValue(undefined)
    const onRun = vi.fn()

    render(<RoutineFolderPicker onRun={onRun} onCreate={noop} />)

    fireEvent.click(await screen.findByRole("button", { name: "scorecard の SKILL.md を表示" }))
    fireEvent.click(await screen.findByRole("button", { name: "編集" }))
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "# 指示書（修正後）" } })
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await screen.findByText("保存しました")

    // ダイアログを閉じてから実行する（モーダル中は背後のボタンを押せない）。
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    fireEvent.click(await screen.findByRole("button", { name: "この指示書で実行" }))

    expect(onRun).toHaveBeenCalledWith("3_Work/Routine/scorecard/SKILL.md")
  })

  it("#1919: プレビューを開いたままプロジェクトが変わっても、前のプロジェクトの本文を書かない", async () => {
    // 候補のパスが同じなので key も同じ = プレビューのカードは再マウントされない。主体
    // （projectDir）の変化に追随できなければ、ここで /proj/b のファイルへ /proj/a の本文を書く。
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [candidate("scorecard")], misnamed: [] })
    readProjectFileMock.mockImplementation(async (dir: string) =>
      dir === "/proj/a" ? "# A の指示書" : "# B の指示書"
    )
    writeProjectFileMock.mockResolvedValue(undefined)

    function Harness() {
      const [, bump] = useState(0)
      return (
        <>
          <button
            onClick={() => {
              activeProjectRef.current = { name: "ProjB", path: "/proj/b" }
              bump((n) => n + 1)
            }}
          >
            プロジェクト切替
          </button>
          <RoutineFolderPicker onRun={noop} onCreate={noop} />
        </>
      )
    }
    render(<Harness />)

    fireEvent.click(await screen.findByRole("button", { name: "scorecard の SKILL.md を表示" }))
    expect(await screen.findByText("# A の指示書")).toBeTruthy()

    // Radix のモーダルは背後を aria-hidden にするので、ByRole ではなく ByText で拾う。
    fireEvent.click(screen.getByText("プロジェクト切替"))
    // 旧プロジェクトのプレビューは閉じ、新しい主体では目玉から開き直す。
    fireEvent.click(await screen.findByRole("button", { name: "scorecard の SKILL.md を表示" }))
    expect(await screen.findByText("# B の指示書")).toBeTruthy()

    fireEvent.click(await screen.findByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith(
        "/proj/b",
        "3_Work/Routine/scorecard/SKILL.md",
        "# B の指示書",
        { status: "ready", text: "# B の指示書" }
      )
    )
    expect(writeProjectFileMock).not.toHaveBeenCalledWith(
      "/proj/b",
      "3_Work/Routine/scorecard/SKILL.md",
      "# A の指示書",
      expect.anything()
    )
  })
})

describe("「指示書を作成する」の表示（#1703）", () => {
  it("実行できる指示書があれば作成導線を表示しない", async () => {
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("scorecard"), candidate("interview-summary")],
      misnamed: [],
    })
    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)
    await screen.findByRole("button", { name: "この指示書で実行" })
    expect(screen.queryByRole("button", { name: "指示書を作成する" })).toBeNull()
  })

  it("候補 0 件なら作成を選べる", async () => {
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [], misnamed: [] })
    const onCreate = vi.fn()

    render(<RoutineFolderPicker onRun={noop} onCreate={onCreate} />)

    await screen.findByText(/どんな指示書を作成したいか/)
    fireEvent.click(screen.getByRole("button", { name: "指示書を作成する" }))

    expect(onCreate).toHaveBeenCalledOnce()
  })
})

// <code> を含む文は要素に分かれるので、段落ごとの textContent で照合する。
const paragraph = (re: RegExp) => (_: string, el: Element | null) => el?.tagName === "P" && re.test(el.textContent ?? "")

describe("RoutineFolderPicker の英語表示の件数（#3236）", () => {
  afterEach(() => applyLanguage("ja"))

  it("指示書が 1 件のときは単数形、2 件のときは複数形で出る", async () => {
    applyLanguage("en")
    findRoutineCandidatesMock.mockResolvedValue({ candidates: [candidate("a")], misnamed: [misnamed("3_Work/Routine/b c/SKILL.md")] })
    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)
    expect(await screen.findByText(paragraph(/Found 1 routine SKILL.md file in the project/))).toBeTruthy()
    expect(screen.getByText(paragraph(/1 instruction file cannot be selected because its name .* as SKILL.md, to run it/))).toBeTruthy()
    cleanup()
    findRoutineCandidatesMock.mockResolvedValue({
      candidates: [candidate("a"), candidate("b")],
      misnamed: [misnamed("3_Work/Routine/b c/SKILL.md"), misnamed("3_Work/Routine/memo.md")],
    })
    render(<RoutineFolderPicker onRun={noop} onCreate={noop} />)
    expect(await screen.findByText(paragraph(/Found 2 routine SKILL.md files in the project/))).toBeTruthy()
    expect(screen.getByText(paragraph(/2 instruction files cannot be selected because their names .* as SKILL.md, to run it/))).toBeTruthy()
  })
})
