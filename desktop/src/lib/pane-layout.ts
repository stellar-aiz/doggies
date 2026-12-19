/**
 * Desktop's four pane definitions and two-level width constraints. No host/UI imports.
 * `whileClosed`: whether PaneFrame keeps the content mounted (hidden) while the pane is closed, or drops it
 * (Issue #354). Only the project list keeps it; the others do not read or render while closed.
 */
export const PANE_DEFINITIONS = {
  'project-navigation': { initial: 256, min: 160, max: 400, side: 'left', label: 'プロジェクト一覧', openLabel: 'プロジェクト一覧を開く', scroll: 'navigation', defaultOpen: true, whileClosed: 'keep' },
  'project-tree': { initial: 288, min: 200, max: 480, side: 'right', label: 'プロジェクトツリー', openLabel: 'プロジェクトツリーを開く', scroll: 'natural', defaultOpen: true, whileClosed: 'drop' },
  // 'session-list' は配置の保存（localStorage）の鍵なので、会話の名前を chat にした後も変えない（#3461）。
  'session-list': { initial: 224, min: 160, max: 400, side: 'left', label: '会話一覧', openLabel: '会話一覧を開く', scroll: 'natural', defaultOpen: true, whileClosed: 'drop' },
  'minutes-list': { initial: 224, min: 160, max: 400, side: 'left', label: '議事録・記録一覧', openLabel: '議事録・記録一覧を開く', scroll: 'natural', defaultOpen: true, whileClosed: 'drop' },
} as const
export type PaneId = keyof typeof PANE_DEFINITIONS
export type PaneWidths = Record<PaneId, number>
export type PaneVisibility = Record<PaneId, boolean>
export const PANE_IDS = Object.keys(PANE_DEFINITIONS) as PaneId[]
export const PANE_STORAGE_KEY = 'doggies.pane-layout.v1'
/** Pointer hit width only: handles overlap pane edges and occupy no layout space. */
export const PANE_HANDLE_WIDTH = 6
export const PANE_BODY_MIN = 360
/**
 * A closed but available pane leaves this strip in its place (Issue #354); it occupies layout space.
 * Wide enough for the header's 32px toggle plus margins, so the same icon stays visible (Issue #359).
 */
