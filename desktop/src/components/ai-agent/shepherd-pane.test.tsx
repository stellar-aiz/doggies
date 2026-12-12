import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
// @vitest-environment jsdom
// #1121 回帰テスト。ShepherdPane を実レンダリングし、左レール議事録一覧で別項目を
// 選んだとき共通ダイアログの本文が追随して切り替わることを検証する。
// バグは MarkdownDoc の `useState(markdown)` が初回マウント時しか初期化されず、
// 永続インスタンスに markdown prop を差し替えても本文が最初の議事録に固定される点。
// 当初の修正は key={relPath}（+ #1382 の minutesRev）による remount だったが、#1919 で本文の
// 所有者を useProjectFile へ寄せ、**主体（projectDir + relPath）を所有者が持つ**形にした
// （remount は要らなくなり、書きかけの編集も読み直しで消えない）。ここでは MarkdownDoc /
// useProjectFile を実描画し（＝バグの本体を通し）、外部 I/O（listMinutes / listRecordings /
// readProjectFile / writeProjectFile）だけ差し替えて検証する。
import { afterEach, describe, expect, it, vi } from "vitest"
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"

vi.mock("@/components/layout", () => ({
  useActiveProject: () => ({ name: "ProjA", path: "/proj/a" }),
  // 取り込みビュー（#1294）が右ツリーの 📎 選択コンテキストを読むため。本テストでは選択なしで足りる。
  useSelectedPaths: () => ({ paths: [], toggle: vi.fn(), clear: vi.fn(), openTree: vi.fn() }),
}))

vi.mock("@/hooks/useSetupState", () => ({
  useSetupState: () => ({ states: { shepherd: { phase: "completed", assets: {} }, husky: { phase: "completed", assets: {} } }, consentGiven: true, giveConsent: vi.fn() }),
}))

// react-markdown の描画は本テストの関心外。素の div に落として本文文字列を観測する。
// MarkdownDoc 自体は実物を使う（バグの本体 = MarkdownDoc の内部 state なので mock しない）。
vi.mock("@/components/markdown-text", () => ({
  MarkdownText: ({ children }: { children?: string }) => <div>{children}</div>,
}))
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn(async () => {}), recordAppDiagnostic: vi.fn() }))

// ディスク上の議事録本文の代役。correct ターンがファイルを書き換えた状況を、この store を
// 差し替えることで再現する（#1382）。
const { listMinutesMock, listMinutesDirMock, listRecordingsMock, readProjectFileMock, writeProjectFileMock, minutesStore } = vi.hoisted(() => {
  const minutesStore: Record<string, string> = {
    "1_Communication/Minutes/20260101_alpha.md": "本文アルファ（1件目）",
    "1_Communication/Minutes/20260102_beta.md": "本文ベータ（2件目）",
  }
  const listMinutesMock = vi.fn(async () => [
    { name: "20260102_beta.md", relPath: "1_Communication/Minutes/20260102_beta.md" },
    { name: "20260101_alpha.md", relPath: "1_Communication/Minutes/20260101_alpha.md" },
  ])
  return {
    minutesStore,
    listMinutesMock,
    // 左の一覧（#3636）は Minutes 直下を listMinutesDir で読む。直下の議事録は listMinutesMock の結果を使う。
    listMinutesDirMock: vi.fn(async (_dir: string, rel: string) => ({
      folders: [] as string[],
      minutes: rel === "1_Communication/Minutes" ? await listMinutesMock() : [],
    })),
    listRecordingsMock: vi.fn(async () => []),
    readProjectFileMock: vi.fn(async (_dir: string, relPath: string) => {
      const text = minutesStore[relPath]
      if (text === undefined) throw new Error(`No such file: ${relPath}`)
      return text
    }),
    writeProjectFileMock: vi.fn(async () => {}),
  }
})

// 議事録メンテチャット（#1277）の 1 ターン。resolve のタイミングをテストが握る。
type CorrectReply = { sessionId: string; text: string; minutesChanged?: boolean | null; minutesPath?: string }

