// @vitest-environment jsdom
import { createElement } from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SetupContext } from '@/hooks/useSetupState'
import { serializeSetupDiagnostics, type SetupState } from '@/lib/setup'
import { getAppLogDir } from '@/lib/app-log'
import { openInFileManager } from '@/lib/reveal'
import { SetupProgressIndicator, toAssetRows } from './setup-progress-indicator'

vi.mock('@/lib/app-log', () => ({ getAppLogDir: vi.fn() }))
vi.mock('@/lib/reveal', () => ({ openInFileManager: vi.fn() }))

const FAILED_STATES: Record<'shepherd', SetupState> = {
  shepherd: {
    phase: 'failed',
    assets: {
      'ggml:kotoba-v2': { status: 'completed' },
      chromium: { status: 'failed', error: 'network down' },
    },
    diagnostics: {
      error: { source: 'process', name: 'ShellError', message: 'invalid utf-8 sequence' },
      exit: { code: 1, signal: null },
    },
  },
}

function renderIndicator() {
  return render(
    createElement(
      SetupContext.Provider,
      { value: { states: FAILED_STATES, consentGiven: true, giveConsent: vi.fn(), installFromPack: vi.fn() } },
      createElement(SetupProgressIndicator),
    ),
  )
}

function openDetails() {
  fireEvent.click(screen.getByRole('button', { name: 'AI のセットアップに失敗しました' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getAppLogDir).mockResolvedValue('C:/app/logs')
})

afterEach(() => {
  cleanup()
})

describe('toAssetRows', () => {
  it('複数アセットをそれぞれ個別の行（asset/status/error）に変換する', () => {
    const rows = toAssetRows({
      'ggml:kotoba-v2': { status: 'completed' },
      'ggml:large-v3-turbo': { status: 'downloading' },
      'onnx:haas-ja-v1.5-int8': { status: 'queued' },
      chromium: { status: 'failed', error: 'network down' },
    })

    expect(rows).toEqual([
      { asset: 'ggml:kotoba-v2', status: 'completed', error: undefined },
      { asset: 'ggml:large-v3-turbo', status: 'downloading', error: undefined },
      { asset: 'onnx:haas-ja-v1.5-int8', status: 'queued', error: undefined },
      { asset: 'chromium', status: 'failed', error: 'network down' },
    ])
  })

  it('assets が空なら空配列を返す', () => {
    expect(toAssetRows({})).toEqual([])
  })

  it('挿入順（asset_queued の到着順）を保持する', () => {
    const rows = toAssetRows({ b: { status: 'queued' }, a: { status: 'queued' } })

    expect(rows.map((r) => r.asset)).toEqual(['b', 'a'])
  })
})

describe('SetupProgressIndicator diagnostics dialog', () => {
  it('失敗見出しからDialogを開き、旧詳細buttonを表示しない', () => {
    renderIndicator()
    expect(screen.queryByRole('button', { name: '詳細を表示' })).toBeNull()
    openDetails()

    expect(screen.getByRole('dialog')).toBeTruthy()
  })

  it('失敗見出しをkeyboard操作してDialogを開ける', async () => {
    const user = userEvent.setup()
    renderIndicator()

    const trigger = screen.getByRole('button', { name: 'AI のセットアップに失敗しました' })
    trigger.focus()
    await user.keyboard('{Enter}')

    expect(screen.getByRole('dialog')).toBeTruthy()
  })

  it('診断本文だけをscroll対象にしてfooter actionを固定領域へ置く', () => {
    renderIndicator()
    openDetails()

    const dialog = screen.getByRole('dialog')
    const layout = screen.getByTestId('setup-diagnostics-layout')
    const diagnostics = screen.getByLabelText('AIセットアップ診断情報')
    const footer = screen.getByRole('button', { name: '診断情報をコピー' }).closest('[data-slot="dialog-footer"]')

    expect(dialog.className).toContain('overflow-y-hidden')
    expect(layout.className).toContain('grid-rows-[auto_auto_minmax(0,1fr)_auto]')
    expect(layout.className).toContain('min-h-0')
    expect(diagnostics.className).toContain('min-h-0')
    expect(diagnostics.className).toContain('overflow-auto')
    expect(diagnostics.className).toContain('select-text')
    expect(dialog.querySelector('.min-h-5')).toBeNull()
    expect(footer).not.toBeNull()
    expect(footer?.contains(screen.getByRole('button', { name: 'アプリログを開く' }))).toBe(true)
  })

  it('run別診断本文を表示する', () => {
    renderIndicator()
    openDetails()

    const diagnostics = screen.getByLabelText('AIセットアップ診断情報')
    expect(diagnostics.textContent).toBe(serializeSetupDiagnostics(FAILED_STATES))
    expect(diagnostics.textContent).toContain('[shepherd]\nphase: failed')
    expect(diagnostics.textContent).toContain('error.message: invalid utf-8 sequence')
    expect(diagnostics.textContent).toContain('exit.code: 1')
    expect(diagnostics.textContent).toContain('- chromium: failed\n  error: network down')
  })

  it('診断情報のcopy成功を通知する', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    renderIndicator()
    openDetails()

    fireEvent.click(screen.getByRole('button', { name: '診断情報をコピー' }))

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(serializeSetupDiagnostics(FAILED_STATES)))
    expect(await screen.findByRole('button', { name: 'コピーしました' })).toBeTruthy()
    const successAnnouncements = screen.getAllByText('診断情報をコピーしました。')
    expect(successAnnouncements.every((element) => element.classList.contains('sr-only'))).toBe(true)
  })

  it('clipboard失敗時も本文を残し、手動copyを案内する', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('clipboard denied'))
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    renderIndicator()
    openDetails()

    fireEvent.click(screen.getByRole('button', { name: '診断情報をコピー' }))

    expect(await screen.findByText('コピーできませんでした。上の本文を選択して手動でコピーしてください。')).toBeTruthy()
    expect(screen.getByLabelText('AIセットアップ診断情報').textContent).toBe(serializeSetupDiagnostics(FAILED_STATES))
  })

  it('既存helperでアプリログを開く', async () => {
    renderIndicator()
    openDetails()

    fireEvent.click(screen.getByRole('button', { name: 'アプリログを開く' }))

    await waitFor(() => expect(openInFileManager).toHaveBeenCalledWith('C:/app/logs'))
  })

  it('失敗assetのtooltipを維持する', async () => {
    const user = userEvent.setup()
    renderIndicator()

    await user.hover(screen.getByText('chromium'))

    expect((await screen.findByRole('tooltip')).textContent).toContain('network down')
  })
})