export const PANE_STRIP_WIDTH = 40
const stripWidth = (strips: PaneVisibility, except?: PaneId) => PANE_IDS.filter(id => id !== except && strips[id]).length * PANE_STRIP_WIDTH
export const PANE_MOBILE_BREAKPOINT = 768
export const defaultPaneWidths = (): PaneWidths => Object.fromEntries(PANE_IDS.map(id => [id, PANE_DEFINITIONS[id].initial])) as PaneWidths
export const defaultPaneOpen = (): PaneVisibility => Object.fromEntries(PANE_IDS.map(id => [id, PANE_DEFINITIONS[id].defaultOpen])) as PaneVisibility
export function clampPaneWidth(id: PaneId, width: number): number {
  const { min, max, initial } = PANE_DEFINITIONS[id]
  return Math.round(Math.max(min, Math.min(max, Number.isFinite(width) ? width : initial)))
}
export function parsePaneWidths(text: string | null): { widths: PaneWidths; valid: boolean } {
  const widths = defaultPaneWidths()
  if (text === null) return { widths, valid: true }
  try {
    const raw = JSON.parse(text)
    if (!raw || raw.version !== 1 || !raw.widths || typeof raw.widths !== 'object' || Array.isArray(raw.widths)) return { widths, valid: false }
    let valid = Object.keys(raw.widths).every(id => PANE_IDS.includes(id as PaneId))
    for (const id of PANE_IDS) {
      const value = raw.widths[id]
      const { min, max } = PANE_DEFINITIONS[id]
      if (typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max) widths[id] = Math.round(value)
      else valid = false
    }
    return { widths, valid }
  } catch { return { widths, valid: false } }
}
export function serializePaneWidths(widths: PaneWidths): string {
  return JSON.stringify({ version: 1, widths: Object.fromEntries(PANE_IDS.map(id => [id, clampPaneWidth(id, widths[id])])) })
}
/** Reserve the active inner rail before shrinking tree, navigation, then that rail. */
export function calculatePaneLayout(container: number, preferred: PaneWidths, visible: PaneVisibility, strips: PaneVisibility) {
  const widths = { ...preferred }
  for (const id of PANE_IDS) widths[id] = visible[id] ? clampPaneWidth(id, preferred[id]) : 0
  const reserved = PANE_BODY_MIN + stripWidth(strips)
  let deficit = Math.max(0, reserved + Object.values(widths).reduce((a, b) => a + b, 0) - container)
  for (const id of ['project-tree', 'project-navigation', 'session-list', 'minutes-list'] as PaneId[]) {
    if (!visible[id]) continue
    const reduction = Math.min(deficit, widths[id] - PANE_DEFINITIONS[id].min)
    widths[id] -= reduction
    deficit -= reduction
  }
  const occupied = Object.values(widths).reduce((a, b) => a + b, 0) + stripWidth(strips)
  return { widths, body: Math.max(PANE_BODY_MIN, container - occupied), total: Math.max(container, occupied + PANE_BODY_MIN) }
}
/** Limits use displayed neighbours; changing this pane never pushes another pane. */
export function paneMaximum(id: PaneId, container: number, widths: PaneWidths, visible: PaneVisibility, strips: PaneVisibility): number {
  const others = PANE_IDS.filter(other => other !== id && visible[other]).reduce((sum, other) => sum + widths[other], 0) + stripWidth(strips, id)
  return Math.max(PANE_DEFINITIONS[id].min, Math.min(PANE_DEFINITIONS[id].max, container - others - PANE_BODY_MIN))
}
export function paneKeyboardWidth(id: PaneId, key: string, shift: boolean, width: number, maximum: number): number | null {
  return keyboardWidth(PANE_DEFINITIONS[id], key, shift, width, maximum)
}
/** `side` is where the resized column sits relative to its handle. */
export function keyboardWidth(definition: { initial: number; min: number; side: 'left' | 'right' }, key: string, shift: boolean, width: number, maximum: number): number | null {
  if (key === 'Enter') return definition.initial
  if (key === 'Home') return definition.min
  if (key === 'End') return maximum
  if (key !== 'ArrowLeft' && key !== 'ArrowRight') return null
  const direction = (key === 'ArrowRight' ? 1 : -1) * (definition.side === 'left' ? 1 : -1)
  return Math.max(definition.min, Math.min(maximum, width + direction * (shift ? 40 : 10)))
}

/** Only the inner rails sit inside the center column; navigation and tree strips sit outside it. */
export function minimumCenterWidth(visible: PaneVisibility, strips: PaneVisibility): number {
  const inner = (id: PaneId) => visible[id] ? PANE_DEFINITIONS[id].min : strips[id] ? PANE_STRIP_WIDTH : 0
  return PANE_BODY_MIN + inner('session-list') + inner('minutes-list')
}

/**
 * Side column of MarkdownPreviewDialog (#3106). Not a window pane: it never enters calculatePaneLayout,
 * but keeps the pane storage style (versioned JSON, out-of-range falls back to initial).
 */
export const DIALOG_ASIDE = { id: 'md-preview-aside', initial: 400, min: 320, bodyMin: 480, label: '本文と横の欄の境目' } as const
export const DIALOG_ASIDE_STORAGE_KEY = 'doggies.md-preview-aside.v1'
export function dialogAsideMaximum(columns: number): number {
  return Math.max(DIALOG_ASIDE.min, Math.round(columns - DIALOG_ASIDE.bodyMin))
}
export function parseDialogAsideWidth(text: string | null): { width: number; valid: boolean } {
  if (text === null) return { width: DIALOG_ASIDE.initial, valid: true }
  try {
    const raw = JSON.parse(text)
    const width = raw?.version === 1 ? raw.width : undefined
    if (typeof width === 'number' && Number.isFinite(width) && width >= DIALOG_ASIDE.min) return { width: Math.round(width), valid: true }
  } catch { /* fall through to initial */ }
  return { width: DIALOG_ASIDE.initial, valid: false }
}
export function serializeDialogAsideWidth(width: number): string {
  return JSON.stringify({ version: 1, width: Math.round(Math.max(DIALOG_ASIDE.min, Number.isFinite(width) ? width : DIALOG_ASIDE.initial)) })
}
