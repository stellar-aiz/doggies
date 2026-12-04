import { fireEvent, screen } from "@testing-library/react"

// MarkdownDoc（#1466）は既定で折りたたまれているため、本文を観測するテストは先に開く。
// 見出し（ファイル名）がトグルボタンのアクセシブル名になっている。
export async function expandDoc(filename: string | RegExp) {
  fireEvent.click(await screen.findByRole("button", { name: filename }))
}
