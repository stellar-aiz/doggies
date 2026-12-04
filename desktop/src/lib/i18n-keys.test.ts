// 画面が `uiT(…)`（= `translate`）に渡す固定文言が、すべて辞書のキーであることを検査する（#2579）。
//
// 辞書に無い語は、英語表示でも i18next がキー（日本語）をそのまま返し、`translate` の
// 翻訳漏れログ（ja にあって en に無いキーだけを記録する）にも出ない。辞書どうしの一致テスト
// （i18n.test.ts）も、両方に無い語は検知できない。そのため画面側のソースを読んで検査する。
//
// 検査の限界（意図的）: 変数・関数呼び出し経由で渡す文言（`uiT(statusBadge.label)` 等）は
// 静的には決まらないので対象外。それらは画面ごとの描画テストで英語になることを確かめる。
// `uiMessage(…)` は `UiMessageKey` 型で既に辞書キーに縛られているので対象外。
import ts from "typescript"
import { describe, expect, it } from "vitest"
import ja from "@/locales/ja.json"

// architecture-contract.test.ts と同じく Vite の glob import で読む（node:fs を足さない）。
const RAW = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>

type Finding = { file: string; line: number; text: string }

/** `uiT(…)` / `translate(…)` の第一引数から、表示されうる固定文言を集める。 */
function collect(file: string, source: string): { keys: Finding[]; templates: Finding[] } {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, file.endsWith(".tsx") ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  const keys: Finding[] = []
  const templates: Finding[] = []
  const at = (node: ts.Node) => sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1

  // 三項演算子は表示される側の枝だけを辿る（条件式の 'active' 等は翻訳キーではない）。
  const visitArg = (node: ts.Expression): void => {
    if (ts.isParenthesizedExpression(node)) return visitArg(node.expression)
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      // 空文字は「表示しない」の既定値（`?.hint ?? ""` 等）。キーではない。
      if (node.text) keys.push({ file, line: at(node), text: node.text })
    } else if (ts.isTemplateExpression(node)) {
      templates.push({ file, line: at(node), text: node.getText(sf) })
    } else if (ts.isConditionalExpression(node)) {
      visitArg(node.whenTrue)
      visitArg(node.whenFalse)
    } else if (ts.isBinaryExpression(node) && [ts.SyntaxKind.QuestionQuestionToken, ts.SyntaxKind.BarBarToken].includes(node.operatorToken.kind)) {
      visitArg(node.left)
      visitArg(node.right)
    }
  }
  const walk = (node: ts.Node): void => {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && ["uiT", "translate"].includes(node.expression.text) && node.arguments[0]) {
      visitArg(node.arguments[0])
    }
    ts.forEachChild(node, walk)
  }
  walk(sf)
  return { keys, templates }
}

