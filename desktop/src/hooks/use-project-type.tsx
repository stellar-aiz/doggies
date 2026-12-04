import { createContext, useContext, useEffect } from "react"
import type { ProjectType } from "@/lib/projects"

// 選択中プロジェクトの種別（project.type）の単一観測点（#1434）。
//
// 以前は取得とキャッシュが hook のローカル state に閉じており、書き込み側（歯車の
// ProjectSettingsDialog・#1343）からキャッシュを落とす手段が無かった。キャッシュを抱える
// AiAgentPanel は実行中ターンを守るため unmount されない（#1395）ので、種別を変更しても
// アプリ再起動まで常駐犬タブが古い構成のまま残った。取得結果と無効化を provider に集約し、
// 書き込み側は refresh(dir) を呼ぶだけでよい形にする。
//
// 取得完了までと未設定・取得失敗は null（呼び出し側が既定の扱い = residentAgentKinds(null) =
// パグ以外の 4 匹へフォールバックする）。

export type ProjectTypeContextType = {
  /** 取得済み種別（projectDir → 種別。未設定・取得失敗は null）。未取得の dir はキーを持たない。 */
  typesByDir: Record<string, ProjectType | null>
  /** 未取得なら取得する（取得済みなら何もしない）。消費 hook が dir 変更時に呼ぶ。 */
  ensure: (projectDir: string) => void
  /** 取得済みかどうかに関わらず取り直す。設定の書き込み側が保存成功後に呼ぶ。 */
  refresh: (projectDir: string) => void
}

// ProjectTypeProvider は project-type-provider.tsx に分離（コンポーネントと非コンポーネントの
// 混在 export を避ける既存規約。useWorkspaceFocus と同型）。
export const ProjectTypeContext = createContext<ProjectTypeContextType | null>(null)

function useProjectTypeContext(): ProjectTypeContextType {
  const context = useContext(ProjectTypeContext)
  if (!context) {
    throw new Error("useProjectType must be used within ProjectTypeProvider")
  }
  return context
}

/** 指定プロジェクトの種別を読む。未取得なら取得を促す（結果は再 render で届く）。 */
export function useProjectType(projectDir: string | undefined): ProjectType | null {
  const { typesByDir, ensure } = useProjectTypeContext()

  useEffect(() => {
    if (projectDir) ensure(projectDir)
  }, [projectDir, ensure])

  return projectDir ? (typesByDir[projectDir] ?? null) : null
}

/** 種別を取り直させる（設定を書き換えた側が保存成功後に呼ぶ）。 */
export function useRefreshProjectType(): (projectDir: string) => void {
  return useProjectTypeContext().refresh
}
