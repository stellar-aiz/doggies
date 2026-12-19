// CLAUDE.md「desktop（Tauri アプリ）> 層責務」が定める契約を機械的に検査する（#1485）。
//
// これらの契約は文章としては以前から書かれていたが、破っても何も検出しなかったため
// 3 回破られた（shepherd 外部取り込み #1294 / shepherd 再議事録化 #1105 / 資料作成の犬の 4 verb
// #1193）。文章で守らせるのをやめ、ここを正本にする。CLAUDE.md は本ファイルを指すだけにする。
//
// 検査する不変条件:
//   1. 犬を起動する component は稼働を provider へ publish する（CLAUDE.md「稼働状態の単一観測点」）
//   2. スクロールは useChatSurface だけが持つ（同「スクロールの単一契約」）
//   3. lib は components を import しない（同 依存方向）
//   4. 畳んだセットアップ状態を能力ゲートに使わない（#1573）
//   5. 長時間実行の寿命は provider が持つ（component の effect cleanup で犬を止めない。#1655）
//
// 検査の限界（意図的）: 1 はファイル単位なので「そのペインが一切 publish していない」は
// 捕まえるが、「一部の run だけ publish していない」は捕まえない。実際に起きた 3 件は
// すべて前者なのでこの粒度で足りる。run 単位まで見たいなら静的検査ではなくペインごとの
// 振る舞いテスト（shepherd-pane.agent-runs.test.tsx が実例）を書く。
import { describe, expect, it } from "vitest"
import commandManifest from "../src-tauri/build.rs?raw"
import capabilitySource from "../src-tauri/capabilities/default.json?raw"
import tauriCommands from "../src-tauri/src/lib.rs?raw"