function scan() {
  const keys: Finding[] = []
  const templates: Finding[] = []
  for (const [path, source] of Object.entries(RAW)) {
    if (/\.test\.tsx?$/.test(path) || path.endsWith("/i18n.ts")) continue
    const found = collect(path.replace(/^\.\.\//, ""), source)
    keys.push(...found.keys)
    templates.push(...found.templates)
  }
  return { keys, templates }
}

const format = (findings: Finding[]) => findings.map(f => `${f.file}:${f.line} ${f.text}`)

describe("UI 文言の辞書登録（#2579）", () => {
  it("uiT に渡す固定文言はすべて辞書のキーである", () => {
    const { keys } = scan()
    expect(keys.length).toBeGreaterThan(100)
    expect(format(keys.filter(k => !Object.hasOwn(ja, k.text)))).toEqual([])
  })

  it("uiT にテンプレートリテラルを渡さない（補間は {{name}} つきのキーで行う）", () => {
    expect(format(scan().templates)).toEqual([])
  })

  it("検査器は三項演算子の表示側の枝と、枝の中のテンプレートリテラルを拾う", () => {
    const source = "uiT(state === 'active' ? '入力あり' : failed ? `${name}の認識に失敗` : 'OFF')"
    const found = collect("probe.tsx", source)
    expect(found.keys.map(k => k.text)).toEqual(["入力あり", "OFF"])
    expect(found.templates.map(t => t.text)).toEqual(["`${name}の認識に失敗`"])
  })
})

// 会話画面と共通部品の表示文言に、`uiT` を通らない日本語が直書きされていないことを検査する（#2771）。
//
// 見るのは「画面に出る位置」だけ: JSX の本文、JSX 本文の `{…}` の中の文字列（三項演算子・`&&`・`??` の枝）、
// 表示用の属性（aria-label / title / placeholder / alt）。英語表示で日本語が残るのはこの 3 か所に直書きしたとき。
// 限界（意図的）: 変数・props 経由で渡す文言（`removeLabel="…"` や `title: "…"` のデータ）は静的には
// 決まらないので対象外で、受け側が `uiT` を通す。LLM に送る文面やログも表示ではないので見ない。
const CHAT_SCREENS = [
  "components/ai-agent-panel.tsx",
  "components/ai-agent/doberman-pane.tsx",
  "components/ai-agent/doberman-free-up-dialog.tsx",
  "components/ai-agent/minutes-correct-chat.tsx",
  "components/ai-agent/shepherd-live-chat.tsx",
  "components/ai-agent/chat-composer.tsx",
  "components/ai-agent/chat-turn.tsx",
  "components/ai-agent/status-note.tsx",
  "components/ai-agent/agent-heading.tsx",
  "components/ai-agent/chat-list.tsx",
  "components/ai-agent/doc-note.tsx",
  "components/ai-agent/notice.tsx",
  "components/ai-agent/launcher-frame.tsx",
  "components/ai-agent/launcher-question.tsx",
  "components/ai-agent/basic-launcher.tsx",
  "components/ai-agent/project-file-doc.tsx",
  "components/ai-agent/routine-instruction-doc.tsx",
]
const DISPLAY_ATTRS = new Set(["aria-label", "title", "placeholder", "alt"])
const JAPANESE = /[぀-ヿ㐀-鿿]/

/** JSX の表示位置にある、`uiT` を通っていない日本語の固定文言を集める。 */
function collectHardcodedJapanese(file: string, source: string): Finding[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const found: Finding[] = []
  const at = (node: ts.Node) => sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
  const add = (node: ts.Node, text: string) => found.push({ file, line: at(node), text: text.trim() })

  // 表示される側の枝だけを辿る。`uiT(…)` などの呼び出しは辿らない（通っている印）。
  const shown = (node: ts.Expression): void => {
    if (ts.isParenthesizedExpression(node)) return shown(node.expression)
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      if (JAPANESE.test(node.text)) add(node, node.text)
    } else if (ts.isTemplateExpression(node)) {
      const spans = [node.head.text, ...node.templateSpans.map(s => s.literal.text)]
      if (spans.some(t => JAPANESE.test(t))) add(node, node.getText(sf))
    } else if (ts.isConditionalExpression(node)) {
      shown(node.whenTrue)
      shown(node.whenFalse)
    } else if (ts.isBinaryExpression(node) && [ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(node.operatorToken.kind)) {
      shown(node.left)
      shown(node.right)
    }
  }
  const walk = (node: ts.Node): void => {
    if (ts.isJsxText(node) && JAPANESE.test(node.text)) add(node, node.text)
    if (ts.isJsxExpression(node) && node.expression && (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))) shown(node.expression)
    if (ts.isJsxAttribute(node) && DISPLAY_ATTRS.has(node.name.getText(sf)) && node.initializer) {
      if (ts.isStringLiteral(node.initializer)) {
        if (JAPANESE.test(node.initializer.text)) add(node.initializer, node.initializer.text)
      } else if (ts.isJsxExpression(node.initializer) && node.initializer.expression) {
        shown(node.initializer.expression)
      }
    }
    ts.forEachChild(node, walk)
  }
  walk(sf)
  return found
}

describe("会話画面の日本語直書き（#2771）", () => {
  it("会話画面と共通部品の表示位置に、uiT を通らない日本語が無い", () => {
    const targets = CHAT_SCREENS.map(path => [path, RAW[`../${path}`]] as const)
    expect(targets.filter(([, source]) => source === undefined).map(([path]) => path)).toEqual([])
    const found = targets.flatMap(([path, source]) => collectHardcodedJapanese(path, source))
    expect(format(found)).toEqual([])
  })

  it("検査器は JSX 本文・表示属性・三項演算子の枝・テンプレートの日本語を拾い、uiT 経由は拾わない", () => {
    const source = [
      "const a = <p title=\"タイトル\" aria-label={uiT('ラベル')} className=\"日本語クラス\">本文{ok ? '保存済み' : uiT('保存中')}{`失敗: ${e}`}{x === '完了' && <b>{uiT('完了')}</b>}</p>",
    ].join("\n")
    expect(collectHardcodedJapanese("probe.tsx", source).map(f => f.text)).toEqual(["タイトル", "本文", "保存済み", "`失敗: ${e}`"])
  })
})
