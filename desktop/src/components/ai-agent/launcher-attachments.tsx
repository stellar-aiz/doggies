import { createContext, useContext, type ReactNode } from "react"
import type { AttachmentControls } from "./chat-attachment-controls"

const Context = createContext<AttachmentControls | null>(null)

export function LauncherAttachmentsProvider({ value, children }: { value?: AttachmentControls; children: ReactNode }) {
  return <Context.Provider value={value ?? null}>{children}</Context.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useLauncherAttachments() {
  return useContext(Context)
}
