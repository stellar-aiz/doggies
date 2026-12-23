import { readProjectFile } from './project-files'

/** Read the existing success record without acquiring a session lock. */
export async function recordingHasMinutes(projectDir: string, sessionTs: string): Promise<boolean> {
  return !!(await readRecordingMinutes(projectDir, sessionTs))
}

export async function readRecordingMinutes(projectDir: string, sessionTs: string) {
  if (!/^\d{8}-\d{6}$/.test(sessionTs)) return null
  try {
    const text = await readProjectFile(projectDir, `.doggies/sessions/${sessionTs}/.post-meeting-result.json`)
    const result: unknown = JSON.parse(text)
    if (!result || typeof result !== 'object' || !('minutes_rel' in result)) return null
    const path = result.minutes_rel
    if (typeof path !== 'string' || !path || path.startsWith('/') || path.includes('\\') ||
        path.split('/').some((part) => !part || part === '.' || part === '..' || part.includes(':'))) return null
    return { path: projectDir + '/' + path, text: await readProjectFile(projectDir, path) }
  } catch {
    return null
  }
}
