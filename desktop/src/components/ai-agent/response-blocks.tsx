import { renderUiMessage } from "@/lib/i18n"
import { type UiMessage } from "@/lib/ui-message"
import type { ReactNode } from "react"
import { MarkdownText } from "@/components/markdown-text"
import { LauncherFocusProvider } from "@/components/ai-agent/launcher-focus"
import { LauncherAttachmentsProvider } from "@/components/ai-agent/launcher-attachments"
import type { AttachmentControls } from "@/components/ai-agent/chat-attachment-controls"
import { TurnErrorNotice } from "@/components/ai-agent/turn-error-notice"
import { BasicLauncher } from "@/components/ai-agent/basic-launcher"
import { RoutineInstructionDoc } from "@/components/ai-agent/routine-instruction-doc"
import { FilesLauncher, type FilesSource } from "@/components/ai-agent/files-launcher"
import { composeBasicPrompt } from "@/components/ai-agent/basic-launcher"

// アシスタント応答の描画単位。プロンプトに応じて画面構成（描画）が変わるのを、
// 種別ごとの判別可能ユニオンで表す。
// 新しい応答ビューを足すときは、この union に 1 メンバー追加し、
// 下の BLOCK_REGISTRY に 1 行登録するだけでよい（描画側 = ai-agent-panel は触らない）。
// 成果物差分から導く分析カード 3 種は #1953 で廃止した（推測で他人の成果を自分の成果として
// 出す不具合が 14 件を超えたため）。成果物は返答文中のパスリンク（markdown-text）から開く。
// reply はスキルの応答本文。カードと併記して逆質問・補足説明を握り潰さない（#1173）。
export type ResponseBlock =
  | { type: "markdown"; text: string; uiMessage?: UiMessage }
  // doggies CLI ターン失敗時のエラー表示（#1744）。projectDir は RunLog
  // （`.doggies/logs/`）を開くボタンの相対パス組み立てに使う。
  | { type: "error-notice"; text: string; uiMessage?: UiMessage; projectDir: string }
  | { type: "basic-launcher"; title: string; prompt: string; question?: string; placeholder?: string; localizeCopy?: boolean }
  | { type: "files-launcher"; title: string; prompt: string; source: FilesSource; question?: string; placeholder?: string; localizeCopy?: boolean }
  // 「この指示書で実行」の後に、実行前に定義を見せるカード。作成の後にはカードを出さない（#3389）。
  | { type: "routine-instruction-doc"; path: string; request?: string }

// 送信の付帯オプション。extraPaths は応答ブロックが明示指定する添付パス。
// 右ツリーの選択パスと同じ添付機構（チップ表示 + `対象パス:` 列挙）に合流する。
export type SendOptions = { attachPaths?: boolean; extraPaths?: string[]; excludePaths?: string[] }

// 応答ビューが「次のアクション」を起こすための文脈。
// - onAction: 新しいプロンプトを送る（CLI ターンを起動する）。
// - onShow: プロンプトを送らず block だけを silent 描画する（ai-agent-panel の showBlock）。
//   「この指示書で実行」→ instruction-doc のように、実行前にインプット収集カードを挟む
//   用途に使う（#1139。CLI ターンは instruction-doc の「ルーチンを実行」まで送らない）。
//   silent-show を持たないパネル（別の犬のチャット等）は渡さないため任意。
// - fired: このブロックのアクションが既に 1 度起動されているか（#1416）。カードは不変の
//   記述子なので発火の事実を自分では持てない。ターン列を保持する側（ai-agent-panel）が
//   判定して渡し、カードは実行ボタンを「実行済み」に差し替えて二度押しを防ぐ。
export type BlockContext = {
  onAction: (prompt: string, block?: ResponseBlock, opts?: SendOptions) => void
  onShow?: (block: ResponseBlock, label: string) => void
  fired?: boolean
}

// 種別 → 描画コンポーネントのレジストリ。各 renderer は自分の block 型と共通の ctx を受け取る。
type BlockRenderers = {
  [K in ResponseBlock["type"]]: (block: Extract<ResponseBlock, { type: K }>, ctx: BlockContext) => ReactNode
}

