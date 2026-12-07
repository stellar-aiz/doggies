import { describe, expect, it } from 'vitest'
import { isSupportedMeetingUrl } from './meeting-url'

describe('isSupportedMeetingUrl', () => {
  it.each([
    'https://teams.microsoft.com/l/meetup-join/abc',
    'https://teams.live.com/meet/123?p=abc',
    'https://meet.google.com/abc-defg-hij',
  ])('対応: %s', (url) => {
    expect(isSupportedMeetingUrl(url)).toBe(true)
  })

  it.each([
    'https://zoom.us/j/123456789',
    'https://example.com/meet/abc',
    'not a url',
    '',
    // ホスト名ではなくパスにだけ含まれるものは対応しない（CLI と同じ）
    'https://example.com/teams.microsoft.com',
    // スキームが無い URL は CLI でもホスト名が取れず対応しない
    'teams.microsoft.com/l/meetup-join/abc',
  ])('非対応: %s', (url) => {
    expect(isSupportedMeetingUrl(url)).toBe(false)
  })

  it('CLI と同じ前処理: ホスト名の大文字・前後の空白・末尾の改行や制御文字を許す', () => {
    expect(isSupportedMeetingUrl('https://Teams.Microsoft.COM/l/x')).toBe(true)
    expect(isSupportedMeetingUrl('  https://meet.google.com/abc-defg-hij  ')).toBe(true)
    expect(isSupportedMeetingUrl('https://teams.live.com/meet/1?p=a\n')).toBe(true)
    expect(isSupportedMeetingUrl('https://meet.google.com/abc\u001b[27;2;13~')).toBe(true)
  })
})
