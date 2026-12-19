import { describe, expect, it } from 'vitest'
import { calculatePaneLayout, defaultPaneWidths, defaultPaneOpen, parsePaneWidths, serializePaneWidths, paneMaximum, paneKeyboardWidth, minimumCenterWidth, PANE_DEFINITIONS, PANE_IDS, DIALOG_ASIDE, dialogAsideMaximum, parseDialogAsideWidth, serializeDialogAsideWidth } from './pane-layout'

// No closed pane leaves a strip (Issue #354); strip widths are covered in components/ui/pane.test.tsx.
const none = Object.fromEntries(PANE_IDS.map(id => [id, false])) as Record<(typeof PANE_IDS)[number], boolean>

describe('two-level pane allocation', () => {
  it('shrinks tree, navigation, then inner rail and restores without mutating intent', () => {
    const preferred = defaultPaneWidths()
    const visible = { ...defaultPaneOpen(), 'minutes-list': false }
    const wide = calculatePaneLayout(1280, preferred, visible, none)
    expect(wide.widths).toEqual({ ...preferred, 'minutes-list': 0 })
    const narrow = calculatePaneLayout(960, preferred, visible, none)
    expect(narrow.widths).toEqual({ 'project-navigation': 176, 'project-tree': 200, 'session-list': 224, 'minutes-list': 0 })
    expect(narrow.body).toBe(360)
    expect(calculatePaneLayout(1280, preferred, visible, none)).toEqual(wide)
    expect(preferred).toEqual(defaultPaneWidths())
  })
  it('exposes overflow below absolute minima without reserving handle columns', () => {
    const result = calculatePaneLayout(500, defaultPaneWidths(), { ...defaultPaneOpen(), 'minutes-list': false }, none)
    expect(result.total).toBe(880)
    expect(result.body).toBe(360)
  })
  it('covers all visibility combinations and never spends hidden widths', () => {
    for (let mask = 0; mask < 16; mask++) for (const container of [400, 960, 1280, 2000]) {
      const visible = Object.fromEntries(PANE_IDS.map((id, index) => [id, Boolean(mask & (1 << index))])) as ReturnType<typeof defaultPaneOpen>
      const { widths, body, total } = calculatePaneLayout(container, defaultPaneWidths(), visible, none)
      expect(body).toBeGreaterThanOrEqual(360)
      let occupied = body
      for (const id of PANE_IDS) {
        expect(widths[id]).toBeGreaterThanOrEqual(visible[id] ? PANE_DEFINITIONS[id].min : 0)
        expect(widths[id]).toBeLessThanOrEqual(visible[id] ? PANE_DEFINITIONS[id].max : 0)
        occupied += widths[id]
      }
      expect(total).toBe(occupied)
    }
  })
  it('caps a gesture at remaining body space without moving neighbours', () => {
    const visible = { ...defaultPaneOpen(), 'minutes-list': false }
    const { widths } = calculatePaneLayout(1280, defaultPaneWidths(), visible, none)
    expect(paneMaximum('project-tree', 1280, widths, visible, none)).toBe(440)
  })
  it('reserves only visible inner panes and the body in the center', () => {
    const visible = { ...defaultPaneOpen(), 'minutes-list': false }
    expect(minimumCenterWidth(visible, none)).toBe(520)
    expect(minimumCenterWidth({ ...visible, 'session-list': false }, none)).toBe(360)
    expect(minimumCenterWidth(defaultPaneOpen(), none)).toBe(680)
  })
})
describe('versioned display preferences', () => {
  it('roundtrips only stable IDs and widths', () => {
    const widths = defaultPaneWidths()
    expect(parsePaneWidths(serializePaneWidths(widths))).toEqual({ widths, valid: true })
  })
  it.each([null, '', '{', 'null', '{"version":2,"widths":{}}', '{"version":1,"widths":[]}', '{"version":1,"widths":{"session-list":"client-secret"}}'])('recovers safely from %s', raw => {
    expect(parsePaneWidths(raw).widths).toEqual(defaultPaneWidths())
  })
  it.each([NaN, Infinity, -5, 0, 500, '224', null])('rejects invalid individual width %s', value => {
    const widths = { ...defaultPaneWidths(), 'session-list': value }
    const result = parsePaneWidths(JSON.stringify({ version: 1, widths }))
    expect(result.valid).toBe(false)
    expect(result.widths['session-list']).toBe(224)
  })
  it('drops unknown IDs, retaining valid known widths', () => {
    const result = parsePaneWidths(JSON.stringify({ version: 1, widths: { ...defaultPaneWidths(), 'session-list': 300, secret: 444 } }))
    expect(result.widths['session-list']).toBe(300)
    expect(result.valid).toBe(false)
    expect(Object.keys(result.widths)).toEqual(PANE_IDS)
  })
})
it('keyboard moves physical boundary on either side with limits and reset', () => {
  for (const id of PANE_IDS) {
    const side = PANE_DEFINITIONS[id].side === 'left' ? 1 : -1
    expect(paneKeyboardWidth(id, 'ArrowRight', false, 250, 400)).toBe(250 + 10 * side)
    expect(paneKeyboardWidth(id, 'ArrowLeft', true, 250, 400)).toBe(250 - 40 * side)
    expect(paneKeyboardWidth(id, 'Home', false, 250, 400)).toBe(PANE_DEFINITIONS[id].min)
    expect(paneKeyboardWidth(id, 'End', false, 250, 400)).toBe(400)
    expect(paneKeyboardWidth(id, 'Enter', false, 250, 400)).toBe(PANE_DEFINITIONS[id].initial)
    expect(paneKeyboardWidth(id, 'Tab', false, 250, 400)).toBe(null)
  }
})

// #3106: the dialog's side column keeps the pane storage style but never joins the window panes.
describe('dialog side column width', () => {
  it('roundtrips a versioned width and falls back to initial for broken or too narrow values', () => {
    expect(parseDialogAsideWidth(null)).toEqual({ width: 400, valid: true })
    expect(parseDialogAsideWidth(serializeDialogAsideWidth(523.6))).toEqual({ width: 524, valid: true })
    for (const text of ['{broken', JSON.stringify({ version: 2, width: 500 }), JSON.stringify({ version: 1, width: 100 }), JSON.stringify({ version: 1, width: 'wide' })]) {
      expect(parseDialogAsideWidth(text), text).toEqual({ width: DIALOG_ASIDE.initial, valid: false })
    }
    expect(serializeDialogAsideWidth(Number.NaN)).toBe(JSON.stringify({ version: 1, width: 400 }))
  })
  it('leaves the body its minimum and never goes below the column minimum', () => {
    expect(dialogAsideMaximum(1104)).toBe(624)
    expect(dialogAsideMaximum(835)).toBe(355)
    expect(dialogAsideMaximum(600)).toBe(DIALOG_ASIDE.min)
    expect(PANE_IDS).not.toContain(DIALOG_ASIDE.id)
  })
})