const { runShepherdCorrectMock, correctResolvers, correctCancelMock } = vi.hoisted(() => {
  const correctResolvers: Array<
    (r: { sessionId: string; text: string; minutesChanged?: boolean | null; minutesPath?: string }) => void
  > = []
  // 停止（kill）の観測点。#1999 の主眼は「画面遷移でここが呼ばれないこと」なので共有する。
  const correctCancelMock = vi.fn()
  return {
    correctResolvers,
    correctCancelMock,
    runShepherdCorrectMock: vi.fn(() => ({
      promise: new Promise<CorrectReply>((res) => correctResolvers.push(res)),
      cancel: correctCancelMock,
    })),
  }
})
vi.mock("@/lib/chat", () => ({ runShepherdCorrect: runShepherdCorrectMock }))
vi.mock("@/lib/shepherd", () => ({
  runShepherdListen: vi.fn(),
  runShepherdLead: vi.fn(),
  runRegenerateMinutes: vi.fn(),
  runIngest: vi.fn(),
  listRecordings: listRecordingsMock,
  // 開始前カードの言語トグルの既定（#1732）。lib の実定数と同値。
  DEFAULT_SHEPHERD_LANGUAGE: "ja",
}))
vi.mock("@/lib/project-files", async () => {
  const { withEditRead } = await import("@/test/project-file-mock")
  return withEditRead({
    listMinutes: listMinutesMock,
    listMinutesDir: listMinutesDirMock,
    readProjectFile: readProjectFileMock,
    writeProjectFile: writeProjectFileMock,
  })
})

import { ShepherdPane as PaneTestShepherdPane } from "@/components/ai-agent/shepherd-pane"
import { ListenSessionProvider } from "@/hooks/listen-session-provider"
import { MinutesJobProvider } from "@/hooks/minutes-job-provider"
import { MinutesJobContext } from "@/hooks/useMinutesJob"
import { PostMeetingExtrasProvider } from "@/hooks/post-meeting-extras-provider"
import { MinutesCorrectChatProvider } from "@/hooks/minutes-correct-chat-provider"

// jsdom は scrollIntoView 未実装。末尾追従（useChatSurface、#1416）が呼ぶので no-op に差し替える。
window.HTMLElement.prototype.scrollIntoView = vi.fn()

// リネーム（#1463）後のパス。afterEach で store から落として次のテストへ持ち越さない。
const RENAMED_REL = "1_Communication/Minutes/20260101_alpha_改題.md"

afterEach(() => {
  cleanup()
  window.localStorage.removeItem("doggies:shepherd-correct:sessions-v1")
  vi.clearAllMocks()
  correctResolvers.length = 0
  minutesStore["1_Communication/Minutes/20260101_alpha.md"] = "本文アルファ（1件目）"
  minutesStore["1_Communication/Minutes/20260102_beta.md"] = "本文ベータ（2件目）"
  delete minutesStore[RENAMED_REL]
})

