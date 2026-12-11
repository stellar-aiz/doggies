// spawnDoggies/getCoreVersion の dev/prod 分岐（#953）を検証する。配布ビルド
// （import.meta.env.DEV === false）ではエンドユーザー環境に uv/Python ソース
// ツリーが無いため、同梱した doggies core（`resources` として組み込んだ PyInstaller
// onedir ツリー、#1657）を直接起動する経路に切り替わることの裏付け。
//
// #1657 まではこの経路が Tauri sidecar（externalBin の単一バイナリ）で、ファイル名も
// doggies-sidecar.test.ts だった。onedir はディレクトリツリーなので sidecar には載らない。
import { describe, expect, it, vi, afterEach } from 'vitest'
import { Command } from '@tauri-apps/plugin-shell'
import JSON5 from 'json5'
import { resolveSecretEnv } from './secrets'
import { spawnDoggies, getCoreVersion, BUNDLED_CORE_COMMAND, __testing } from './doggies'

vi.mock('./secrets', () => ({ resolveSecretEnv: vi.fn() }))

vi.mock('@tauri-apps/plugin-shell', () => {
  const fakeCommand = {
    stdout: { on: vi.fn() },
    stderr: { on: vi.fn() },
    on: vi.fn(),
    spawn: vi.fn().mockResolvedValue({}),
    execute: vi.fn().mockResolvedValue({ code: 0, signal: null, stdout: 'doggies, version 0.3.1\n', stderr: '' }),
  }
  return {
    Command: {
      create: vi.fn().mockReturnValue(fakeCommand),
      sidecar: vi.fn().mockReturnValue(fakeCommand),
    },
  }
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.mocked(resolveSecretEnv).mockReset()
  vi.mocked(Command.create).mockClear()
  // getCoreVersion はモジュールスコープでメモ化されるため（#953 simplify）、
  // テスト間で cache が残ると DEV=true/false 双方の分岐を検証できなくなる。
  __testing.resetCoreVersionCache()
})

// 秘密ではない child_id（#2954）だけは、どの子にも渡る。
const CHILD_ID_ONLY = { DOGGIES_DESKTOP_CHILD_ID: expect.any(String) }

describe('spawnDoggies の dev/prod 分岐', () => {
  it('DEV=false では同梱 core の scope 名で Command.create する', async () => {
    vi.stubEnv('DEV', false)
    vi.mocked(resolveSecretEnv).mockResolvedValue({})

    await spawnDoggies({ repoRoot: '/repo', args: ['list-projects', '/org', '--json'], secretCapabilities: [], onEvent: vi.fn() })

    expect(Command.create).toHaveBeenCalledWith(BUNDLED_CORE_COMMAND, ['list-projects', '/org', '--json'], { env: CHILD_ID_ONLY })
    // sidecar 経路は #1657 で撤去済み（onedir はディレクトリツリーなので載らない）。
    expect(Command.sidecar).not.toHaveBeenCalled()
  })
})

describe('getCoreVersion', () => {
  it('DEV=true では uv run 経由で --version を取得する', async () => {
    vi.stubEnv('DEV', true)

    const version = await getCoreVersion('/repo')

    expect(Command.create).toHaveBeenCalledWith('exec-doggies', ['run', '--project', '/repo', 'doggies', '--version'])
    expect(version).toBe('doggies, version 0.3.1')
  })

  it('DEV=false では同梱 core 経由で --version を取得する', async () => {
    vi.stubEnv('DEV', false)

    const version = await getCoreVersion('/repo')

    expect(Command.create).toHaveBeenCalledWith(BUNDLED_CORE_COMMAND, ['--version'])
    expect(version).toBe('doggies, version 0.3.1')
  })
})

