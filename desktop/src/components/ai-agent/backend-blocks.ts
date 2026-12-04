import type { ResponseBlock } from "@/components/ai-agent/response-blocks"

// バックエンドターン（work）完了時の描画ブロックを導く。
// 明示の completionBlock があればそれを、無ければ応答本文をそのまま描画する。
// 成果物の提示は返答文中のパスリンク（markdown-text）が担うので、ここは推測を持たない（#1953）。
// ai-agent-panel の sendText・中断ターンの再開（resumeInterrupted、#1302）・journal からの
// 復元（#1417）で共有する。
// ルーチンの作成は完了ブロックを渡さなくなった（#3389）ので、作成のターンは応答本文を
// そのまま描く。逆質問だけで終わったターンの本文も消えない（#1392）。
export function deriveBackendBlocks(completionBlock: ResponseBlock | undefined, reply: string): ResponseBlock[] {
  if (completionBlock) return [completionBlock]
  return [{ type: "markdown", text: reply }]
}