describe("ShepherdPane（#1121 議事録プレビュー切替）", () => {
  it("生成直後はダイアログを自動表示せず、コックピットを保つ", async () => {
    render(
      <ListenSessionProvider>
        <MinutesJobContext.Provider value={{
          jobs: {},
          results: { "/proj/a": { minutes: { name: "20260102_beta.md", relPath: "1_Communication/Minutes/20260102_beta.md" }, version: 1, warnings: [] } },
          chats: {}, start: vi.fn(), cancel: vi.fn(), dismiss: vi.fn(),
        }}>
          <PostMeetingExtrasProvider><MinutesCorrectChatProvider>
            <ShepherdPane />
          </MinutesCorrectChatProvider></PostMeetingExtrasProvider>
        </MinutesJobContext.Provider>
      </ListenSessionProvider>
    )
    expect(await screen.findByRole("heading", { name: /情報収集AI.*シェパード/ })).toBeTruthy()
    expect(screen.queryByRole("dialog")).toBeNull()
    fireEvent.click(await rail().findByRole("button", { name: /20260102_beta\.md/ }))
    expect(await screen.findByText("本文ベータ（2件目）")).toBeTruthy()
    closeMinutesDialog()
    expect(screen.getByRole("heading", { name: /情報収集AI.*シェパード/ })).toBeTruthy()
  })

  it("#2275: 補助アクションを標準サイズのおすすめ操作一覧として表示する", async () => {
    render(
      <ListenSessionProvider>
        <MinutesJobProvider><PostMeetingExtrasProvider>
        <MinutesCorrectChatProvider>
          <ShepherdPane />
        </MinutesCorrectChatProvider>
        </PostMeetingExtrasProvider></MinutesJobProvider>
      </ListenSessionProvider>
    )

    expect(await screen.findByRole("heading", { name: "おすすめ操作" })).toBeTruthy()
    expect(screen.getByRole("heading", { name: /情報収集AI.*シェパード/ })).toBeTruthy()
    expect(screen.queryByText(/会議に陪席し、文字起こしと助言/)).toBeNull()
    const suggestions = screen.getByRole("list", { name: "おすすめ操作一覧" })
    expect(within(suggestions).getAllByRole("listitem")).toHaveLength(2)
    for (const name of ["次回会議の準備", "外部の記録から議事録を作成"]) {
      const button = within(suggestions).getByRole("button", { name })
      expect(button.className.split(/\s+/)).toContain("min-h-14")
      expect(button.querySelector(".text-sm")).toBeTruthy()
    }
  })

  it("AC-1/AC-2: 別の議事録を選ぶとプレビュー本文がその議事録に切り替わる", async () => {
    // #1212: 会議セッションは ListenSessionProvider が持つため、実 provider でラップする
    // （セッション無し = standby 描画がこのテストの前提状態）。
    render(
      <ListenSessionProvider>
        <MinutesJobProvider><PostMeetingExtrasProvider>
        <MinutesCorrectChatProvider>
          <ShepherdPane />
        </MinutesCorrectChatProvider>
        </PostMeetingExtrasProvider></MinutesJobProvider>
      </ListenSessionProvider>
    )

    // 左レールに 2 件の議事録が並ぶ
    const alpha = await rail().findByRole("button", { name: /20260101_alpha\.md/ })
    const beta = await rail().findByRole("button", { name: /20260102_beta\.md/ })

    // 1 件目（alpha）を選ぶ → 本文アルファが表示される
    fireEvent.click(alpha)
    expect(screen.getByRole("dialog")).toBeTruthy()
    expect(await screen.findByText("本文アルファ（1件目）")).toBeTruthy()

    // ダイアログを閉じて 2 件目（beta）を選ぶ。
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    fireEvent.click(beta)
    expect(await screen.findByText("本文ベータ（2件目）")).toBeTruthy()
    expect(screen.queryByText("本文アルファ（1件目）")).toBeNull()

    // 再び alpha に戻しても正しく追随する
    fireEvent.click(screen.getByRole("button", { name: "Close" }))
    fireEvent.click(alpha)
    expect(await screen.findByText("本文アルファ（1件目）")).toBeTruthy()
    expect(screen.queryByText("本文ベータ（2件目）")).toBeNull()
  })

  it("AC-10（#1731）: レールのスクロール領域が overflow-auto、その直下が min-w-max ラッパー", async () => {
    render(
      <ListenSessionProvider>
        <MinutesJobProvider><PostMeetingExtrasProvider>
        <MinutesCorrectChatProvider>
          <ShepherdPane />
        </MinutesCorrectChatProvider>
        </PostMeetingExtrasProvider></MinutesJobProvider>
      </ListenSessionProvider>
    )
    // シェパード議事録とハスキーセッションのレールで構造を揃える。
    // min-w-max が無いと行が親幅に潰れて truncate が発火し、横スクロールしても全文が出ない。
    const nav = await screen.findByRole("navigation", { name: "議事録・記録一覧" })
    expect(nav.className.split(/\s+/)).toContain("overflow-auto")
    expect((nav.firstElementChild as HTMLElement).className.split(/\s+/)).toContain("min-w-max")
  })
})