// capabilities の shell scope は、この scope 名の実体パス（`$RESOURCE/doggies-core/doggies`）を
// 宣言する唯一の場所である。JS の綴りと食い違うと ACL が「not allowed」で弾くが、それが
// 表に出るのは**配布ビルドだけ**（dev は uv 経路なので通る）で、CI も v* タグを打つまで
// 気づけない。名前の一致だけはここで機械的に押さえる（#1657）。
describe('capabilities の shell scope', () => {
  const CAPABILITIES = import.meta.glob('../../src-tauri/capabilities/doggies-core-*.json', {
    query: '?raw',
    import: 'default',
    eager: true,
  }) as Record<string, string>

  it('macOS/linux と windows の両系統を宣言している', () => {
    const platforms = Object.values(CAPABILITIES).flatMap(
      (raw) => (JSON.parse(raw) as { platforms: string[] }).platforms,
    )
    expect(platforms.sort()).toEqual(['linux', 'macOS', 'windows'])
  })

  // MSI インストーラの表示言語は日本語にしておく（#1727 の決定）。利用者は社内の日本語話者で、
  // ここは**好みの選択**である —— かつては違った。#1657 の onedir 化当時は同梱物に非 ASCII の
  // ファイル名があり、既定 en-US の code page 1252 に格納できず light.exe が error LGHT0311 で
  // 落ちたため、ja-JP（932）が唯一作れる選択だった。その制約は #1725 の ASCII 化で消え、
  // #1727 が en-US で MSI を作れることを実機で確認している（desktop-release.yml の冒頭コメントに
  // run URL と実測値）。したがって表示言語の方針が変われば、この値も期待値も変えてよい。
  // 固定する意味は、好みの選択が**無自覚に**変わるのを止めることだけ（asset 名が
  // `..._x64_ja-JP.msi` → `..._x64_en-US.msi` に変わるので、配布側にも波及する）。
  it('MSI の locale は ja-JP（表示言語として選んだ値。#1727）', async () => {
    // #1744 で webviewInstallMode の判断理由をコメントで残すため .json → .json5 化した
    // （strict JSON はコメントを持てない）。json5 でパースする。
    const raw = (await import('../../src-tauri/tauri.conf.json5?raw')).default as string
    const conf = JSON5.parse(raw) as { bundle: { windows: { wix?: { language?: string[] } } } }
    expect(conf.bundle.windows.wix?.language).toEqual(['ja-JP'])
  })

  // NSIS インストーラ（*-x64-setup.exe）は日本語と英語から選べる（#71 の決定）。先頭の日本語は、
  // Windows の表示言語が一覧に無いときの既定になる。言語を選ぶ画面を無自覚に消さないよう固定する。
  it('NSIS は日本語と英語から選べる（#71）', async () => {
    const raw = (await import('../../src-tauri/tauri.conf.json5?raw')).default as string
    const conf = JSON5.parse(raw) as {
      bundle: { windows: { nsis?: { languages?: string[]; displayLanguageSelector?: boolean } } }
    }
    expect(conf.bundle.windows.nsis?.languages).toEqual(['Japanese', 'English'])
    expect(conf.bundle.windows.nsis?.displayLanguageSelector).toBe(true)
  })

  it.each(Object.entries(CAPABILITIES))('%s が JS と同じ scope 名を許可する', (_path, raw) => {
    const capability = JSON.parse(raw) as {
      permissions: ({ identifier: string; allow: { name: string; cmd: string }[] } | string)[]
    }
    const scopes = capability.permissions.filter((p) => typeof p !== 'string')

    // execute（getCoreVersion）と spawn（spawnDoggies）の両方が要る。
    expect(scopes.map((s) => s.identifier).sort()).toEqual(['shell:allow-execute', 'shell:allow-spawn'])
    for (const scope of scopes) {
      expect(scope.allow.map((a) => a.name)).toEqual([BUNDLED_CORE_COMMAND])
      // resources の同梱先（tauri.conf.json の `"binaries/doggies": "doggies-core"`）を指すこと。
      expect(scope.allow[0].cmd).toMatch(/^\$RESOURCE\/doggies-core\/doggies(\.exe)?$/)
    }
  })
})
