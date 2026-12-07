// 「オンラインで参加」で扱える会議 URL の判定。
// CLI（`commands/shepherd/browser.py` の `TeamsSession.matches` / `GoogleMeetSession.matches`）と同じく、
// ホスト名が次のどれかを「含む」かで決める。CLI は URL を `sanitize_meeting_url`
// （前後の空白を除き、最初の制御文字以降を捨てる）してから判定するので、ここでも同じ前処理をする。
export const SUPPORTED_MEETING_HOSTS = ['teams.microsoft.com', 'teams.live.com', 'meet.google.com']

// eslint-disable-next-line no-control-regex
const CONTROL_CHAR = /[\x00-\x1f\x7f]/

export function isSupportedMeetingUrl(url: string): boolean {
  const cleaned = url.trim().split(CONTROL_CHAR, 1)[0]
  try {
    const host = new URL(cleaned).hostname.toLowerCase()
    return SUPPORTED_MEETING_HOSTS.some((h) => host.includes(h))
  } catch {
    return false
  }
}