/**
 * 左レール（議事録・未議事録の一覧）に絞った query。素の screen.getByRole("button") だと
 * ダイアログ側にもファイル名が現れるため、レール由来であることを名前空間で保証する。
 */
function rail() {
  return within(screen.getByRole("navigation", { name: "議事録・記録一覧" }))
}

async function openAlpha() {
  render(
    <ListenSessionProvider>
      <MinutesJobProvider><PostMeetingExtrasProvider>
      <MinutesCorrectChatProvider>
        <ShepherdPane />
      </MinutesCorrectChatProvider>
      </PostMeetingExtrasProvider></MinutesJobProvider>
    </ListenSessionProvider>
  )
  fireEvent.click(await rail().findByRole("button", { name: /20260101_alpha\.md/ }))
  expect(await screen.findByText("本文アルファ（1件目）")).toBeTruthy()
}

function closeMinutesDialog() {
  fireEvent.click(screen.getByRole("button", { name: "Close" }))
}

async function reopenAlpha() {
  fireEvent.click(await rail().findByRole("button", { name: /20260101_alpha\.md/ }))
}

function sendCorrect(prompt: string) {
  fireEvent.change(screen.getByPlaceholderText("シェパードに議事録の修正を依頼… (Enter で送信)"), {
    target: { value: prompt },
  })
  fireEvent.click(screen.getByLabelText("送信"))
}

// #3106: 修正チャットは本文の下（footer）ではなく横の欄（aside）に置く。
it("議事録ダイアログの修正チャットは本文と並ぶ横の欄に入る", async () => {
  await openAlpha()
  const aside = (await screen.findByPlaceholderText("シェパードに議事録の修正を依頼… (Enter で送信)")).closest("aside")
  expect(aside?.id).toBe("md-preview-aside-shepherd-minutes")
  expect(aside?.textContent).not.toContain("本文アルファ（1件目）")
  expect(screen.getByRole("separator", { name: "本文と横の欄の境目" }).getAttribute("aria-controls")).toBe(aside?.id)
})

