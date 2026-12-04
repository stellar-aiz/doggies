// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ShepherdTranscriptionSetting } from './shepherd-transcription-setting'
import { getDelayedTranscription, setDelayedTranscription } from '@/lib/user-settings'

vi.mock('@/lib/user-settings', () => ({ getDelayedTranscription: vi.fn(), setDelayedTranscription: vi.fn() }))
afterEach(cleanup)
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getDelayedTranscription).mockResolvedValue({ minutes: 0, defaultOnMinutes: 8, maxMinutes: 60 })
  vi.mocked(setDelayedTranscription).mockResolvedValue()
})

it('Coreの初期値でONにし、保存完了後だけ状態を変える。OFFからの再ONも初期値を使う', async () => {
  let complete!: () => void
  vi.mocked(setDelayedTranscription).mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  const busy = vi.fn()
  render(<ShepherdTranscriptionSetting repoRoot="/repo" onBusyChange={busy} />)
  await screen.findByText(/会議後に文字起こし/)
  fireEvent.click(screen.getByText(/詳細設定/))
  const toggle = screen.getByRole('checkbox')
  fireEvent.click(toggle)
  expect(setDelayedTranscription).toHaveBeenCalledWith('/repo', 8)
  expect(toggle.getAttribute('aria-checked')).toBe('false')
  expect(busy).toHaveBeenLastCalledWith(true)
  complete()
  await screen.findByText(/8分遅れで文字起こし/)
  expect(busy).toHaveBeenLastCalledWith(false)
  fireEvent.click(toggle)
  await screen.findByText(/会議後に文字起こし/)
  expect(setDelayedTranscription).toHaveBeenLastCalledWith('/repo', 0)
  fireEvent.click(toggle)
  await screen.findByText(/8分遅れで文字起こし/)
  expect(setDelayedTranscription).toHaveBeenLastCalledWith('/repo', 8)
})

it('読み取り失敗では変更を受け付けず、仮のOFFで保存しない', async () => {
  vi.mocked(getDelayedTranscription).mockRejectedValue(new Error('read failed'))
  render(<ShepherdTranscriptionSetting repoRoot="/repo" onBusyChange={vi.fn()} />)
  await screen.findByRole('alert')
  fireEvent.click(screen.getByText(/詳細設定/))
  fireEvent.click(screen.getByRole('checkbox'))
  expect(setDelayedTranscription).not.toHaveBeenCalled()
})

it('範囲外と小数は保存できず、保存失敗では元の値を表示する', async () => {
  vi.mocked(getDelayedTranscription).mockResolvedValue({ minutes: 8, defaultOnMinutes: 8, maxMinutes: 60 })
  vi.mocked(setDelayedTranscription).mockRejectedValue(new Error('write failed'))
  render(<ShepherdTranscriptionSetting repoRoot="/repo" onBusyChange={vi.fn()} />)
  await screen.findByText(/8分遅れで文字起こし/)
  fireEvent.click(screen.getByText(/詳細設定/))
  const input = screen.getByRole('spinbutton')
  const save = screen.getByRole('button', { name: '保存' }) as HTMLButtonElement
  for (const value of ['0', '61', '8.5']) {
    fireEvent.change(input, { target: { value } })
    expect(save.disabled).toBe(true)
  }
  fireEvent.change(input, { target: { value: '10' } })
  fireEvent.click(save)
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('保存できませんでした'))
  expect(screen.getByText(/8分遅れで文字起こし/)).toBeTruthy()
  expect(screen.getByText(/次回の録音/)).toBeTruthy()
  expect(screen.getByText(/会議URLでの参加には適用されません/)).toBeTruthy()
})
