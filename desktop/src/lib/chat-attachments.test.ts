import { describe, expect, it } from 'vitest'
import { attachmentName, checkDraftLimit, clipboardFiles, importedPrompt, promptWithAttachments, splitAttachmentPrompt, type DraftAttachment } from './chat-attachments'

const file = (name: string, bytes: number, type = 'text/plain') => new File([new Uint8Array(bytes)], name, { type })

describe('chat attachments', () => {
  it('reads file clipboard items when the files list is empty', () => {
    const image = file('clipboard.png', 3, 'image/png')
    const item = { kind: 'file', getAsFile: () => image } as DataTransferItem
    expect(clipboardFiles({ files: [] as unknown as FileList, items: [item] as unknown as DataTransferItemList })).toEqual([image])
    expect(clipboardFiles({ files: [image] as unknown as FileList, items: [item] as unknown as DataTransferItemList })).toEqual([image])
  })
  it('keeps the visible request separate from paths after journal restoration', () => {
    const prompt = importedPrompt('', ['/project/2_Data/context.md'], [{
      id: 'id', relPath: '2_Data/ChatAttachments/id/図.png', name: '図.png', mime: 'image/png', bytes: 8,
    }])
    expect(splitAttachmentPrompt(prompt)).toEqual({
      text: '添付資料の内容を確認してください。',
      paths: ['/project/2_Data/context.md', '2_Data/ChatAttachments/id/図.png'],
    })
    expect(splitAttachmentPrompt('普通の依頼')).toEqual({ text: '普通の依頼', paths: [] })
  })
  it('lists tree paths only when there are any, and splits them back', () => {
    expect(promptWithAttachments('依頼', [])).toBe('依頼')
    const prompt = promptWithAttachments('依頼', ['0_KeyContext/charter.md', '2_Data/a.md'])
    expect(prompt).toBe('依頼\n\n対象パス:\n- 0_KeyContext/charter.md\n- 2_Data/a.md')
    expect(splitAttachmentPrompt(prompt)).toEqual({ text: '依頼', paths: ['0_KeyContext/charter.md', '2_Data/a.md'] })
  })

  it.each([...Array.from({ length: 32 }, (_, code) => code), 127])('rejects control character %i in a file name', (code) => {
    expect(() => attachmentName(file(`report${String.fromCharCode(code)}.txt`, 1))).toThrow('invalid_file_name')
  })

  it('preserves valid Japanese file names', () => {
    expect(attachmentName(file('資料 2026.txt', 1))).toBe('資料 2026.txt')
  })

  it('rejects oversize and unsupported files before transfer', () => {
    expect(() => checkDraftLimit([], [file('empty.txt', 0)])).toThrow('attachment_size_out_of_range')
    expect(() => checkDraftLimit([], Array.from({ length: 3 }, (_, i) => file(`${i}.txt`, 17 * 1024 * 1024)))).toThrow('attachment_total_size_exceeded')
    expect(() => checkDraftLimit([], [file('large.pdf', 20 * 1024 * 1024 + 1)])).toThrow('attachment_size_out_of_range')
    expect(() => checkDraftLimit([], [file('script.exe', 1)])).toThrow('unsupported_file_type')
    expect(attachmentName(file('', 1, 'image/png'))).toBe('clipboard.png')
    const entries: DraftAttachment[] = Array.from({ length: 10 }, (_, i) => ({ id: String(i), file: file(`${i}.txt`, 1), status: 'saved' }))
    expect(() => checkDraftLimit(entries, [file('extra.txt', 1)])).toThrow('attachment_count_exceeded')
  })
})
