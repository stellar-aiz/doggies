import { createContext, useContext } from "react"
import type { ProjectEntry, ProjectType, RestructurePlan, RestructureReport } from "@/lib/projects"

// desktop が管理するプロジェクト一覧（#1214 レジストリが正典）を配る Context。
// 「オーガニゼーションルート」という単一フォルダの概念は廃止し（#1215）、projects を
// 正典に持つ。追加（インポート / 新規作成）・削除はこの Context 経由で行う。
//
// #1967: 書き込み系（import / create / remove / setFavorite / relink）は**失敗を throw** し、
// 共有の isLoading / error には載せない。進行中表示とエラー表示は呼び出し元（ダイアログ /
// ★ボタン）が持つ。共有 state は App レベルの全画面ゲートに直結しているため、そこへ操作を
// 流すと呼び出し元ごと・実行中ターンを抱える AiAgentPanel ごと unmount される。
export type ProjectsContextType = {
  projects: ProjectEntry[]
  /** レジストリ一覧の**読み取り**が進行中か（初回 load / refresh）。書き込み系は動かさない（#1967）。 */
  isLoading: boolean
  /** レジストリ一覧の**読み取り**の失敗理由。書き込み系は動かさない（#1967）。 */
  error: string | null
  /**
   * レジストリを一度でも読めたか（#1967）。App レベルの全画面ゲートはこれ**だけ**を見る。
   * 一度 true になったら二度と false へ戻らないので、実行中ターンを抱える AiAgentPanel が
   * レジストリ操作で unmount されない（#1395 の不変則）。
   */
  initialLoaded: boolean
  /** レジストリを読み直す。 */
  refresh: () => Promise<void>
  /** path をレジストリへ登録する（既存プロジェクトのインポート）。orgId / projectType は任意。 */
  importProject: (path: string, orgId?: string, projectType?: ProjectType) => Promise<void>
  /** インポートと同時に、標準フォルダ外の既存コンテンツの整理案を作らせる（#1932）。
   * LLM を 1 turn 回すがファイルは動かさない。整理案が返らなければ null。
   *
   * 失敗は throw する。失敗しても**登録自体は成立している**ので、レジストリ一覧は
   * ここで読み直される。 */
  planRestructure: (path: string, orgId?: string, projectType?: ProjectType) => Promise<RestructurePlan | null>
  /** 整理案のうち承認された source だけを適用する（#1932）。LLM は回らない。
   * 失敗時の扱いは planRestructure と同じ（throw する）。 */
  applyRestructure: (path: string, sources: string[]) => Promise<RestructureReport | null>
  /** path に新規プロジェクトフォルダを作成して登録する（登録名はそのフォルダ名）。orgId / projectType は任意。 */
  createProject: (path: string, orgId?: string, projectType?: ProjectType) => Promise<void>
  /** プロジェクトを管理対象から外す（フォルダは削除しない）。 */
  removeProject: (path: string) => Promise<void>
  /** プロジェクトのお気に入りを設定する（一覧最上部に固定・起動時選択の対象になる・#1239）。 */
  setFavorite: (path: string, favorite: boolean) => Promise<void>
  /** リネーム / 移動で stale になったプロジェクトの登録を newPath へ付け替える（#1315）。 */
  relinkProject: (oldPath: string, newPath: string) => Promise<void>
}

// ProjectsProvider は projects-provider.tsx に分離（コンポーネントと非コンポーネントの混在 export を避ける）。
export const ProjectsContext = createContext<ProjectsContextType | null>(null)

export function useProjects() {
  const context = useContext(ProjectsContext)
  if (!context) {
    throw new Error("useProjects must be used within ProjectsProvider")
  }
  return context
}
