// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { ShepherdLiveChat } from "./shepherd-live-chat"
import { ListenSessionContext, type ListenSession, type ListenSessionContextType } from "@/hooks/useListenSession"
HTMLElement.prototype.scrollIntoView = vi.fn()
afterEach(cleanup)
const session: ListenSession = { id: "listen-1", projectDir: "/project", projectName: "test", phase: "live", liveStatus: "listening", statusLine: null, errorMsg: null, transcript: [], rootQuestion: null, startedAt: 1, stopRequested: false, minutes: null, processExited: false, warnings: [], chatAvailable: true, chatMessages: [{id: 1, role: "user", text: "question"}, {id: 2, role: "assistant", text: "answer"}] }
function view(s: ListenSession, sendChat = vi.fn(async () => {})) {
  const context = { sendChat } as unknown as ListenSessionContextType
  render(<ListenSessionContext.Provider value={context}><ShepherdLiveChat session={s} /></ListenSessionContext.Provider>)
  return sendChat
}
describe("private live chat", () => {
  it("shows paired messages; sends one question; IME Enter does not submit", async () => {
    const send = view(session)
    expect(screen.getByRole("log").textContent).toContain("answer")
    const input = screen.getByRole("textbox", { name: "シェパードへの質問" })
    fireEvent.change(input, { target: {value: "質問"} })
    fireEvent.keyDown(input, { key: "Enter", isComposing: true })
    expect(send).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole("button", { name: "質問を送信" }))
    await waitFor(() => expect(send).toHaveBeenCalledWith("listen-1", "質問"))
    await waitFor(() => expect((input as HTMLTextAreaElement).value).toBe(""))
  })
  it("retains input and displays sending failure", async () => {
    const send = vi.fn(async () => { throw new Error("送信失敗") })
    view(session, send)
    const input = screen.getByRole("textbox")
    fireEvent.change(input, {target: {value: "再試行する質問"}})
    fireEvent.click(screen.getByRole("button", { name: "質問を送信" }))
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "送信失敗")
    expect((input as HTMLTextAreaElement).value).toBe("再試行する質問")
  })
  it.each([{ chatPending: true }, { stopRequested: true }, { chatAvailable: false }, { processExited: true }])("disables input when %s", (state) => {
    view({...session, ...state})
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).disabled).toBe(true)
    expect((screen.getByRole("button", {name: "質問を送信"}) as HTMLButtonElement).disabled).toBe(true)
  })
})
