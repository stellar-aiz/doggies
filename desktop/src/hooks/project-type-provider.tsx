import { useCallback, useMemo, useRef, useState, type ReactNode } from "react"
import { getProjectType } from "@/lib/project-settings"
import { REPO_ROOT } from "@/lib/repoRoot"
import { ProjectTypeContext, type ProjectTypeContextType } from "@/hooks/use-project-type"
import type { ProjectType } from "@/lib/projects"

// プロジェクト種別（project.type）の取得結果を projectDir 単位で保持し、アプリ全体へ配る
// provider（#1434）。I/O 本体は lib（project-settings.ts、`project settings get` の 1 spawn）に
// 置き、ここは結果を配ることと「いつ取り直すか」だけを持つ。
//
// 設定ダイアログ（歯車）と中央 AI ペインの共通祖先にマウントするので、書き込み側の refresh が
// 消費側へそのまま届く（ペインは実行中ターンを守るため unmount されない・#1395）。
export function ProjectTypeProvider({ children }: { children: ReactNode }) {
  const [typesByDir, setTypesByDir] = useState<Record<string, ProjectType | null>>({})
  // 取得を始めた dir。表示に関与しないので再 render を起こさない ref で持つ。StrictMode の
  // mount→cleanup→mount 二重実行でも spawn を 1 回に抑えるガードも兼ねる。
  const fetchedRef = useRef<Set<string>>(new Set())

  // setState は Promise コールバック内でのみ呼ぶ（このコードベースの一貫方針）。
  // 取得失敗は既定（null）に落とす — 種別は表示の出し分けにだけ効く任意情報。
  const fetchType = useCallback((projectDir: string) => {
    getProjectType(REPO_ROOT, projectDir)
      .then((t) => setTypesByDir((prev) => ({ ...prev, [projectDir]: t })))
      .catch(() => setTypesByDir((prev) => ({ ...prev, [projectDir]: null })))
  }, [])

  const ensure = useCallback(
    (projectDir: string) => {
      if (fetchedRef.current.has(projectDir)) return
      fetchedRef.current.add(projectDir)
      fetchType(projectDir)
    },
    [fetchType]
  )

  // 取得済みでも取り直す。ensure のガードを通さないので、保存直後の値が必ず反映される。
  const refresh = useCallback(
    (projectDir: string) => {
      fetchedRef.current.add(projectDir)
      fetchType(projectDir)
    },
    [fetchType]
  )

  const value = useMemo<ProjectTypeContextType>(
    () => ({ typesByDir, ensure, refresh }),
    [typesByDir, ensure, refresh]
  )

  return <ProjectTypeContext.Provider value={value}>{children}</ProjectTypeContext.Provider>
}
