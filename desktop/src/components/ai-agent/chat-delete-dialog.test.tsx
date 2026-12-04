// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatDeleteDialog } from './chat-delete-dialog'

afterEach(() => { cleanup(); vi.useRealTimers() })
function deferred() {
  let resolve!: () => void
  let reject!: () => void
  const promise = new Promise<void>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
it.each(['history', '新しいチャット'])('uses the provisional history-only confirmation for %s', (title) => {
  render(<ChatDeleteDialog targetId="A" targetTitle={title} onClose={vi.fn()} onConfirm={async () => {}} />)
  const dialog = screen.getByRole('dialog', { name: `「${title}」の履歴を削除しますか？` })
  expect(document.getElementById(dialog.getAttribute('aria-describedby')!)?.textContent)
    .toBe('会話の履歴のみが削除され、プロジェクト内のファイルは削除されません。')
})
it('guards double submit, all close routes, target replacement and delayed busy', async () => {
  vi.useFakeTimers()
  const d = deferred(), close = vi.fn(), confirm = vi.fn(() => d.promise)
  const { rerender } = render(<ChatDeleteDialog targetId="A" targetTitle="same" onClose={close} onConfirm={confirm} />)
  fireEvent.click(screen.getByRole('button', { name: '削除' }))
  fireEvent.click(screen.getByRole('button', { name: '削除' }))
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
  fireEvent.click(screen.getByRole('button', { name: 'キャンセル' }))
  rerender(<ChatDeleteDialog targetId="B" targetTitle="other" onClose={close} onConfirm={confirm} />)
  expect(screen.queryByText(/other/)).toBeNull()
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(close).not.toHaveBeenCalled()
  act(() => vi.advanceTimersByTime(199))
  expect(screen.queryByText('削除中…')).toBeNull()
  act(() => vi.advanceTimersByTime(1))
  expect(screen.getByText('削除中…')).toBeTruthy()
  await act(async () => d.resolve())
  expect(close).toHaveBeenCalledTimes(1)
})
it.each(['resolve', 'reject'] as const)('ignores stale %s after unmount/reopen', async (settlement) => {
  const d = deferred(), oldClose = vi.fn(), newClose = vi.fn()
  const view = render(<ChatDeleteDialog targetId="A" targetTitle="same" onClose={oldClose} onConfirm={() => d.promise} />)
  fireEvent.click(screen.getByRole('button', { name: '削除' }))
  view.unmount()
  render(<ChatDeleteDialog targetId="B" targetTitle="same" onClose={newClose} onConfirm={async () => {}} />)
  await act(async () => d[settlement]())
  expect(newClose).not.toHaveBeenCalled()
  expect(oldClose).not.toHaveBeenCalled()
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByRole('button', { name: '削除' }).hasAttribute('disabled')).toBe(false)
})
it('retains failure for retry and resets on a distinct idle target', async () => {
  const confirm = vi.fn().mockRejectedValueOnce(new Error('private')).mockResolvedValue(undefined)
  const close = vi.fn()
  const view = render(<ChatDeleteDialog targetId="A" targetTitle="same" onClose={close} onConfirm={confirm} />)
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '削除' })))
  expect(screen.getByRole('alert').textContent)
    .toBe('会話を削除できませんでした。もう一度お試しください。')
  view.rerender(<ChatDeleteDialog targetId="B" targetTitle="same" onClose={close} onConfirm={confirm} />)
  expect(screen.queryByRole('alert')).toBeNull()
  await act(async () => fireEvent.click(screen.getByRole('button', { name: '削除' })))
  expect(close).toHaveBeenCalledTimes(1)
})
