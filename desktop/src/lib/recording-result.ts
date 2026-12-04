import { readProjectFile } from './project-files'

/** Read the existing success record without acquiring a session lock. */
export async function recordingHasMinutes(projectDir: string, sessionTs: string): Promise<boolean> {
  if (!/^\d{8}-\d{6}$/.test(sessionTs)) return false
  try {
    const text = await readProjectFile(projectDir, `.doggies/sessions/${sessionTs}/.post-meeting-result.json`)
    const result: unknown = JSON.parse(text)
    if (!result || typeof result !== 'object' || !('minutes_rel' in result)) return false
    const path = result.minutes_rel
    if (typeof path !== 'string' || !path || path.startsWith('/') || path.includes('\\') ||
        path.split('/').some((part) => !part || part === '.' || part === '..' || part.includes(':'))) return false
    await readProjectFile(projectDir, path)
    return true
  } catch {
    return false
  }
}
