import { createContext, useContext } from "react"
import type { AgentKind, WorkspaceAgentKind } from "@/components/ai-agent/agents"
import type { AgentRunTarget } from "@/hooks/useAgentRuns"

// 「いまどのプロジェクトのどの犬を見ているか」の単一のソース（#1395）。
//
// 以前は選択中プロジェクトが Layout のローカル state、選択中の犬タブが AiAgentPanel の
// ローカル state に分かれており、左ペインから「該当プロジェクトの該当の犬」へ 1 クリックで
// 遷移する導線が書けなかった（タブを外部から設定する手段が無かった）。両方をここに集約し、
// focus() の 1 アクションで同時に決められるようにする。
//
// 遷移は必ずイベントハンドラから行い、effect 経由の setState
// （react-hooks/set-state-in-effect）を新たに持ち込まない。

/** 選択中の犬タブの既定（情報収集AI = シェパード。全プロジェクト種別で常駐する）。 */
export const DEFAULT_AGENT: WorkspaceAgentKind = "meeting"

/**
 * 「この作業先を開いてほしい」という一回性のナビゲーション要求（#1400, #2820）。
 *
 * 選択中のスレッドや議事録は各ペインに残し、外から特定の作業先を指す意図だけをここに置く。
 * 適用済みかは nonce で判別し、消費側は同じ要求を 1 回だけ反映する。
 */
export type FocusRequest = {
  projectPath: string
  agent: AgentKind
  target: AgentRunTarget
  /** 要求ごとに単調増加する識別子。消費側が適用済みの値と比較する。 */
  nonce: number
}

export type WorkspaceFocusContextType = {
  /** 選択中プロジェクトの絶対パス。ProjectEntry への解決は Layout が projects から純粋導出する。 */
  projectPath: string | null
  /** 選択中の犬タブ（ユーザー選択の生値。常駐外の犬に落ちた場合の導出は AiAgentPanel が行う）。 */
  agent: WorkspaceAgentKind
  /** One-shot request for the dog that owns the target view. */
  focusRequest: FocusRequest | null
  /** プロジェクトだけを切り替える（犬タブは維持する。#1191）。 */
  selectProject: (projectPath: string) => void
  /** 犬タブだけを切り替える。 */
  setAgent: (agent: WorkspaceAgentKind) => void
  /**
   * プロジェクトと犬タブを同時に指定する（左ペインの Agent 一覧からの遷移）。
   * Target つきなら、その犬が所有する画面へ一回性の要求を出す。
   */
  focus: (projectPath: string, agent: WorkspaceAgentKind, target?: AgentRunTarget) => Promise<boolean>
  /** The currently open editor decides whether navigation may discard its draft. */
  registerLeaveGuard: (guard: () => Promise<boolean>) => () => void
}

// WorkspaceFocusProvider は workspace-focus-provider.tsx に分離（コンポーネントと
// 非コンポーネントの混在 export を避ける既存規約）。
export const WorkspaceFocusContext = createContext<WorkspaceFocusContextType | null>(null)

export function useWorkspaceFocus() {
  const context = useContext(WorkspaceFocusContext)
  if (!context) {
    throw new Error("useWorkspaceFocus must be used within WorkspaceFocusProvider")
  }
  return context
}

/** Shared dialogs can protect their drafts without requiring a workspace in isolated renderers. */
export function useOptionalWorkspaceFocus() {
  return useContext(WorkspaceFocusContext)
}
