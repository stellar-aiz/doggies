// 標準テンプレートの一括圧縮では、展開後の合計が 2 GiB を超えると
// NSIS がデータ領域を確保できない。依存同梱版だけファイル単位で圧縮する。
// installerHooks の読み込み時には圧縮設定が既に確定しているため、
// 同じ版のテンプレートを検証してから SetCompressor だけを変更する。
import { createHash } from "node:crypto"
import { mkdir, readFile, writeFile } from "node:fs/promises"

const lock = JSON.parse(await readFile(new URL("../package-lock.json", import.meta.url), "utf8"))
const version = lock.packages["node_modules/@tauri-apps/cli"].version
const url = `https://raw.githubusercontent.com/tauri-apps/tauri/tauri-cli-v${version}/crates/tauri-bundler/src/bundle/windows/nsis/installer.nsi`
const response = await fetch(url, { signal: AbortSignal.timeout(30000) })
if (!response.ok) throw new Error(`NSIS テンプレートを取得できません（${response.status}）`)
const source = await response.text()
const digest = createHash("sha256").update(source).digest("hex")
if (digest !== "20f4ecc730defb71f1342eaeaec4021df13be3d843abba0effe88ea5835fa079") {
  throw new Error(`Tauri ${version} の NSIS テンプレートを確認し、ハッシュを更新してください`)
}
const output = new URL("./target/installer-fat.nsi", import.meta.url)
await mkdir(new URL(".", output), { recursive: true })
await writeFile(output, source.replace('SetCompressor /SOLID "{{compression}}"', 'SetCompressor "{{compression}}"'))
