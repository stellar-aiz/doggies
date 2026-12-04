import { useEffect, useState } from "react"
import { fileFailure, readProjectImage, tryWorkPlaces } from "@/lib/project-files"

// project 配下の画像 1 枚を Blob URL にして所有する（#2962）。
//
// useProjectFile と同じく主体（projectDir + relPath）を state に同梱し、主体が変わったら
// 前の結果を使わない。Blob URL は主体の変化とアンマウントで必ず revoke する（webview の
// メモリに画像が残り続けないように）。先月以前の作業の画像は、書かれた場所に無ければ、Doberman が移した
// 月・年のフォルダの場所を順に試す（#3308。見つからないときだけ最大 2 回読む）。

export type ProjectImage =
  | { status: "loading" }
  | { status: "ready"; url: string }
  | { status: "error"; kind: string }

type State = { key: string; image: ProjectImage }

export function useProjectImage(projectDir: string | undefined, relPath: string): ProjectImage {
  const key = projectDir ? `${projectDir}::${relPath}` : null
  const [state, setState] = useState<State | null>(null)

  useEffect(() => {
    if (!projectDir || key === null) return
    let url: string | null = null
    let cancelled = false
    tryWorkPlaces(relPath, (candidate) => readProjectImage(projectDir, candidate))
      .then(({ value: blob }) => {
        if (cancelled) return
        url = URL.createObjectURL(blob)
        setState({ key, image: { status: "ready", url } })
      })
      .catch((error: unknown) => {
        if (!cancelled) setState({ key, image: { status: "error", kind: fileFailure(error).kind } })
      })
    return () => {
      cancelled = true
      if (url) URL.revokeObjectURL(url)
    }
  }, [key, projectDir, relPath])

  if (key === null) return { status: "error", kind: "no_project" }
  return state?.key === key ? state.image : { status: "loading" }
}
