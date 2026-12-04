import type { ResponseBlock } from "@/components/ai-agent/response-blocks"
import type { LucideIcon } from "lucide-react"
import { GraduationCap, Repeat2, Workflow } from "lucide-react"

export type AgentKind = "meeting" | "work" | "dev" | "plan"
export type WorkspaceAgentKind = AgentKind

// 空状態のサジェスト。silent block は起動前カードを表示する。
// block を持つものは、その応答ブロックを描画する（持たなければ通常の Markdown 応答）。
// silent を立てると、プロンプトを送らずに block だけを決定論的に描画する
// （ユーザー発話を作らない。AI に投げる前に画面で操作させたい入口に使う）。
// hint は「どんなときに押すか」の補足（2行目に muted 表示）。
export type Suggestion = {
  title: string
  hint: string
  prompt: string
  icon?: LucideIcon
  block?: ResponseBlock
  silent?: boolean
}

// エージェント 1 種の定義。これが唯一のソース。
// エージェントを増やすときは、この配列に 1 要素足すだけでよい。
export type AgentDescriptor = {
  kind: AgentKind
  label: string
  dog: string // 犬種ニックネーム。タブと中央 Pane 見出しに併記する。
  dogId: string // doggies CLI の犬 id（`models list` の dog フィールドと突合・#1259）。
  avatar: string // アバター画像（public/avatars/）。空文字なら頭文字表示（原本は assets/brand/・#2282）。
  // 会話モデル（#1090）。threads = ユーザーが複数会話を作成・切替する
  // チャットクライアント型（会話リスト + 新規会話ボタン）。
  // journal = 専用ペイン型。会話管理 UI を持たない。
  chatModel: "threads" | "journal"
  // プロジェクト種別（project.type。null = 未設定/取得中）でこの犬が常駐するか。
  // 常駐の定義も AGENTS の各要素に持たせ、「エージェント追加はこの配列に 1 要素」を保つ。
  resident: (projectType: string | null | undefined) => boolean
  suggestions: Suggestion[]
}

export const AGENTS: AgentDescriptor[] = [
  {
    kind: "meeting",
    label: "情報収集AI",
    dog: "シェパード",
    dogId: "shepherd",
    avatar: "/avatars/shepherd_logo.png",
    // シェパードはチャットではなく会議コックピット（shepherd-pane.tsx、#1045）。
    // サジェスト（チャット入口）は持たず、Listen / Join / lead / 議事録はペイン側の
    // 決定論的なボタンとして提供する。chatModel はチャットを持たないため実質未使用。
    chatModel: "threads",
    resident: () => true, // 会議支援は全種別で常駐
    suggestions: [],
  },
  {
    kind: "work",
    label: "作業支援AI",
    dog: "ハスキー",
    dogId: "husky",
    avatar: "/avatars/husky_logo.png",
    chatModel: "threads",
    // 作業支援は全種別で常駐する。#1559 で pug（開発支援AI）を撤去した際、
    // software_dev の常駐犬をシェパード + ハスキーとする判断をした。
    resident: () => true,
    // prompt は `/skill-name` 形式（#1003）: husky chat 側の stage 定義が
    // スラッシュコマンドを対応スキルの決定論的起動として解釈する。
    // 「ルーチン業務の実行」は files 型で 3_Work/Routine/*/SKILL.md を
    // 実走査して一覧し、選択 → インプット収集（#1139）→ /run-routine 実行まで通しで動く
    // （#1160 = #1132 J7・#3381。backend は run-routine スキル）。実行の結果は完了報告の末尾のパスから開く。
    // データの一覧（.doggies/index/data/ALL_INDEX.md）を作る・見る入口は Doberman のパネルの「整備」にある（#3250・#3501）。
    suggestions: [
      { title: "ルーチン業務の実行", hint: "定型作業をまとめて片付けたいとき", prompt: "ルーチン業務を実行して", icon: Repeat2,
        block: { type: "files-launcher", title: "ルーチン業務の実行", prompt: "/run-routine", source: { kind: "routine" }, localizeCopy: true }, silent: true },
      {
        title: "現状業務フローの作成",
        hint: "As-Is の業務プロセスを可視化したいとき",
        prompt: "/as-is-flow",
        icon: Workflow,
        block: {
          type: "basic-launcher",
          title: "現状業務フローの作成",
          prompt: "/as-is-flow",
          localizeCopy: true,
          question: "どの業務の現状フローを描きますか？",
          placeholder: "例: 法人営業の訪問準備から稟議決裁までの流れ",
        },
        silent: true,
      },
      {
        title: "案件の学びのまとめ",
        hint: "苦労した点と乗り越え方を次の案件に引き継ぎたいとき",
        prompt: "/project-knowledge",
        icon: GraduationCap,
        block: { type: "basic-launcher", title: "案件の学びのまとめ", prompt: "/project-knowledge", localizeCopy: true,
          question: "特に残したい学びや、共有で伏せたいことがあれば",
          placeholder: "例: 需要予測モデルの精度改善で遠回りした経緯を中心に / 取引先の名前は伏せたい" },
        silent: true,
      },
    ],
  },
  {
    kind: "plan",
    label: "文脈整備AI",
    dog: "ドーベルマン",
    dogId: "doberman",
    avatar: "/avatars/doberman_logo.png",
    // ドーベルマンは文脈メンテの専用ペイン（doberman-pane.tsx、#1947）。charter / stakeholders を
    // 常時表示し、手編集と `doberman reframe` とのチャットを併置する。サジェストはペイン側が
    // 持つ（threads チャットの入口ではない）ので空。chatModel="journal" で threads チャットを描画しない。
    // 旧 ToDo 管理（#1870 で撤去）は復活させない。
    chatModel: "journal",
    resident: () => true, // 文脈は全種別のプロジェクトにある
    suggestions: [],
  },
]

// プロジェクト種別（project.type）ごとの常駐犬。software_dev はシェパード（会議）・
// ハスキー（作業）・ドーベルマン（計画・実績管理）。
// 定義の実体は各 AgentDescriptor の resident 述語（AGENTS が唯一のソース）。
export function residentAgentKinds(projectType: string | null | undefined): AgentKind[] {
  return AGENTS.filter((a) => a.resident(projectType)).map((a) => a.kind)
}

// AGENTS から派生する参照用 Record（唯一のソースは AGENTS）。
function byKind<T>(pick: (a: AgentDescriptor) => T): Record<AgentKind, T> {
  return Object.fromEntries(AGENTS.map((a) => [a.kind, pick(a)])) as Record<AgentKind, T>
}

export const AGENT_LABEL = byKind((a) => a.label)
export const AGENT_DOG = byKind((a) => a.dog)
export const AGENT_DOG_ID = byKind((a) => a.dogId)
export const AGENT_AVATAR = byKind((a) => a.avatar)
export const CHAT_MODEL = byKind((a) => a.chatModel)
export const SUGGESTIONS = byKind((a) => a.suggestions)