describe("ShepherdPane（#1382 correct 後のプレビュー反映）", () => {
  it("Escape stops the running correction once, keeps the dialog, then closes it after stopping", async () => {
    await openAlpha()
    sendCorrect("参加者を直して")
    await act(async () => {
      fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })
      fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })
    })
    expect(correctCancelMock).toHaveBeenCalledTimes(1)
    expect(screen.getByRole("dialog")).toBeTruthy()
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" })
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("書き換わったターンの後、プレビュー本文が更新後の内容に切り替わる", async () => {
    // 同じ relPath のまま内容だけ変わるケース。#1121 の key={relPath} では remount せず、
    // MarkdownDoc の useState(markdown) が初回の本文を握り続けるため反映されなかった。
    await openAlpha()
    sendCorrect("参加者を直して")
    minutesStore["1_Communication/Minutes/20260101_alpha.md"] = "本文アルファ（修正後）"
    await act(async () => {
      correctResolvers[0]({ sessionId: "s1", text: "更新しました", minutesChanged: true })
    })
    expect(await screen.findByText("本文アルファ（修正後）")).toBeTruthy()
    expect(screen.queryByText("本文アルファ（1件目）")).toBeNull()
  })

  it("書き換わっていないターンでは読み直しに行かない", async () => {
    await openAlpha()
    readProjectFileMock.mockClear()
    sendCorrect("ToDo は何件？")
    await act(async () => {
      correctResolvers[0]({ sessionId: "s1", text: "更新しました", minutesChanged: false })
    })
    // #1999: 本文の読み直しは会話の updatedVersion が上がったときだけ。changed=false では
    // 上がらないので、開いている本文はディスクへ取りに行かない。
    expect(readProjectFileMock).not.toHaveBeenCalled()
    expect(screen.getByText("ファイルの変更はありません（未反映）")).toBeTruthy()
  })

  it("走行中に別の議事録へ切り替えてもターンは中断されない（#1999）", async () => {
    await openAlpha()
    sendCorrect("ネクストラではなくNextraです")
    // 別の議事録を開く = 議事録メンテチャットのアンマウント。#1999 以前はここで犬が
    // SIGKILL され、「議事録を切り替えたため中断されました（未反映）」が出ていた。
    closeMinutesDialog()
    fireEvent.click(await rail().findByRole("button", { name: /20260102_beta\.md/ }))
    expect(await screen.findByText("本文ベータ（2件目）")).toBeTruthy()
    expect(correctCancelMock).not.toHaveBeenCalled()
    expect(screen.queryByText(/中断されました/)).toBeNull()

    // 畳んでいる間にターンが完了し、alpha へ戻ると会話と結果が復元される。
    minutesStore["1_Communication/Minutes/20260101_alpha.md"] = "本文アルファ（修正後）"
    await act(async () => {
      correctResolvers[0]({ sessionId: "s1", text: "直しました", minutesChanged: true })
    })
    closeMinutesDialog()
    await reopenAlpha()
    expect(await screen.findByText("ネクストラではなくNextraです")).toBeTruthy()
    expect(screen.getByText("議事録を更新しました")).toBeTruthy()
    expect(await screen.findByText("本文アルファ（修正後）")).toBeTruthy()
  })
})

it("Escape stops the visible Shepherd minutes generation", async () => {
  const cancel = vi.fn()
  render(
    <PaneLayoutProvider><ListenSessionProvider>
      <MinutesJobContext.Provider value={{
        jobs: { "/proj/a": { target: { kind: "import", filePath: "/proj/a/record.txt" }, status: "running", startedAt: 1, warnings: [] } },
        results: {}, chats: {}, start: vi.fn(), cancel, dismiss: vi.fn(),
      }}>
        <PostMeetingExtrasProvider><MinutesCorrectChatProvider>
          <PaneTestShepherdPane />
        </MinutesCorrectChatProvider></PostMeetingExtrasProvider>
      </MinutesJobContext.Provider>
    </ListenSessionProvider></PaneLayoutProvider>
  )
  fireEvent.click(await screen.findByRole("button", { name: "外部の記録から議事録を作成" }))
  expect(await screen.findByRole("button", { name: "停止" })).toBeTruthy()
  await act(async () => { fireEvent.keyDown(window, { key: "Escape" }); await Promise.resolve() })
  expect(cancel).toHaveBeenCalledOnce()
  expect(cancel).toHaveBeenCalledWith("/proj/a")
})

describe("ShepherdPane（#1463 リネーム後の追随）", () => {
  it("リネームされたターンの後、プレビュー・一覧・次ターンの対象が新しい名前に追随する", async () => {
    await openAlpha()
    // ディスク上ではリネーム済み（旧パスは消え、新パスに本文が在る）。
    minutesStore[RENAMED_REL] = "本文アルファ（改題後）"
    delete minutesStore["1_Communication/Minutes/20260101_alpha.md"]
    listMinutesMock.mockResolvedValueOnce([
      { name: "20260102_beta.md", relPath: "1_Communication/Minutes/20260102_beta.md" },
      { name: "20260101_alpha_改題.md", relPath: RENAMED_REL },
    ])

    sendCorrect("ファイル名を 20260101_alpha_改題.md にして")
    await act(async () => {
      correctResolvers[0]({
        sessionId: "s1",
        text: "更新しました",
        minutesChanged: true,
        minutesPath: RENAMED_REL,
      })
    })

    // 中央プレビューは新パスの本文を読み直す
    expect(await screen.findByText("本文アルファ（改題後）")).toBeTruthy()
    // 左レールも取り直され、新しいファイル名で並ぶ
    closeMinutesDialog()
    expect(await rail().findByRole("button", { name: /20260101_alpha_改題\.md/ })).toBeTruthy()
    // 会話は畳まれず（key=chatKey は不変）、次のターンは新パス + 同じ session へ送られる
    fireEvent.click(await rail().findByRole("button", { name: /20260101_alpha_改題\.md/ }))
    // 本文を読めるまでは修正を送れない（#3636）。
    expect(await screen.findByText("本文アルファ（改題後）")).toBeTruthy()
    sendCorrect("参加者に星野さんを足して")
    expect(runShepherdCorrectMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ minutesPath: RENAMED_REL, resumeSessionId: "s1" })
    )
    expect(screen.getByText("ファイル名を 20260101_alpha_改題.md にして")).toBeTruthy()
  })
})

