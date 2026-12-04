/// <reference types="node" />
// クリッカブル要素のカーソル契約（#1993）。globals.css の `@layer base` に置いた
// button カーソル指定が誤って消えないよう機械検査する。実際にブラウザで pointer に
// なるかどうかは jsdom では検証できない（getComputedStyle が実スタイルシートを
// カスケードしないため）ので、ここではルールの存在だけを固定する。
//
// vitest は既定で .css import を（`?raw` クエリ付きでも）空文字列にモックする（実測）ため、
// import.meta.glob 等の Vite 経由では中身が読めない。node:fs で直接読む。desktop の
// tsconfig.app.json は `types: ["vite/client"]` のみで node 型を持たないため、この
// ファイル限定で triple-slash reference により node 型を持ち込む（tsconfig 自体は変更しない）。
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"

const css = readFileSync(fileURLToPath(new URL("./globals.css", import.meta.url)), "utf-8")

describe("クリッカブル要素のカーソル（#1993）", () => {
  it("有効な button は cursor: pointer になる", () => {
    expect(css).toMatch(/button:not\(:disabled\)\s*\{\s*cursor:\s*pointer;/)
  })

  it("disabled な button は cursor: not-allowed になる", () => {
    expect(css).toMatch(/button:disabled\s*\{\s*cursor:\s*not-allowed;/)
  })
})

describe("廃止したレインボーグロー（#2273）", () => {
  it.each([
    "aui-composer-attachment-dropzone",
    "aui-rainbow-border",
    "aui-rainbow-solid",
  ])("%s のselectorを再導入しない", (selector) => {
    expect(css).not.toContain(`.${selector}`)
  })

  it("シアン・紫・ピンク・オレンジの5-stop gradientを再導入しない", () => {
    expect(css).not.toMatch(
      /#22d3ee\s*,\s*#a78bfa\s*,\s*#fb7185\s*,\s*#f59e0b\s*,\s*#22d3ee/
    )
  })
})

describe("同梱 UI フォント（#2903）", () => {
  const stack = css.match(/--font-family:\s*([^;]+);/)?.[1] ?? ""
  const index = (name: string) => stack.indexOf(`"${name}"`)

  it("Inter と Noto Sans JP を同梱フォントとして含む", () => {
    expect(index("Inter Variable")).toBeGreaterThan(-1)
    expect(index("Noto Sans JP Variable")).toBeGreaterThan(-1)
  })

  it("ヒラギノは同梱フォントより前に並ぶ（macOS の見た目を変えない）", () => {
    expect(index("Hiragino Sans")).toBeGreaterThan(-1)
    expect(index("Hiragino Sans")).toBeLessThan(index("Inter Variable"))
    expect(index("Hiragino Sans")).toBeLessThan(index("Noto Sans JP Variable"))
  })

  it("同梱フォントの CSS を import する", () => {
    expect(css).toContain('@import "@fontsource-variable/inter/wght.css"')
    expect(css).toContain('@import "@fontsource-variable/noto-sans-jp"')
  })
})
