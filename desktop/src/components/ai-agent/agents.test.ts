// パグ導入（開発支援AI）に伴うエージェント定義まわりの純ロジックを検証する:
// - residentAgentKinds: プロジェクト種別による常駐犬の出し分け
import { describe, expect, it } from "vitest"
import { AGENTS, residentAgentKinds } from "./agents"

describe("residentAgentKinds", () => {
  it("software_dev はシェパード（meeting）・ハスキー（work）・ドーベルマン（plan）", () => {
    expect(residentAgentKinds("software_dev")).toEqual(["meeting", "work", "plan"])
  })

  it("strategy・未設定（null / undefined）も同じ 3 匹", () => {
    for (const t of ["strategy", "due_diligence", "cost_reduction", null, undefined] as const) {
      expect(residentAgentKinds(t)).toEqual(["meeting", "work", "plan"])
    }
  })

  it("常駐 kind はすべて AGENTS に定義済み", () => {
    const defined = new Set(AGENTS.map((a) => a.kind))
    for (const kind of [...residentAgentKinds("software_dev"), ...residentAgentKinds(null)]) {
      expect(defined.has(kind)).toBe(true)
    }
  })
})
