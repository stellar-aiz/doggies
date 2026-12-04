import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

// パスの末尾要素（ファイル/フォルダ名）。添付チップ等の表示に使う（#1296）。
export const basename = (path: string) => path.split("/").pop() || path

// CLI が wire で送る議事録の絶対パス（minutes_written の minutes_path）のファイル名。CLI は OS の
// 区切りのまま送るので、Windows の `\` 区切りでも末尾を取る（#2493）。
export const minutesFileName = (path: string) => path.split(/[\\/]/).pop() ?? ""

// 議事録の絶対パスをプロジェクト相対のパスにする。プロジェクトの外なら undefined。Windows の `\` 区切りでも
// 比べられるよう、両方を `/` に揃えてから比べる（#2493）。
export function minutesRelPathIn(projectDir: string, absPath: string | null | undefined): string | undefined {
  if (!absPath) return undefined
  const dir = projectDir.replace(/\\/g, "/")
  const path = absPath.replace(/\\/g, "/")
  if (!path.startsWith(`${dir}/`)) return undefined
  return path.slice(dir.length + 1)
}