// ソースは Vite の glob import で読む。`node:fs` を使うと desktop の tsconfig
// （`types: ["vite/client"]`）へ `@types/node` を足す必要が出て新規依存になるため、
// Vite ネイティブの手段で読んで依存ゼロを保つ。キーは `./components/…` 形式。
const RAW = import.meta.glob("./**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>

// lib のファイルと、それが invoke するコマンドを持つ Rust のモジュール。フォルダの中身を開く
// コマンド（#3184）も、登録漏れで runtime に "not allowed" で拒まれないよう同じく検査する。
it.each([
  ["./lib/project-files.ts", "fsread"],
  ["./lib/reveal.ts", "open_folder"],
  // 会話の起動・停止・削除の名前は Rust と食い違うと会話が動かなくなる（#3461）。
  ["./lib/husky-jobs.ts", "conversation_jobs"],
  ["./lib/doberman-jobs.ts", "conversation_jobs"],
])("%s commands are registered and permitted in Tauri", (file, module) => {
  const capabilities = JSON.parse(capabilitySource) as { permissions: string[] }
  const source = RAW[file]
  const names = [...source.matchAll(/invoke\(['"]([a-z_]+)['"]/g)].map((match) => match[1])
  expect(names.length, `${file} invokes no command`).toBeGreaterThan(0)
  for (const name of names) {
    expect(commandManifest, `${name} missing from build manifest`).toContain(`"${name}"`)
    expect(tauriCommands, `${name} missing from command handler`).toContain(`${module}::${name}`)
    expect(capabilities.permissions, `${name} missing from capability`).toContain(`allow-${name.replaceAll("_", "-")}`)
  }
})

/** src 配下の .ts / .tsx（テストファイルを除く）を src 相対パスで列挙する。 */
function sourceFiles(subdir = ""): string[] {
  const prefix = subdir ? `${subdir}/` : ""
  return Object.keys(RAW)
    .map((key) => key.replace(/^\.\//, ""))
    .filter((path) => !/\.test\.tsx?$/.test(path) && path.startsWith(prefix))
    .sort()
}

/**
 * 行コメント・ブロックコメントを落とす。契約違反の「言及」（コメント中の
 * `scrollIntoView` 等）を違反と誤認しないために、判定は必ずこの結果に対して行う。
 */
function stripComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1")
}

/** src 相対パスのソース本文（コメント除去済み）。未知のパスは undefined を返す。 */
function body(path: string): string | undefined {
  const raw = RAW[`./${path}`]
  return raw === undefined ? undefined : stripComments(raw)
}

/** 免除エントリ以外で使う。存在しないパスは呼び出し側の bug なので落とす。 */
function bodyOf(path: string): string {
  const text = body(path)
  if (text === undefined) throw new Error(`source not found: ${path}`)
  return text
}

// --- 1. 犬を起動する component は稼働を publish する -------------------------

/**
 * lib/ が公開する犬プロセス起動ヘルパーの分類。
 *
 * SPAWN = キャンセル / 停止ハンドルを返す（＝走り続ける＝稼働として publish する対象）。
 * ONE_SHOT = Promise<T> を返して即完結する（publish 対象ではない）。
 *
 * 戻り値の型名が不揃い（ChatRun=cancel / ListenRun=stop+kill）なので
 * 型解決による自動分類はせず、一覧を手で持って「網羅性」だけを機械で強制する。
 * lib に新しい run* が生えたら、どちらかに分類するまで下の網羅性テストが落ちる。
 */
const SPAWN_HELPERS = [
  "runDobermanAutoPatrol", // { cancel }（自動整備。未整備が無くなるまで LLM で整備する。寿命は DobermanChatProvider。#3489）
  "runIngest",
  "runPostMeetingExtras",
  "runRegenerateMinutes",
  "runShepherdCorrect",
  "runShepherdLead",
  "runShepherdListen",
  "runShepherdSetup",
  "runSetupFromPack",
]

const ONE_SHOT_HELPERS = [
  "runActivationImport", // Promise<ActivationStatus>（利用の許諾のファイルを読み込んで確かめ直す。fat だけ。LLM 不使用）
  "runActivationStatus", // Promise<ActivationStatus>（利用の許諾を確かめる。fat だけ。LLM 不使用）
  "runDobermanGroomApply", // Promise<DobermanGroomReport>（選んだ候補だけを消す。LLM 不使用。#3209）
  "runDobermanGroomPlan", // Promise<DobermanGroomPlan>（容量を減らせる候補を調べる。LLM 不使用。#3209）
  "runDobermanContextStatus", // Promise<DobermanContextStatus>（doberman context-proposal --status: 整備欄を資料を数えずに読む。LLM 不使用。#237）
  "runDobermanMaintenanceInitApply", // Promise<DobermanMaintenanceInitReport>（無い対象にだけ標準の整理ルールを置く。LLM 不使用。#9）
  "runDobermanMaintenanceInitPlan", // Promise<DobermanMaintenanceInitReport>（置く予定の対象と標準の内容を調べる。LLM 不使用。#9）
  "runDobermanRebuildIndexes", // Promise<DobermanIndexRebuild[]>（doberman patrol --index: 索引だけを作り直す。LLM 不使用。Issue #329・Issue #335）
  "runDobermanListChats", // Promise<DobermanHistory>（保存済み会話の一覧。本文なし。LLM 不使用。#2633・#183）
  "runDobermanChatTurns", // Promise<DobermanSavedTurn[]>（1 会話の保存済み本文。LLM 不使用。#183）
  "runDobermanPatrolDue", // Promise<{ due, reason }>（自動整備の時期か。台帳と設定だけを読む。LLM 不使用。#3489）
  "runDobermanPatrolStopped", // Promise<boolean>（止めた自動整備を利用者の停止として台帳に残す。LLM 不使用。#3489）
  "runProjectMemory", // Promise<ProjectMemoryResult>（共有メモリの 1 操作。LLM 不使用。#3079）
  "runRosterImport", // Promise<RosterImport>（名簿から team.md を作る・一覧を読む。LLM 不使用。#3621）
]

/**
 * publish 義務の免除。**理由と Issue 参照を必須**にして、沈黙による漏れを構造的に潰す。
 * 直したのにエントリが残る「腐敗」も下のテストが検出する（もう違反していなければ落ちる）。
 */
const PUBLISH_EXEMPTIONS: { file: string; reason: string }[] = []

/**
 * 犬の起動を持つのは component だけではない。listen（#1212）と ToDo 取込み（#1084）は
 * 実行そのものを hooks/ の provider が持ち、provider が live 集合へ導出する経路なので
 * publish 義務の対象外（CLAUDE.md の「供給元は導出 / 登録の 2 種類」の導出側）。
 * したがって検査対象は components/ に限る。
 */
const PUBLISH_SCOPE = "components"

/** そのソースが犬プロセス起動ヘルパーを使っているか。 */
const startsADog = (text: string) => SPAWN_HELPERS.some((h) => new RegExp(`\\b${h}\\b`).test(text))

describe("稼働状態の単一観測点（CLAUDE.md 層責務 / #1395・#1400）", () => {
  it("lib の run* ヘルパーはすべて SPAWN / ONE_SHOT に分類されている", () => {
    const declared = new Set([...SPAWN_HELPERS, ...ONE_SHOT_HELPERS])
    const found = new Set<string>()
    for (const path of sourceFiles("lib")) {
      for (const m of bodyOf(path).matchAll(/^export (?:async )?function (run[A-Z]\w*)/gm)) {
        found.add(m[1])
      }
    }

    // 未分類（lib に生えたが一覧に無い）と、幽霊（一覧にあるが lib から消えた）の両方を潰す。
    expect([...found].filter((name) => !declared.has(name)).sort()).toEqual([])
    expect([...declared].filter((name) => !found.has(name)).sort()).toEqual([])
    // 二重分類も許さない。
    expect(SPAWN_HELPERS.filter((name) => ONE_SHOT_HELPERS.includes(name))).toEqual([])
  })

  it("犬を起動する component は useRegisterAgentRuns で稼働を publish する", () => {
    const exempt = new Set(PUBLISH_EXEMPTIONS.map((e) => e.file))
    const offenders = sourceFiles(PUBLISH_SCOPE)
      .filter((path) => !exempt.has(path))
      .filter((path) => {
        const text = bodyOf(path)
        return startsADog(text) && !text.includes("useRegisterAgentRuns")
      })

    expect(offenders).toEqual([])
  })

  it("publish 免除エントリは理由と Issue 参照を持つ", () => {
    for (const { file, reason } of PUBLISH_EXEMPTIONS) {
      expect(reason, `${file} の免除理由が空`).not.toBe("")
      expect(reason, `${file} の免除理由に Issue 参照が無い`).toMatch(/#\d+/)
    }
  })

  it("publish 免除エントリは腐らない（解消済みなら削除を促して落ちる）", () => {
    for (const { file } of PUBLISH_EXEMPTIONS) {
      const text = body(file)
      // 存在しない = リネーム / 削除に追従できていない。免除だけが生き残るのを防ぐ。
      expect(text, `${file} が存在しない。PUBLISH_EXEMPTIONS を更新すること`).toBeDefined()
      expect(
        startsADog(text!),
        `${file} はもう犬を起動していない。PUBLISH_EXEMPTIONS から削除すること`
      ).toBe(true)
      expect(
        text!.includes("useRegisterAgentRuns"),
        `${file} は既に publish している。PUBLISH_EXEMPTIONS から削除すること`
      ).toBe(false)
    }
  })
})

// --- 2. スクロールの単一契約 ------------------------------------------------

describe("スクロールの単一契約（CLAUDE.md 層責務 / #1416）", () => {
  it("scrollIntoView / scrollTop の直書きは useChatSurface だけ", () => {
    const owner = "hooks/use-chat-surface.ts"
    const offenders = sourceFiles()
      .filter((path) => path !== owner)
      .filter((path) => /\bscrollIntoView\s*\(|\bscrollTop\s*=[^=]/.test(bodyOf(path)))

    expect(offenders).toEqual([])
  })
})

// --- 3. 依存方向 ------------------------------------------------------------

describe("依存方向（CLAUDE.md 層責務）", () => {
  it("lib は components を import しない", () => {
    // `from "@/components/…"` だけでなく副作用 import（`import "@/components/…"`）と
    // 動的 import も拾う（`from` の有無で漏らさない）。
    const importsComponents = /(?:from|import)\s*\(?\s*["']@\/components/
    const offenders = sourceFiles("lib").filter((path) => importsComponents.test(bodyOf(path)))

    expect(offenders).toEqual([])
  })
})

// --- 4. 畳んだセットアップ状態を能力ゲートに使わない -------------------------

/**
 * セットアップは犬ごとに独立プロセスで走る（#1573）。全実行を 1 つに畳んだ phase は
 * 「進捗をまとめて見せる」ためだけのもので、能力ゲート（起動ボタンの活性など）に使うと
 * **犬 A のアセット失敗が犬 B の起動を止める**（#2946 より前の実例: Node.js が無い端末で husky の
 * pptxgenjs 取得が失敗し、shepherd の listen が永久に開始不可になった）。
 *
 * ゲートは `useSetupState().states.<dog>` を見る。context には畳んだ値を置かないので
 * 型でも防げているが、`combineSetupStates` を各所で呼べば同じ穴を再現できるため、
 * 呼び出し元を進捗表示 1 箇所に固定する。
 */
const SETUP_FOLD_CALLERS = ["components/setup-progress-indicator.tsx"]

describe("セットアップ状態の畳み込み（#1573）", () => {
  it("combineSetupStates を呼ぶのは進捗表示だけ", () => {
    // 宣言（lib/setup.ts の `export function combineSetupStates(`）は呼び出しではない。
    const callsFold = /(?<!function\s)\bcombineSetupStates\s*\(/
    const callers = sourceFiles().filter((path) => callsFold.test(bodyOf(path)))

    expect(callers).toEqual(SETUP_FOLD_CALLERS)
  })
})

// --- 5. 長時間実行の寿命は provider が持つ ----------------------------------

/**
 * 犬プロセスを component のローカル state / ref で抱え、**effect の cleanup から止める**形を禁じる
 * （#1655）。依存配列が変われば cleanup は走るので、`[projectPath]` のような依存を 1 つ足しただけで
 * 「プロジェクトを切り替えたら実行中の犬が無言で死ぬ」になる。実際 #1105 / #1294 の 2 経路が
 * これで死に、#1480 が publish を足した後も「終了」と表示されるだけで議事録は生まれなかった。
 *
 * 正しい形は listen（#1212）/ ToDo 取込み（#1084）/ 議事録化（#1655）と同じく、実行そのものを
 * hooks/ の provider が projectDir 単位で持ち、停止は明示操作だけにすること。
 *
 * 検査は「犬を起動する component（SPAWN_HELPERS 利用）」に限る。hooks/ の provider は寿命の
 * 持ち主なので対象外、犬を起動しない component の `cancelAnimationFrame` 等も巻き込まない。
 */
//
// #1999 で最後の免除（議事録メンテ chat）が解消し、この配列は空になった。#1382 は
// 「畳むが中断を親へ通知する」で妥協していたが、その前提（痕跡は必ず残る）が成立して
// いなかった — 通知の描画位置が議事録ビューの内側にあったため、← 戻る・録音を開く・
// 会議開始で中断すると通知はどこにも出なかった。**免除を足したくなったら、まず
// 「中断の痕跡が本当に残るか」を実機で確かめること。**
const LIFETIME_EXEMPTIONS: { file: string; reason: string }[] = []

/**
 * `return () => …`（＝ effect cleanup の形）の本体を列挙する。ブロック本体は対応する `}` まで、
 * 式本体は行末までを本体とみなす。cleanup は必ず引数を取らないので 0 引数の矢印関数だけを見る。
 */
function cleanupBodies(text: string): string[] {
  const out: string[] = []
  for (const m of text.matchAll(/return\s*\(\s*\)\s*=>\s*/g)) {
    const start = m.index + m[0].length
    if (text[start] !== "{") {
      const eol = text.indexOf("\n", start)
      out.push(text.slice(start, eol === -1 ? text.length : eol))
      continue
    }
    let depth = 1
    let i = start + 1
    for (; i < text.length && depth > 0; i++) {
      if (text[i] === "{") depth++
      else if (text[i] === "}") depth--
    }
    out.push(text.slice(start + 1, i - 1))
  }
  return out
}

/**
 * 停止を意味する呼び出しを含むか。callee の名前で判定するので `run.cancel()` /
 * `handle?.kill()` / `cancelRef.current()` のいずれも拾い、呼び出しでない `cancelled = true`
 * （cleanup の定番）は拾わない。
 */
function stopsAProcess(cleanupBody: string): boolean {
  for (const m of cleanupBody.matchAll(/(?:^|[^\w.$])((?:[\w$]+\??\.)*[\w$]+)\s*\(/g)) {
    if (/cancel|kill/i.test(m[1])) return true
  }
  return false
}

/** そのソースが effect cleanup から犬プロセスを止めているか。 */
const killsInCleanup = (text: string) => startsADog(text) && cleanupBodies(text).some(stopsAProcess)

describe("長時間実行の寿命は provider が持つ（CLAUDE.md 層責務 / #1655）", () => {
  it("犬を起動する component は effect の cleanup で犬を止めない", () => {
    const exempt = new Set(LIFETIME_EXEMPTIONS.map((e) => e.file))
    const offenders = sourceFiles(PUBLISH_SCOPE)
      .filter((path) => !exempt.has(path))
      .filter((path) => killsInCleanup(bodyOf(path)))

    expect(offenders).toEqual([])
  })

  it("寿命免除エントリは理由と Issue 参照を持つ", () => {
    for (const { file, reason } of LIFETIME_EXEMPTIONS) {
      expect(reason, `${file} の免除理由が空`).not.toBe("")
      expect(reason, `${file} の免除理由に Issue 参照が無い`).toMatch(/#\d+/)
    }
  })

  it("寿命免除エントリは腐らない（解消済みなら削除を促して落ちる）", () => {
    for (const { file } of LIFETIME_EXEMPTIONS) {
      const text = body(file)
      expect(text, `${file} が存在しない。LIFETIME_EXEMPTIONS を更新すること`).toBeDefined()
      expect(
        killsInCleanup(text!),
        `${file} はもう cleanup で犬を止めていない。LIFETIME_EXEMPTIONS から削除すること`
      ).toBe(true)
    }
  })
})

// --- 6. Keychain は設定 window だけが状態表示を要求する -----------------------

describe("Keychain 状態の遅延取得（#2181）", () => {
  it("main renderer は SecretsProvider を mount せず、settings renderer だけが mount する", () => {
    expect(bodyOf("App.tsx")).not.toContain("SecretsProvider")
    expect(bodyOf("SettingsApp.tsx")).toContain("SecretsProvider")
  })

  it("raw get_secret IPCをrendererへ公開しない", () => {
    const offenders = sourceFiles().filter((path) => bodyOf(path).includes("get_secret"))
    expect(offenders).toEqual([])
  })
})

// --- 7. 編集できる .md の本文は useProjectFile が所有する ---------------------

/**
 * 1 枚の .md の本文が「ディスク / 呼び出し側の読み込みコピー / カードの編集コピー」の
 * 3 箇所にあり、誰が正本かを決めている場所が無かった（#1918）。10 個の呼び出し側が
 * それぞれ「読む → 保持する → 書き戻す」を手書きし、ズレ対策も key・条件マウント・
 * applySaved 等 5 通りに分岐した結果、文脈のメンテが 6 通り目（無対策）になって
 * 「保存が巻き戻る」「別プロジェクトの charter を上書きする」を出した。
 *
 * 所有者を useProjectFile 1 つに寄せ、components/ 側には
 *   (a) writeProjectFile を直接呼ばない
 *   (b) 移行用 shim（useLocalDoc / LocalMarkdownDoc）を使わない
 * を課す。(b) は「このコンポーネントがファイル本文の写しを持っている」の直接の signal、
 * (a) は MarkdownDoc を経由しない書き込み（shepherd-pane の旧 saveListenMinutes 等）まで拾う。
 *
 * #1919 で 9 件の免除エントリすべてを移送し、リストは空になった。**空であることが到達点**
 * なので、以後に足された呼び出し側は免除を書く前にここで落ちる。
 *
 * readProjectFile は読み取り専用表示（minutes-attach.tsx 等）にも使われるので対象にしない。
 */
const DOC_OWNER_EXEMPTIONS: { file: string; reason: string }[] = []

/** そのソースがファイル本文の写しを持っているか（直接書き込み or 移行 shim の利用）。 */
const ownsDocBody = (text: string) => /\bwriteProjectFile\s*\(|\b(?:useLocalDoc|LocalMarkdownDoc)\b/.test(text)

describe("編集できる .md の本文は useProjectFile が所有する（#1918）", () => {
  it("components は writeProjectFile を直接呼ばず、移行 shim も使わない", () => {
    const exempt = new Set(DOC_OWNER_EXEMPTIONS.map((e) => e.file))
    const offenders = sourceFiles("components")
      .filter((path) => !exempt.has(path))
      .filter((path) => ownsDocBody(bodyOf(path)))

    expect(offenders).toEqual([])
  })

  it("移行 shim（useLocalDoc / LocalMarkdownDoc）はもう存在しない（#1919）", () => {
    // 免除が 0 件になった時点で shim の利用者も 0 件。ファイルごと消えていることを固定して、
    // 「shim を復活させて免除リストへ 1 行足す」戻り道を塞ぐ。
    expect(body("hooks/use-local-doc.ts")).toBeUndefined()
    expect(body("components/ai-agent/local-markdown-doc.tsx")).toBeUndefined()
  })

  it("本文所有の免除エントリは理由と Issue 参照を持つ", () => {
    for (const { file, reason } of DOC_OWNER_EXEMPTIONS) {
      expect(reason, `${file} の免除理由が空`).not.toBe("")
      expect(reason, `${file} の免除理由に Issue 参照が無い`).toMatch(/#\d+/)
    }
  })

  it("本文所有の免除エントリは腐らない（解消済みなら削除を促して落ちる）", () => {
    for (const { file } of DOC_OWNER_EXEMPTIONS) {
      const text = body(file)
      expect(text, `${file} が存在しない。DOC_OWNER_EXEMPTIONS を更新すること`).toBeDefined()
      expect(
        ownsDocBody(text!),
        `${file} はもう本文の写しを持っていない。DOC_OWNER_EXEMPTIONS から削除すること`
      ).toBe(true)
    }
  })
})

// --- 7. 実行中の犬を抱えるサブツリーはレジストリの読み込み状態で差し替えない -----

/**
 * 中央 AI ペイン（AiAgentPanel）は実行中ターンの UI 状態をローカルに持つため、これを含む
 * サブツリーを unmount すると、走っているハスキーのターンが画面から消える。
 *
 * #2121 でプロセスの所有はアプリプロセスの registry（Rust `husky_jobs`）へ移ったので、
 * **孤児化と「停止できない」はもう起きない**（同じプロジェクトを開き直せば会話行・進捗・
 * 停止アイコンが戻る）。それでも不変則は残す: unmount のたびに会話が消えて復元し直される
 * のは体験として壊れているし、復元は「同じプロジェクトを開いている」ことが前提なので、
 * 別プロジェクトへ飛ばされると走っている犬が画面から消えたままになる。
 *
 * App.tsx は #1395 からこれを「Layout + 中央 AI ペインは常設」とコメントで約束していたが、
 * #1892（#1865）が同じ component へ `if (isLoading) return <spinner/>` を足したことで破れ、
 * レジストリを書き換える操作（新規作成 / インポート / 削除 / ★トグル / relink）のたびに
 * AppShell ごと unmount されるようになった（#1967 / #1941 / #1922 が別々の顔で報告した同じ穴）。
 *
 * 約束をコメントから機械検査へ移す。読み込み状態を見てよいのは専用のゲート component
 * （components/registry-boot-gate.tsx）だけで、**AiAgentPanel を描画するファイルからは
 * レジストリの読み込み状態が見えない**ことを不変則にする。App.tsx が見てよいのは
 * initialLoaded（起動時に一度だけ false → true へ動き、以後戻らない）に限る。
 *
 * 検査の限界（意図的）: 「読み込み状態を見ない」までしか見ない。unmount を引き起こす他の
 * 分岐（別の provider の state 等）は捕まえないので、寿命そのものは App.test.tsx の
 * 「AppShell の寿命はレジストリ操作から独立」が振る舞いで固定する。
 */
const REGISTRY_LOADING_STATE = /\b(?:isLoading|error)\b/

/** そのソースが中央 AI ペインを描画しているか。 */
const rendersAiAgentPanel = (text: string) => /<AiAgentPanel\b/.test(text)

describe("実行中の犬を抱えるサブツリーはレジストリの読み込み状態で差し替えない（#1395 / #1967）", () => {
  it("AiAgentPanel を描画するファイルはレジストリの isLoading / error を参照しない", () => {
    const offenders = sourceFiles()
      .filter((path) => rendersAiAgentPanel(bodyOf(path)))
      .filter((path) => REGISTRY_LOADING_STATE.test(bodyOf(path)))

    expect(offenders).toEqual([])
  })

  it("起動ゲートは専用 component に隔離されている", () => {
    // 「読み込み状態を見る分岐」の置き場が無くなると、AppRoutes へ書き戻す圧力が生まれる。
    // 受け皿が存在し続けることを固定する。
    expect(body("components/registry-boot-gate.tsx")).toBeDefined()
    expect(rendersAiAgentPanel(bodyOf("components/registry-boot-gate.tsx"))).toBe(false)
  })
})

// --- 8. プリセット局面の判定と書き換えは 1 箇所ずつ ---------------------------

/**
 * おすすめ操作（プリセット）由来のターンの局面は、記録の書き方が入口ごとに分かれ、解除
 * （自由入力欄を戻す判断）が 4 箇所へ散っていた（#1925 / PR #1964 レビュー）。終了経路を
 * 足す人が 1 箇所書き忘れると **自由入力欄が二度と出ない会話** が生まれ、しかも画面は
 * それらしく動くので気づけない。
 *
 * 書き換えは遷移表（launch-state）だけ、局面の解釈は純関数（composer-policy）だけ、という
 * 2 つの単一点を機械で固定する。JSX へ時相の式が戻ってきたらここで落ちる。
 */
describe("プリセット局面の単一の判定点（#1925）", () => {
  it("launch の書き換えは launch-state の遷移表だけが行う", () => {
    const owner = "components/ai-agent/launch-state.ts"
    // 書き込み（`launch: …`）だけを見る。型宣言は `launch?: Launch` なので拾わない。
    const offenders = sourceFiles().filter((path) => path !== owner && /\blaunch:\s/.test(bodyOf(path)))

    expect(offenders).toEqual([])
  })

  it("局面（launch.phase）を直接読むのは composer-policy と launch-state だけ", () => {
    // 他所（例: セットアップの phase）と混同しないよう、launch 経由の参照だけを見る。
    const readsPhase = /\blaunch\??\.phase\b/
    const owners = ["components/ai-agent/composer-policy.ts", "components/ai-agent/launch-state.ts"]
    const offenders = sourceFiles().filter((path) => !owners.includes(path) && readsPhase.test(bodyOf(path)))

    expect(offenders).toEqual([])
  })
})

// --- 6. 表示言語は描画境界で解決する ----------------------------------------
describe("表示と実行状態の境界（#2419）", () => {
  it("状態 provider は翻訳エンジン・表示 component を実行時 import しない", () => {
    const forbidden = /(?:from|import)\s*\(?\s*["'](?:@\/lib\/i18n|i18next|react-i18next|@\/components\/)/
    const providers = [...sourceFiles("hooks").filter((path) => /-provider\.tsx$/.test(path)), "AppProviders.tsx"]
    const offenders = providers
      .filter((path) => {
        // 型参照は実行時依存ではない（犬定義の union を複製しない）。
        const source = bodyOf(path).replace(/^import\s+type\b[^\n]*/gm, "")
          .replace(/^import\s*\{([^}]+)\}[^\n]*/gm, (line, names: string) =>
            names.split(",").filter((name) => name.trim()).every((name) => name.trim().startsWith("type ")) ? "" : line)
        return forbidden.test(source)
      })
    expect(offenders).toEqual([])
  })

  it("メッセージの保持と組立てには React・翻訳エンジン・host の初期化が要らない", () => {
    for (const path of ["lib/ui-message.ts", "lib/turn-error.ts"]) {
      const imports = [...bodyOf(path).matchAll(/^import(?!\s+type\b)[^\n]*from\s*["']([^"']+)["']/gm)]
      // turn-error は純粋な descriptor の組立てだけを使える。
      expect(imports.map((match) => match[1]).filter((name) => name !== "@/lib/ui-message"), path).toEqual([])
    }
  })
})

// Four pane callers share a display owner; execution and semantic scrolling stay separate.
describe('Pane layout ownership (#2519)', () => {
  it('all four pane shells and scroll regions delegate to common components', () => {
    // 会話一覧のペインは ChatList（#2771）が持つので、ハスキーとドーベルマンはそれ経由で共通部品に委ねる。
    for (const path of ['components/ui/sidebar.tsx', 'components/project-tree.tsx', 'components/ai-agent/chat-list.tsx', 'components/ai-agent/shepherd-pane.tsx']) {
      const source = bodyOf(path)
      expect(source, path).toContain('PaneFrame')
      expect(source, path).toContain('PaneViewport')
      expect(source, path).toContain('PaneToggle')
    }
    for (const path of ['components/ui/sidebar.tsx', 'components/project-tree.tsx', 'components/ai-agent-panel.tsx', 'components/ai-agent/shepherd-pane.tsx']) {
      const source = bodyOf(path)
      expect(source, path).not.toMatch(/\bw-(?:56|72)\b|SIDEBAR_WIDTH\s*=|\b(?:treeOpen|chatListOpen|railOpen)\s*,\s*set\w+\]\s*=\s*useState/)
      expect(source, path).not.toContain('document.cookie')
    }
  })
  // Issue #354: what a closed pane keeps is declared once per pane and only PaneFrame acts on it, so callers
  // always render their pane and never branch on open/closed to keep the strip.
  it('closed-pane content lifetime is declared in the pane definition and applied only by PaneFrame', () => {
    expect(sourceFiles().filter(path => bodyOf(path).includes('whileClosed')).sort()).toEqual(['components/ui/pane.tsx', 'lib/pane-layout.ts'])
    for (const path of ['components/layout.tsx', 'components/ai-agent-panel.tsx', 'components/ai-agent/doberman-pane.tsx', 'components/ai-agent/shepherd-pane.tsx']) {
      expect(bodyOf(path), path).not.toMatch(/\b(?:treeOpen|chatListOpen|railOpen)\s*(?:&&|\?)|opened\[['"](?:project-tree|session-list|minutes-list)['"]\]\s*(?:&&|\?)/)
    }
  })
  it('pane pointers, persistence and measurement have one owner each', () => {
    const owners = {
      'setPointerCapture(': 'components/ui/pane-resize-handle.tsx',
      'localStorage.setItem(PANE_STORAGE_KEY': 'hooks/pane-layout-provider.tsx',
      'localStorage.getItem(PANE_STORAGE_KEY': 'hooks/pane-layout-provider.tsx',
      'new ResizeObserver(measure)': 'hooks/pane-layout-provider.tsx',
      'data-pane-viewport=': 'components/ui/pane.tsx',
      'initial: 256, min: 160': 'lib/pane-layout.ts',
    }
    for (const [token, owner] of Object.entries(owners)) {
      expect(sourceFiles().filter(path => bodyOf(path).includes(token)), token).toEqual([owner])
    }
    expect(bodyOf('App.tsx')).toContain('<PaneLayoutProvider>')
    expect(bodyOf('hooks/pane-layout-provider.tsx')).not.toMatch(/useListenSession|useWorkspaceFocus|useChatSurface/)
  })
})

// --- OS 通知の単一入口（#2546） ------------------------------------------------
//
// 作業終了の OS 通知は Rust 側の 4 コマンド（notification_status / notification_enable /
// notification_send / notification_withdraw）だけが OS に触れる。renderer はその report を表示・保存するだけで、
// 通知プラグインも Notification API も使わない。#2542 の事故（補助機能の ObjC 例外で
// プロセスごと終了）を、穴の数を 1 モジュールに固定することで再発させない。
describe("OS 通知の単一入口（#2546）", () => {
  it("通知プラグインと Web Notification API を使うファイルは無い", () => {
    for (const path of sourceFiles()) {
      const source = bodyOf(path)
      expect(source, path).not.toContain("@tauri-apps/plugin-notification")
      expect(source, path).not.toMatch(/new\s+Notification\s*\(|window\.Notification\b/)
    }
  })
  it("通知コマンドの invoke は useCompletionNotifications だけが行う", () => {
    const callers = sourceFiles().filter(path => /invoke(?:<[^>]*>)?\(\s*["']notification_/.test(bodyOf(path)))
    expect(callers).toEqual(["hooks/useCompletionNotifications.ts"])
    const owner = bodyOf("hooks/useCompletionNotifications.ts")
    for (const command of ["notification_status", "notification_enable", "notification_send", "notification_withdraw"]) {
      expect(owner, command).toContain(`"${command}"`)
    }
    expect(owner).not.toMatch(/invoke(?:<[^>]*>)?\(\s*["']notification_(?!status|enable|send|withdraw)/)
  })
})

describe("Doberman owns its chat transport (#2702)", () => {
  it("has no single-turn adapter or cross-dog chat import", () => {
    expect(bodyOf('lib/chat.ts')).not.toContain('runDobermanReframe')
    for (const path of ['lib/doberman-jobs.ts', 'hooks/doberman-chat-provider.tsx', 'components/ai-agent/doberman-pane.tsx', 'components/ai-agent/doberman-sniff-section.tsx']) {
      expect(bodyOf(path)).not.toMatch(/husky-jobs|runChatCommand|spawnDoggies|resumeSessionId/)
    }
  })
})

describe("plugin の入口は plugin を知らない（#2716）", () => {
  // plugin が `actions` に宣言した入口を組む側（lib/plugins.ts・lib/tools.ts・plugin-actions-section.tsx）は、
  // 宣言の形と core の口だけを知る。plugin 名・道具名を直書きしたら、その plugin のための欄になり、
  // core が開発（plugin の中身）を知ることになる（#2421 意思決定 9・13・21。CTO 2026-10-23）。
  const FILES = ["lib/plugins.ts", "lib/tools.ts", "components/plugin-actions-section.tsx"]
  // `"<plugin>:<tool>"` の形のリテラル（例: "softwaredev:repo-add"）。テンプレート文字列で組む `${plugin}:${run}` は
  // 変数なので当たらない。
  const SPEC_LITERAL = /["'`][a-z][a-z0-9_]*:[A-Za-z0-9][A-Za-z0-9_-]*["'`]/

  it("plugin 名・道具名のリテラルを持たない（AC-7）", () => {
    for (const file of FILES) {
      const body = bodyOf(file)
      expect(body, `${file} に <plugin>:<tool> のリテラルがある`).not.toMatch(SPEC_LITERAL)
      for (const word of ["softwaredev", "duediligence", "repo-add", "pr-create", "issue-create"]) {
        expect(body, `${file} に plugin 固有の語 ${word} がある`).not.toContain(word)
      }
    }
  })
})


describe("会話画面の共通部品（#2771）", () => {
  // 共通部品は犬名・provider・犬固有 hook を知らない。画面ごとに使う部品を明示し、画面側へ自前の複製を戻させない。
  const SHARED_PARTS = [
    "components/ai-agent/chat-composer.tsx",
    "components/ai-agent/composer-draft.ts",
    "components/ai-agent/chat-turn.tsx",
    "components/ai-agent/status-note.tsx",
    "components/ai-agent/agent-heading.tsx",
    "components/ai-agent/agent-tab.tsx",
    "components/ai-agent/chat-list.tsx",
    "components/ai-agent/doc-note.tsx",
    "components/ai-agent/notice.tsx",
    "components/ai-agent/launcher-frame.tsx",
    "components/ai-agent/launcher-question.tsx",
    "components/ai-agent/context-meter.tsx",
  ]
  // 画面 → その画面が使う共通部品。部品を載せ替えた PR ごとに 1 行ずつ足す。
  const SCREEN_PARTS: Record<string, { part: string; component: string }[]> = {
    // 打鍵で長い履歴を描き直さないよう、下書きを購読する入力欄を使う（#166）。
    "components/ai-agent-panel.tsx": [
      { part: "chat-composer", component: "DraftChatComposer" },
      { part: "context-meter", component: "ContextMeter" },
      { part: "chat-turn", component: "UserBubble" },
      { part: "chat-turn", component: "ReplyFrame" },
      { part: "status-note", component: "StatusNote" },
      { part: "status-note", component: "PreflightNote" },
      { part: "agent-heading", component: "AgentHeading" },
      { part: "agent-heading", component: "SuggestionSection" },
      { part: "agent-tab", component: "AgentTab" },
      { part: "chat-list", component: "ChatList" },
      { part: "chat-list", component: "ChatRow" },
    ],
    "components/ai-agent/doberman-pane.tsx": [
      { part: "chat-composer", component: "ChatComposer" },
      { part: "chat-turn", component: "UserBubble" },
      { part: "chat-turn", component: "ReplyFrame" },
      { part: "status-note", component: "StatusNote" },
      { part: "status-note", component: "ChangeNote" },
      { part: "status-note", component: "PreflightNote" },
      { part: "agent-heading", component: "AgentHeading" },
      { part: "agent-heading", component: "SuggestionSection" },
      { part: "chat-list", component: "ChatList" },
      { part: "chat-list", component: "ChatRow" },
    ],
    "components/ai-agent/minutes-correct-chat.tsx": [
      { part: "chat-composer", component: "ChatComposer" },
      { part: "chat-turn", component: "UserBubble" },
      { part: "chat-turn", component: "ReplyFrame" },
      { part: "status-note", component: "StatusNote" },
      { part: "status-note", component: "ChangeNote" },
    ],
    // 会議中チャットは吹き出しを使わない（小窓のログ形式。役割の差）。状態行の書式だけ共通。
    "components/ai-agent/shepherd-live-chat.tsx": [
      { part: "chat-composer", component: "ChatComposer" },
      { part: "status-note", component: "StatusNote" },
    ],
    // 容量を減らすダイアログの読み込み中・候補なし・注意とエラー（#3209）。
    "components/ai-agent/doberman-free-up-dialog.tsx": [
      { part: "doc-note", component: "LoadingNote" },
      { part: "doc-note", component: "EmptyNote" },
      { part: "notice", component: "Notice" },
    ],
    // 整備の欄の停止・失敗の表示（#3208）。
    "components/ai-agent/doberman-sniff-section.tsx": [
      { part: "status-note", component: "StatusNote" },
    ],
    "components/ai-agent/routine-instruction-doc.tsx": [
      { part: "doc-note", component: "LoadingNote" },
      { part: "doc-note", component: "EmptyNote" },
    ],
    "components/ai-agent/shepherd-pane.tsx": [
      { part: "notice", component: "Notice" },
    ],
    "components/ai-agent/routine-folder-picker.tsx": [
      { part: "notice", component: "Notice" },
    ],
    "components/setup-progress-indicator.tsx": [
      { part: "notice", component: "Notice" },
    ],
    "components/ai-agent/basic-launcher.tsx": [
      { part: "launcher-frame", component: "LauncherFrame" },
      { part: "launcher-inputs", component: "LauncherInputs" },
    ],
    "components/ai-agent/files-launcher.tsx": [
      { part: "launcher-frame", component: "LauncherFrame" },
      { part: "launcher-inputs", component: "LauncherInputs" },
    ],
    "components/ai-agent/launcher-inputs.tsx": [
      { part: "launcher-question", component: "LauncherQuestion" },
    ],
  }

  it("画面は決めた共通部品を import し、JSX で使う", () => {
    for (const [file, parts] of Object.entries(SCREEN_PARTS)) {
      const text = bodyOf(file)
      for (const { part, component } of parts) {
        expect(text, `${file} が ${part} から ${component} を import していない`).toMatch(
          new RegExp(`import\\s*\\{[^}]*\\b${component}\\b[^}]*\\}\\s*from\\s*["']@/components/ai-agent/${part}["']`)
        )
        expect(text, `${file} が <${component} を使っていない`).toContain(`<${component}`)
      }
    }
  })

  it("Plugin の宣言は共通ランチャーだけに渡し、ランチャーは Plugin の内部を知らない", () => {
    expect(bodyOf("components/ai-agent/plugin-suggestion-groups.tsx")).toContain('type: "basic-launcher"')
    expect(bodyOf("components/ai-agent/plugin-suggestion-groups.tsx")).toContain('type: "files-launcher"')
    expect(bodyOf("components/ai-agent/response-blocks.tsx")).toContain('"basic-launcher": (block, ctx)')
    expect(bodyOf("components/ai-agent/response-blocks.tsx")).toContain('"files-launcher": (block, ctx)')
    expect(bodyOf("components/ai-agent/basic-launcher.tsx")).not.toMatch(/from ["']@\/lib\/plugins["']/)
    expect(bodyOf("components/ai-agent/files-launcher.tsx")).not.toMatch(/from ["']@\/lib\/plugins["']/)
  })

  it("入力欄の枠と吹き出しの角は rounded-lg（10px）、送信・停止ボタンは標準の角（丸にしない）（#2781）", () => {
    const composer = bodyOf("components/ai-agent/chat-composer.tsx")
    const turn = bodyOf("components/ai-agent/chat-turn.tsx")
    expect(composer).toMatch(/flex w-full flex-col rounded-lg border/)
    expect(turn).toMatch(/max-w-full rounded-lg bg-muted/)
    expect(composer).not.toMatch(/rounded-(?:full|2xl)/)
    expect(turn).not.toMatch(/rounded-(?:full|2xl)/)
  })

  it("会話の幅は画面が持つ。ハスキーとドーベルマンは入力欄を max-w-3xl の枠に入れ、共通部品は幅を持たない（#2781）", () => {
    for (const [file, composer] of [["components/ai-agent-panel.tsx", "DraftChatComposer"], ["components/ai-agent/doberman-pane.tsx", "ChatComposer"]]) {
      expect(bodyOf(file), `${file} の入力欄が max-w-3xl の枠に入っていない`).toMatch(new RegExp(`max-w-3xl[^>]*>\\s*(?:<ChatAttachmentDropZone[^>]*>\\s*)?<${composer}\\b`))
    }
    for (const file of SHARED_PARTS) {
      expect(bodyOf(file), `${file} が幅（max-w-*）を持っている`).not.toMatch(/max-w-(?!full\b|\[)/)
    }
  })

  it("文書ビューアは読み込み中・空の枠を手書きしない（#2783）", () => {
    for (const file of Object.keys(SCREEN_PARTS).filter((f) => /-doc\.tsx$/.test(f))) {
      expect(bodyOf(file), `${file} に枠の手書きがある。LoadingNote / EmptyNote を使う`).not.toMatch(/rounded-2xl border border-border px-4 py-3/)
    }
  })

  it("警告・エラーは赤字だけで出し、枠・背景を画面に手書きしない（#2783・#3642）", () => {
    const files = [
      "components/ai-agent/shepherd-pane.tsx", "components/ai-agent/routine-folder-picker.tsx", "components/setup-progress-indicator.tsx",
      "components/ai-agent/doberman-free-up-dialog.tsx", "components/ai-agent/project-memory-section.tsx",
      "components/roster-import-dialog.tsx", "components/file-preview-dialog.tsx",
    ]
    for (const file of files) {
      const text = bodyOf(file)
      expect(text, `${file} に枠付き通知の手書きがある。Notice を使う`).not.toMatch(/<(?:p|div)\b[^>]*className="[^"]*\b(?:border|bg)-(?:amber|destructive)/)
      expect(text, `${file} に橙色・固定色の警告文がある。赤字（text-destructive）にする`).not.toMatch(/<(?:p|div|span)\b[^>]*className="[^"]*\btext-(?:amber|red)-/)
    }
  })

  it("ランチャーは見出し帯と送信欄を LauncherFrame に任せ、手書きしない（#2783）", () => {
    for (const file of Object.keys(SCREEN_PARTS).filter((f) => /-launcher\.tsx$/.test(f))) {
      const text = bodyOf(file)
      expect(text, `${file} に見出し帯の手書きがある`).not.toMatch(/border-b border-border px-4 py-2\.5/)
      expect(text, `${file} に送信ボタンの手書きがある`).not.toMatch(/<Button\b|送信済み/)
      expect(text, `${file} に赤い小文字の理由がある。reason に渡す`).not.toMatch(/text-xs text-destructive/)
    }
  })

  it("ランチャーは質問の印と入力欄を LauncherQuestion に任せ、手書きしない（#2783）", () => {
    for (const file of Object.keys(SCREEN_PARTS).filter((f) => /-launcher\.tsx$/.test(f))) {
      const text = bodyOf(file)
      expect(text, `${file} に必須・任意の印の手書きがある。mark に渡す`).not.toMatch(/text-destructive|（必須）|（任意）/)
      expect(text, `${file} に入力欄の手書きがある。LauncherTextarea を使う`).not.toMatch(/<Textarea\b|rows=\{/)
    }
  })

  it("Enter と IME の判定は ChatComposer だけが持つ", () => {
    const owner = "components/ai-agent/chat-composer.tsx"
    const holders = sourceFiles("components").filter((path) => /IME_ENTER_GUARD_MS|isComposing|onCompositionEnd/.test(bodyOf(path)))
    expect(holders).toEqual([owner])
  })

  it("変更通知（ChangeNote）の複製を画面に持たない", () => {
    const holders = sourceFiles("components").filter((path) => /function\s+(?:Minutes)?ChangeNote\b/.test(bodyOf(path)))
    expect(holders).toEqual(["components/ai-agent/status-note.tsx"])
  })

  // 翻訳の再描画用 hook（useUiTranslation）は犬に依らないので許す。
  it("共通部品は犬名・provider・犬固有 hook を import しない", () => {
    for (const file of SHARED_PARTS) {
      const sources = [...bodyOf(file).matchAll(/from\s*["']([^"']+)["']/g)].map((m) => m[1])
      for (const source of sources) {
        expect(source, `${file} が ${source} を import している`).not.toMatch(/husky|doberman|shepherd|minutes|provider|^@\/hooks\/(?!useUiTranslation$)/i)
      }
    }
  })
})

// Root geometry and scroll boundaries are display responsibilities (#2834).
describe('Window and scroll ownership (#2834)', () => {
  it('only WindowFrame owns viewport height; routes and Settings use it', () => {
    const owners = sourceFiles().filter(path => /\bh-(?:screen|[sdl]vh)\b/.test(bodyOf(path)))
    // Portals own viewport positioning, not normal panes. The sheet comes from Radix.
    expect(owners).toEqual(['components/ui/window-frame.tsx'])
    for (const path of ['App.tsx', 'SettingsApp.tsx']) expect(bodyOf(path), path).toContain('<WindowFrame')
  })
  it('desktop panes do not use fixed containers, placeholder gaps or titlebar offsets', () => {
    const sidebar = bodyOf('components/ui/sidebar.tsx')
    expect(sidebar).not.toMatch(/\bfixed\b|sidebar-gap|\bh-svh\b|--titlebar-height/)
    expect(bodyOf('components/app-sidebar.tsx')).not.toContain('--titlebar-height')
    expect(sidebar).toContain('<ScrollViewport axis="x"')
  })
  it('screen scroll DOMs delegate geometry to ScrollViewport, preserving chat ownership', () => {
    for (const path of ['components/ai-agent-panel.tsx', 'components/ai-agent/doberman-pane.tsx',
      'components/ai-agent/shepherd-pane.tsx', 'components/ai-agent/shepherd-live-chat.tsx',
      'components/ai-agent/minutes-correct-chat.tsx', 'pages/WelcomePage.tsx',
      'components/registry-boot-gate.tsx', 'SettingsApp.tsx']) {
      expect(bodyOf(path), path).toContain('<ScrollViewport')
      // Local pre/table/input and dialog viewers may scroll; normal body divs may not.
      expect(bodyOf(path), path).not.toMatch(/<div[^>]*className="[^"]*overflow-y-auto/)
    }
    expect(bodyOf('components/ui/pane.tsx')).not.toMatch(/useChatSurface|beginTurn|scrollTop\s*=/)
    expect(bodyOf('components/ui/window-frame.tsx')).not.toMatch(/usePaneLayout|useChatSurface/)
  })
})