describe('依存パックから入れた plugin の完了表示（#59）', () => {
  function renderWith(state: SetupState) {
    return render(
      createElement(
        SetupContext.Provider,
        { value: { states: { shepherd: state }, consentGiven: true, giveConsent: vi.fn(), installFromPack: vi.fn() } },
        createElement(SetupProgressIndicator),
      ),
    )
  }

  it('完了後も入れた plugin の名前と版を出し、閉じると消える', () => {
    renderWith({
      phase: 'completed',
      assets: {
        'onnx:haas-ja-v1.5-int8': { status: 'completed' },
        'plugin:duediligence@0.3.0': { status: 'completed' },
      },
    })
    const list = screen.getByRole('list', { name: '入れた plugin' })
    expect(list.textContent).toBe('plugin duediligence 0.3.0 を入れました。')
    fireEvent.click(screen.getByRole('button', { name: '閉じる' }))
    expect(screen.queryByRole('list', { name: '入れた plugin' })).toBeNull()
  })

  it('閉じた後に新しい run が始まったら、その run の完了でまた出す', () => {
    const tree = (state: SetupState) =>
      createElement(
        SetupContext.Provider,
        { value: { states: { shepherd: state }, consentGiven: true, giveConsent: vi.fn(), installFromPack: vi.fn() } },
        createElement(SetupProgressIndicator),
      )
    const first: SetupState = { phase: 'completed', assets: { 'plugin:duediligence@0.3.0': { status: 'completed' } } }
    const { rerender } = render(tree(first))
    fireEvent.click(screen.getByRole('button', { name: '閉じる' }))
    expect(screen.queryByRole('list', { name: '入れた plugin' })).toBeNull()

    rerender(tree({ phase: 'running', assets: {} }))
    rerender(tree({ phase: 'completed', assets: { 'plugin:alpha@1.0.0': { status: 'completed' } } }))
    expect(screen.getByRole('list', { name: '入れた plugin' }).textContent).toBe('plugin alpha 1.0.0 を入れました。')
  })

  it('plugin を入れていない完了（通常のセットアップ）では何も出さない', () => {
    const { container } = renderWith({ phase: 'completed', assets: { 'onnx:haas-ja-v1.5-int8': { status: 'completed' } } })
    expect(container.innerHTML).toBe('')
  })
})
