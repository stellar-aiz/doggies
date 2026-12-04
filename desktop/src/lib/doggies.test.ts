// LineBuffer は spawnDoggies から直接 export していないため、モジュール内部の
// 挙動を spawnDoggies 経由ではなく、同じロジックを再実装せず検証するために
// export しておく必要がある。ここではテスト専用に re-export した内部クラスを使う。
import { describe, expect, it } from 'vitest'
import { __testing } from './doggies'

describe('LineBuffer', () => {
  it('chunkが1行ずつ届く場合、そのまま1行ずつ通知する', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a":1}\n', (line) => lines.push(line))
    buffer.push('{"a":2}\n', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":1}', '{"a":2}'])
  })

  it('複数行が1 chunkにまとまって届いても行ごとに分解する', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a":1}\n{"a":2}\n{"a":3}\n', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":1}', '{"a":2}', '{"a":3}'])
  })

  it('1行が複数chunkに分割されて届いても、改行が来るまで結合して待つ', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a":1', (line) => lines.push(line))
    expect(lines).toEqual([])
    buffer.push('23}\n', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":123}'])
  })

  it('flush() は末尾の改行無し行を通知する（プロセス終了時の残データ）', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a":1}\n{"a":2}', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":1}'])
    buffer.flush((line) => lines.push(line))
    expect(lines).toEqual(['{"a":1}', '{"a":2}'])
  })

  it('改行を含まない小さいchunkが連続しても、最後に改行が来れば1行として結合される', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a"', (line) => lines.push(line))
    buffer.push(':1', (line) => lines.push(line))
    buffer.push('23}', (line) => lines.push(line))
    expect(lines).toEqual([])
    buffer.push('\n', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":123}'])
  })

  it('空行は通知しない', () => {
    const lines: string[] = []
    const buffer = new __testing.LineBuffer()
    buffer.push('{"a":1}\n\n{"a":2}\n', (line) => lines.push(line))
    expect(lines).toEqual(['{"a":1}', '{"a":2}'])
  })
})
