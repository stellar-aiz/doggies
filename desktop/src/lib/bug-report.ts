import { openUrl } from "@tauri-apps/plugin-opener"
import { spawnOneShot } from "./doggies-oneshot"
import { REPO_ROOT } from "./repoRoot"

export type Report = {
  diagnostics: {
    version: string
    os: string
    python: string
    dependencies: Record<string, boolean>
    runs: Array<{ dog: string; run_kind?: string; status?: string; trace_frames?: unknown[] }>
  }
  options?: Array<{ key: string; label: string }>
  digest: string
  path: string | null
}

export function prepareReport(project: string, digest?: string, run?: string): Promise<Report> {
  return spawnOneShot(
    REPO_ROOT,
    ["doctor", "report", ...(run ? ["--run", run] : []), ...(digest ? ["--confirm", digest] : []), "--", project],
    "診断情報を取得できませんでした",
    (envelope) => envelope.event === "report_preview" || envelope.event === "report_created"
      ? { value: envelope.payload } : undefined,
  )
}

// 宛先の追加・ヘッダーの注入を避ける。自由記述は本文にだけ載せ、CLI・ログには渡さない。
export function validRecipient(address: string): boolean {
  return /^[a-z0-9._+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$/i.test(address)
}

export async function openReportMail(address: string, subject: string, body: string): Promise<void> {
  if (!validRecipient(address)) throw new Error("宛先を確認してください")
  await openUrl(`mailto:${address}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`)
}
