import { describe, expect, it, vi } from "vitest"
import { diagnosticUiMessage, errorUiMessage, resolveUiMessage, UiError, uiMessage } from "./ui-message"
import { formatTurnErrorMessage, turnErrorUiMessage } from "@/lib/turn-error"

describe("pure deferred UI messages", () => {
  it("外部の原文・補間値を翻訳キーとして解決しない", () => {
    const resolve = vi.fn((key: string, values: Record<string, unknown>) => `${key}:${values.value0}`)
    expect(resolveUiMessage("設定", resolve)).toBe("設定")
    expect(resolve).not.toHaveBeenCalled()
    resolveUiMessage(uiMessage("読み込みに失敗しました: {{value0}}", { value0: "設定" }), resolve)
    expect(resolve).toHaveBeenCalledExactlyOnceWith("読み込みに失敗しました: {{value0}}", { value0: "設定" })
  })

  it("診断文は表示言語や host に依存せず、補間値を再解釈しない", () => {
    const error = new UiError("llm.backend に未対応の値が返されました: {{value0}}", { value0: "日本語 {{value0}}" })
    expect(error.message).toBe("llm.backend に未対応の値が返されました: 日本語 {{value0}}")
    expect(errorUiMessage(error)).toBe(error.uiMessage)
    expect(errorUiMessage(new Error("設定"))).toBe("設定")
  })

  it("ログ・履歴用の診断文と画面用 descriptor は同じ文言定義から作る", () => {
    const detail = "外部エラー\n日本語の実ファイル.md"
    const message = turnErrorUiMessage(new Error(detail))
    expect(diagnosticUiMessage(message)).toBe(formatTurnErrorMessage(detail))
    expect(diagnosticUiMessage(message)).toContain(detail)
    expect(diagnosticUiMessage(turnErrorUiMessage(new UiError("設定")))).toContain("設定")
  })
})