const BLOCK_REGISTRY: BlockRenderers = {
  markdown: (block) => <MarkdownText>{block.uiMessage ? renderUiMessage(block.uiMessage) : block.text}</MarkdownText>,
  "error-notice": (block) => <TurnErrorNotice text={block.text} uiMessage={block.uiMessage} projectDir={block.projectDir} />,
  "files-launcher": (block, ctx) => <FilesLauncher
    title={block.title} source={block.source} question={block.question}
    placeholder={block.placeholder} localizeCopy={block.localizeCopy} fired={ctx.fired}
    onRoutineRun={(path, request) => ctx.onShow?.({ type: "routine-instruction-doc", path, request }, "この指示書で実行")}
    // 作成は通常のターンとして送り、完了後も応答本文をそのまま描く。作成したルーチンは完了報告の
    // 「保存先」から開き、実行は新しい会話の「ルーチン業務の実行」から選ぶ（#3389）。
    onRoutineCreate={(request) => ctx.onAction(composeBasicPrompt("/make-routine", request))}
    onPluginSubmit={(request, selected) => ctx.onAction(composeBasicPrompt(block.prompt, request), undefined,
      selected ? { extraPaths: [selected] } : undefined)}
  />,
  // ランチャー送信も素のプロンプト送信。対象ファイルは attachPaths=true（既定）で `対象パス:` に
  // 同梱され、husky chat がスキルの決定論起動（#1003）で解釈する。
  "basic-launcher": (block, ctx) => (
    <BasicLauncher
      title={block.title}
      prompt={block.prompt}
      question={block.question}
      placeholder={block.placeholder}
      localizeCopy={block.localizeCopy}
      fired={ctx.fired}
      onSubmit={(prompt) => ctx.onAction(prompt)}
    />
  ),
  "routine-instruction-doc": (block, ctx) => (
    <RoutineInstructionDoc
      path={block.path}
      request={block.request}
      // インプット収集後の実行。/run-routine {指示書パス} を決定論起動し（#1003 のスラッシュ経路）、
      // 選んだ議事録は extraPaths として添付する（右ツリー選択は sendText 側で自動合流）。
      // 完了後は専用のカードを出さず、応答本文をそのまま描く。今回の report.md は完了報告の末尾の
      // パスのリンクから開く（#1953・#3381）。添付があれば「参考インプット」注記を付す（#1139）。
      onExecute={(instructionPath, extraPaths) => {
        const note =
          extraPaths.length > 0
            ? "\n\n参考インプット: 対象パスに添付したファイル（議事録・データ）を踏まえてルーチンを実行してください"
            : ""
        ctx.onAction(
          `/run-routine ${instructionPath}${block.request?.trim() ? `\n追加依頼: ${block.request.trim()}` : ""}${note}`,
          undefined,
          { extraPaths, excludePaths: [instructionPath] }
        )
      }}
    />
  ),
}

// 種別ごとの宣言（レジストリと同じマップド型で並べる）。カードを 1 つ足したら、描画
// （BLOCK_REGISTRY）と同時にここも埋めないと型検査が落ちる。
//
// 自由入力欄を隠す理由は「どのスキルか」ではなく「**いま出ているカードが入力を占有しているか**」
// なので、判定はスキル側（agents.ts の Suggestion）ではなくカードの種別ごとにここへ集める。
// スキルが増えても判定は増えず、記入漏れはコンパイルが落として教える（#1925）。
export type BlockTraits = {
  // 表示中は自由入力欄を隠す。必要事項の入力をこのカードが引き受けるため。
  ownsInput?: boolean
  // アクティブなランチャーとして開かれたら、自分の最初の入力・選択項目へフォーカスする。
  // 対象と「待つべきか」はカード側が useLauncherFocus で宣言する。
  autoFocus?: boolean
}

type BlockTraitsMap = {
  [K in ResponseBlock["type"]]: BlockTraits
}

const BLOCK_TRAITS: BlockTraitsMap = {
  markdown: {},
  "error-notice": {},
  "basic-launcher": { ownsInput: true, autoFocus: true },
  "files-launcher": { ownsInput: true, autoFocus: true },
  "routine-instruction-doc": { ownsInput: true, autoFocus: true },
}

/** このカードは表示中に自由入力欄を占有するか（プリセットの入口 = ai-agent-panel が見る）。 */
// eslint-disable-next-line react-refresh/only-export-components
export function blockOwnsInput(block: ResponseBlock): boolean {
  return !!BLOCK_TRAITS[block.type].ownsInput
}

// レジストリによる描画。種別ごとの分岐を描画側（ai-agent-panel）に持たせない。
// （TS はマップドキャストの相関を追えないため registry 参照時に 1 度だけキャストする）
export function ResponseBlockView({ block, onAction, onShow, fired, launcherActive = false, attachments }: {
  block: ResponseBlock
  // このカードが「いま入力を待っているアクティブなランチャー」か（#1925）。局面の判定は
  // パネル（composer-policy の isPreparingLaunch）が持ち、ここは種別の宣言と突き合わせるだけ。
  launcherActive?: boolean
  attachments?: AttachmentControls
} & BlockContext) {
  const render = BLOCK_REGISTRY[block.type] as (b: ResponseBlock, ctx: BlockContext) => ReactNode
  return (
    <LauncherAttachmentsProvider value={launcherActive ? attachments : undefined}>
      <LauncherFocusProvider active={launcherActive && !!BLOCK_TRAITS[block.type].autoFocus}>
        {render(block, { onAction, onShow, fired })}
      </LauncherFocusProvider>
    </LauncherAttachmentsProvider>
  )
}