/**
 * 中央プレビューの編集欄。議事録メンテチャットの入力欄も textbox なので、placeholder を
 * 持たない方（= MarkdownDoc の Textarea）を選ぶ。
 */
function docTextarea(): HTMLTextAreaElement {
  const found = screen.getAllByRole("textbox").find((el) => !el.getAttribute("placeholder"))
  if (!found) throw new Error("プレビューの編集欄が見つからない")
  return found as HTMLTextAreaElement
}

describe("ShepherdPane（#1919 議事録本文の所有）", () => {
  it("議事録を切り替えた後の保存は、切替後のファイルへ切替後の本文を書く", async () => {
    // #1918 の壊れ方（表示のコピーを握ったまま別ファイルへ保存する）が議事録プレビューでも
    // 起きないことを固定する。旧実装は key の remount で偶然守られていた。
    await openAlpha()

    // alpha の未保存編集は破棄確認を経て閉じ、beta へ切り替える。
    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.change(docTextarea(), { target: { value: "本文アルファ（編集途中）" } })
    closeMinutesDialog()
    fireEvent.click(screen.getByRole("button", { name: "破棄して閉じる" }))
    fireEvent.click(await rail().findByRole("button", { name: /20260102_beta\.md/ }))
    expect(await screen.findByText("本文ベータ（2件目）")).toBeTruthy()

    fireEvent.click(screen.getByRole("button", { name: "編集" }))
    fireEvent.click(screen.getByRole("button", { name: "保存" }))
    await waitFor(() =>
      expect(writeProjectFileMock).toHaveBeenCalledWith(
        "/proj/a",
        "1_Communication/Minutes/20260102_beta.md",
        "本文ベータ（2件目）",
        { status: "ready", text: "本文ベータ（2件目）" }
      )
    )
    expect(writeProjectFileMock).not.toHaveBeenCalledWith(
      "/proj/a",
      "1_Communication/Minutes/20260102_beta.md",
      "本文アルファ（編集途中）",
      expect.anything()
    )
  })

  it("correct の読み直しは書きかけの編集を消さない（remount をやめた効き目）", async () => {
    await openAlpha()
    sendCorrect("参加者を直して")
    fireEvent.click(await screen.findByRole("button", { name: "編集" }))
    fireEvent.change(docTextarea(), { target: { value: "手で書きかけの本文" } })
    minutesStore["1_Communication/Minutes/20260101_alpha.md"] = "本文アルファ（修正後）"
    await act(async () => {
      correctResolvers[0]({ sessionId: "s1", text: "更新しました", minutesChanged: true })
    })

    // ディスクの正本は読み直されるが、編集欄の書きかけは温存される（旧 minutesRev の
    // remount 方式ではここで消えていた）。
    expect(docTextarea().value).toBe("手で書きかけの本文")
  })
})

const ShepherdPane = (props: import("react").ComponentProps<typeof PaneTestShepherdPane>) => <PaneLayoutProvider><PaneTestShepherdPane {...props} /></PaneLayoutProvider>
