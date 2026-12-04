/** OS のファイルドラッグだけを識別する。文字列・URL は通常の編集操作に残す。 */
export function isFileDrag(data: Pick<DataTransfer, 'types'>): boolean {
  return Array.from(data.types).includes('Files')
}

/** WebView が対象外のファイルを開いてアプリから遷移することを防ぐ。 */
export function installFileDropNavigationGuard(target: Window = window): () => void {
  const preventNavigation = (event: DragEvent) => {
    if (!event.dataTransfer || !isFileDrag(event.dataTransfer)) return
    if (!event.defaultPrevented) event.dataTransfer.dropEffect = 'none'
    event.preventDefault()
  }
  target.addEventListener('dragover', preventNavigation)
  target.addEventListener('drop', preventNavigation)
  return () => {
    target.removeEventListener('dragover', preventNavigation)
    target.removeEventListener('drop', preventNavigation)
  }
}
