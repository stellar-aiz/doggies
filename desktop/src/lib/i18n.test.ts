// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { applyLanguage, i18n, renderUiMessage, translate } from "./i18n"
import { errorUiMessage, UiError, uiMessage } from "@/lib/ui-message"
import { turnErrorUiMessage } from "@/lib/turn-error"
import ja from "@/locales/ja.json"
import en from "@/locales/en.json"
vi.mock("@/lib/app-log", () => ({ appendAppLog: vi.fn().mockResolvedValue(undefined) }))
beforeEach(() => applyLanguage("ja"))
afterEach(() => applyLanguage("ja"))
describe("offline UI translation boundary", () => {
  it("ships complete dictionaries with matching interpolation parameters", () => {
    // en だけが持てるのは、英語の単数形（i18next の `_one`）。元のキーが ja にあるものに限る（#3235）。
    const isSingular = (key: string) => key.endsWith("_one") && Object.hasOwn(ja, key.slice(0, -"_one".length))
    const baseKey = (key: string) => (isSingular(key) ? key.slice(0, -"_one".length) : key)
    expect(Object.keys(en).filter(key => !isSingular(key)).sort()).toEqual(Object.keys(ja).sort())
    for (const [key, value] of Object.entries(en)) {
      expect(value.trim(), key).not.toBe("")
      expect([...value.matchAll(/\{\{(\w+)\}\}/g)].map(m => m[1]).sort(), key)
        .toEqual([...ja[baseKey(key) as keyof typeof ja].matchAll(/\{\{(\w+)\}\}/g)].map(m => m[1]).sort())
    }
  })
  it("falls back to Japanese and names only a known missing key", async () => {
    const { appendAppLog } = await import("@/lib/app-log")
    const bundle = i18n.getResourceBundle("en", "translation")
    const saved = bundle["設定"]
    delete bundle["設定"]
    try {
      applyLanguage("en")
      expect(translate("設定")).toBe("設定")
      expect(appendAppLog).toHaveBeenCalledWith("[i18n] missing key: 設定")
    } finally { bundle["設定"] = saved }
  })
  it("renders English counts in the singular for 1 and the plural otherwise (#3236)", () => {
    applyLanguage("en")
    const cases: Array<[string, Record<string, unknown>, string, string]> = [
      ["未反映の議事録 {{count}} 件", {}, "1 unreviewed set of minutes", "2 unreviewed minutes"],
      ["未反映の議事録 {{count}} 件から更新案を作る", {}, "Draft updates from 1 unreviewed set of minutes", "Draft updates from 2 unreviewed minutes"],
      ["選択した {{value0}} 件を移動", {}, "Move 1 selected item", "Move 2 selected items"],
      ["{{count}} 件の構成要素", {}, "1 component", "2 components"],
      ["探し方の候補と見直し {{count}} 件", {}, "1 search pattern to suggest or review", "2 search patterns to suggest or review"],
      ["{{filtered}} / {{total}} 件", { filtered: 1 }, "1 / 1 item", "1 / 2 items"],
      ["さらに {{count}} 件を表示", {}, "Show another 1 item", "Show another 2 items"],
      ["license 本文 {{count}} 件を同梱", {}, "1 license text bundled", "2 license texts bundled"],
      ["費用が記録されていない実行が{{count}}回あります。", {}, "1 run has no recorded cost.", "2 runs have no recorded cost."],
      ["名前が決まりに合わないため候補にできない指示書が {{count}} 件あります。<code>3_Work/Routine/</code> の下に半角英数字と <code>_</code>・<code>-</code> だけの名前のフォルダを作り、その中に <code>SKILL.md</code> として置くと実行できます。", {},
        "1 instruction file cannot be selected because its name does not follow the naming rule. Put it in a folder under <code>3_Work/Routine/</code> named with only letters, digits, <code>_</code> and <code>-</code>, as <code>SKILL.md</code>, to run it.",
        "2 instruction files cannot be selected because their names do not follow the naming rule. Put each one in a folder under <code>3_Work/Routine/</code> named with only letters, digits, <code>_</code> and <code>-</code>, as <code>SKILL.md</code>, to run it."],
      ["プロジェクトをスキャンして、指示書 <code>SKILL.md</code> を {{count}} 件見つけました。実行する指示書を選んでください。", {},
        "Found 1 routine <code>SKILL.md</code> file in the project. Select an instruction file to run.",
        "Found 2 routine <code>SKILL.md</code> files in the project. Select an instruction file to run."],
    ]
    for (const [key, extra, one, many] of cases) {
      const total = (n: number) => ("filtered" in extra ? { total: n } : {})
      expect(translate(key, { ...extra, value0: 1, count: 1, ...total(1) }), key).toBe(one)
      expect(translate(key, { ...extra, value0: 2, count: 2, ...total(2) }), key).toBe(many)
    }
    expect(translate("（経過 {{time}}）", { time: "0:01" })).toBe("(elapsed 0:01)")
  })
  it("keeps English free of '(s)' plurals and full-width punctuation (#3236)", () => {
    for (const [key, value] of Object.entries(en)) {
      expect(value, key).not.toMatch(/\w\((s|es)\)/)
      const wide = (ch: string) => { const c = ch.codePointAt(0) ?? 0; return (c >= 0x3000 && c <= 0x303f) || (c >= 0xff01 && c <= 0xff5e) }
      expect([...value].filter(wide), key).toEqual([])
    }
  })
  it("renders the Japanese counts unchanged (#3236)", () => {
    applyLanguage("ja")
    expect(translate("未反映の議事録 {{count}} 件", { count: 1 })).toBe("未反映の議事録 1 件")
    expect(translate("{{filtered}} / {{total}} 件", { filtered: 1, total: 3, count: 3 })).toBe("1 / 3 件")
    expect(translate("（経過 {{time}}）", { time: "0:01" })).toBe("（経過 0:01）")
    expect(translate("選択した {{value0}} 件を移動", { value0: 1, count: 1 })).toBe("選択した 1 件を移動")
  })
  it("retains UI keys and preserves external errors even if they match a UI key", () => {
    const generated = uiMessage("設定")
    const raw = errorUiMessage(new Error("設定"))
    const owned = errorUiMessage(new UiError("設定"))
    applyLanguage("en")
    expect(renderUiMessage(generated)).toBe("Settings")
    expect(renderUiMessage(owned)).toBe("Settings")
    expect(renderUiMessage(raw)).toBe("設定")
    expect(renderUiMessage(turnErrorUiMessage(new UiError("設定")))).toContain("Settings")
    expect(renderUiMessage(turnErrorUiMessage(new Error("設定")))).toContain("設定")
    expect(renderUiMessage(uiMessage("読み込みに失敗しました: {{value0}}", { value0: "日本語の実ファイル.md <script>" })))
      .toBe("Could not load: 日本語の実ファイル.md <script>")
  })
})
