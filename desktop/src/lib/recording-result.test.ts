import { describe, expect, it, vi } from 'vitest'
import { recordingHasMinutes } from './recording-result'
import { readProjectFile } from './project-files'

vi.mock('./project-files', () => ({ readProjectFile: vi.fn() }))
const read = vi.mocked(readProjectFile)

describe('recordingHasMinutes', () => {
  it('requires a valid result and a readable project file', async () => {
    read.mockReset().mockResolvedValueOnce('{"minutes_rel":"1_Communication/Minutes/a.md"}').mockResolvedValueOnce('minutes')
    expect(await recordingHasMinutes('/project', '20261103-100751')).toBe(true)
    expect(read).toHaveBeenLastCalledWith('/project', '1_Communication/Minutes/a.md')
  })

  it.each(['{}', 'broken', '{"error_kind":"failed"}', '{"minutes_rel":"../other.md"}', '{"minutes_rel":"C:/other.md"}'])(
    'does not treat %s as success', async (contents) => {
      read.mockReset().mockResolvedValue(contents)
      expect(await recordingHasMinutes('/project', '20261103-100751')).toBe(false)
      expect(read).toHaveBeenCalledTimes(1)
    })

  it('keeps waiting when the result or the referenced file is missing', async () => {
    read.mockReset().mockRejectedValueOnce(new Error('missing'))
    expect(await recordingHasMinutes('/project', '20261103-100751')).toBe(false)
    read.mockReset().mockResolvedValueOnce('{"minutes_rel":"a.md"}').mockRejectedValueOnce(new Error('missing'))
    expect(await recordingHasMinutes('/project', '20261103-100751')).toBe(false)
  })
})
