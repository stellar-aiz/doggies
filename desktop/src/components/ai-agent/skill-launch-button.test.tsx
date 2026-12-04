// @vitest-environment jsdom
// tone を省略したときの見た目は従来のフラット行のまま（ハスキー・ドーベルマンのおすすめ操作が使う）。
// primary はシェパードの会議開始（この場で聴く・オンラインで参加）だけが使う塗りつぶし（#2586 / #3159）。
import { afterEach, describe, expect, it } from "vitest"
import { cleanup, render, screen } from "@testing-library/react"
import { Mic } from "lucide-react"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"

afterEach(cleanup)

describe("SkillLaunchButton の tone", () => {
  it("省略時は透明背景のフラット行で、主ボタン色を持たない", () => {
    render(<SkillLaunchButton icon={Mic} title="次回会議の準備" />)
    const button = screen.getByRole("button", { name: "次回会議の準備" })
    expect(button.className).toContain("bg-transparent")
    expect(button.className).not.toContain("bg-primary")
    expect(screen.getByText("次回会議の準備").className).toContain("text-foreground")
  })

  it("primary は塗りつぶしで、文字とアイコンも主ボタン用の色になる", () => {
    render(<SkillLaunchButton tone="primary" icon={Mic} title="この場の会議を聴く" hint="ヒント" />)
    const button = screen.getByRole("button", { name: "この場の会議を聴く" })
    expect(button.className).toContain("bg-primary")
    expect(button.className).not.toContain("bg-transparent")
    expect(screen.getByText("この場の会議を聴く").className).toContain("text-primary-foreground")
    expect(screen.getByText("ヒント").className).toContain("text-primary-foreground/80")
    expect(button.querySelector("[aria-hidden=true]")?.className).toContain("text-primary-foreground")
  })
})

describe("SkillLaunchButton の件数（#3551）", () => {
  it("badge を渡さない呼び出しは、件数 0・非整数を渡したときと同じ DOM と名前のまま", () => {
    const plain = render(<SkillLaunchButton icon={Mic} title="容量を減らす" hint="説明" />)
    const html = plain.container.innerHTML
    expect(screen.getByRole("button", { name: "容量を減らす" })).toBeTruthy()
    expect(plain.container.querySelector("[data-slot=badge]")).toBeNull()
    plain.unmount()
    for (const count of [0, -1, 1.5, Number.NaN]) {
      const view = render(<SkillLaunchButton icon={Mic} title="容量を減らす" hint="説明" badge={{ count, label: `候補 ${count} 件` }} />)
      expect(view.container.innerHTML, String(count)).toBe(html)
      view.unmount()
    }
  })

  it("badge を渡さない呼び出し（ほかの犬の画面）の DOM と名前は #3551 の前と同じ", () => {
    const view = render(<SkillLaunchButton icon={Mic} title="次回会議の準備" hint="説明" density="compact" clampHint />)
    expect(screen.getByRole("button", { name: "次回会議の準備" })).toBeTruthy()
    expect(view.container.innerHTML).toMatchInlineSnapshot(`"<button data-slot="button" data-variant="ghost" data-size="default" class="inline-flex items-center text-sm font-medium transition-all disabled:pointer-events-none disabled:opacity-50 [&amp;_svg]:pointer-events-none [&amp;_svg:not([class*='size-'])]:size-4 shrink-0 [&amp;_svg]:shrink-0 outline-none focus-visible:border-ring focus-visible:ring-ring/50 focus-visible:ring-[3px] aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 aria-invalid:border-destructive hover:text-accent-foreground has-[>svg]:px-3 group h-auto w-full justify-start rounded-xl text-left whitespace-normal bg-transparent hover:bg-muted/70 dark:hover:bg-muted/40 min-h-9 gap-2 px-3 py-2" aria-label="次回会議の準備"><span aria-hidden="true" class="flex shrink-0 items-center justify-center transition-colors text-muted-foreground group-hover:text-foreground size-5"><svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="lucide lucide-mic size-4" aria-hidden="true"><path d="M12 19v3"></path><path d="M19 10v2a7 7 0 0 1-14 0v-2"></path><rect x="9" y="2" width="6" height="13" rx="3"></rect></svg></span><span class="flex min-w-0 flex-1 flex-col items-start gap-0.5"><span class="font-medium text-foreground text-xs">次回会議の準備</span><span title="説明" class="text-[11px] leading-4 font-normal line-clamp-2 text-muted-foreground">説明</span></span></button>"`)
  })

  it("正の整数なら見出しの右に Badge を出し、ボタンの名前に label を足す", () => {
    const view = render(<SkillLaunchButton icon={Mic} title="目次を作る" hint="説明" badge={{ count: 2, label: "候補 2 件" }} />)
    const button = screen.getByRole("button", { name: "目次を作る 候補 2 件" })
    const badge = view.container.querySelector("[data-slot=badge]")
    expect(badge?.textContent).toBe("2")
    expect(badge?.getAttribute("aria-hidden")).toBe("true")
    expect(button.contains(badge)).toBe(true)
  })
})
