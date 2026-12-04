// おすすめ操作（プリセット）由来のターンが、いま画面のどの局面にいるかを **遷移表 1 枚** で
// 持つ（#1925）。
//
// 最初の実装（PR #1964）は、この局面を 2 通りの書き方で記録していた（silent サジェストは
// showBlock の boolean 引数、即時実行型は JSX の onClick で state を直書き）。さらに「自由入力欄を
// 戻す」判断が応答完了・送信・戻る・停止の 4 箇所へ散り、全体を見渡す一覧が無かった。
// 3 種類目の入口や 5 つ目の終了経路（タイムアウト等）を足す人が 1 箇所書き忘れると、
// **自由入力欄が二度と出てこない会話**が生まれる。壊れても画面はそれらしく動くので
// 気づけない。
//
// そこで「何が起きたか」（LaunchEvent）と「次はどの局面か」（Situation）の対応を下の表へ集め、
// 呼び出し側は出来事を宣言するだけにする。終了経路を足す人は列を 1 つ増やすだけでよく、
// 行を埋め忘れれば型検査が落ちる。

/** プリセット由来のターンの局面。この値を持たない会話 ＝ 自由入力できる通常状態。 */
export type Launch = {
  // composing = 専用ランチャーで必要事項を集めている（実行前。「戻る」で取りやめられる）
  // running   = 実行中（取りやめではなく「生成を停止」に切り替わる）
  phase: "composing" | "running"
  // 「戻る」専用のスナップショット。プリセット選択の直前へ戻すためだけに持つ
  // （composer 制御にも戻るボタンの有無にも使わない。名前が示す用途 1 つに閉じる）。
  undo: { draft: string; title: string }
}

/** 局面を動かす出来事。終了経路を増やすときはここに 1 つ足して表を埋める。 */
export type LaunchEvent =
  // おすすめ操作の押下。draft は選択直前のチャット下書き（「戻る」で復元する）。
  | { kind: "launch"; draft: string }
  // ターンの起動（ランチャーからの送信・即時実行型の送信）。
  | { kind: "run" }
  // 1 回の応答の終了。正常終了・確認質問・失敗のいずれも同じ「区切り」として扱う。
  | { kind: "settle" }
  // 実行の停止、および起動できなかったプリセットの取り消し。
  | { kind: "abort" }
  // 実行前の「戻る」。
  | { kind: "back" }

// 局面。"idle" は launch を持たない状態（自由入力欄が出ている）。
type Situation = "idle" | Launch["phase"]

// 遷移表。行 = 現在の局面、列 = 出来事、値 = 次の局面。
// "idle" へ落ちる列がそのまま「自由入力欄が戻る経路」の一覧になる。
// 実際には起きない組み合わせ（実行中の launch / back など。おすすめ操作はターンが 1 つでも
// 積まれると描画されず、「戻る」は実行前にしか出ない）も埋めて総関数にしてある。
const NEXT: Record<Situation, Record<LaunchEvent["kind"], Situation>> = {
  idle: { launch: "composing", run: "idle", settle: "idle", abort: "idle", back: "idle" },
  composing: { launch: "composing", run: "running", settle: "idle", abort: "idle", back: "idle" },
  running: { launch: "composing", run: "running", settle: "idle", abort: "idle", back: "idle" },
}

/**
 * 遷移が読み書きする会話の最小形。型の正本は ai-agent-panel の Chat で、
 * ここは「局面の遷移が触るのはこの 3 つだけ」を型で示す。
 */
export type LaunchChat = {
  title: string
  turns: readonly unknown[]
  launch?: Launch
}

/**
 * 出来事を 1 つ適用した会話を返す。呼び出し側は「何が起きたか」だけを宣言し、
 * 「自由入力欄を戻すか」は表が決める。
 */
export function reduceLaunch<S extends LaunchChat>(chat: S, event: LaunchEvent): S {
  const next = NEXT[chat.launch?.phase ?? "idle"][event.kind]
  // ジェネリクスのスプレッド更新は S を保てないため、パッチの合成でだけキャストする。
  return { ...chat, ...patchFor(chat, event, next) } as S
}

function patchFor(chat: LaunchChat, event: LaunchEvent, next: Situation): Partial<LaunchChat> {
  if (next !== "idle") {
    // undo が指すのは常に「プリセット選択の直前」。ランチャー間の内部遷移（カード → カード）で
    // 取り直さないので、どこまで進んでも「戻る」は最初の 1 手前へ戻る。
    const undo = event.kind === "launch" ? { draft: event.draft, title: chat.title } : chat.launch?.undo
    // undo 無しで局面へ入れるのは launch だけ（run は launch を経た後にしか起きない）。
    return undo ? { launch: { phase: next, undo } } : {}
  }
  // 「戻る」はプリセット選択そのものの取り消しなので、選択で積んだターンと変わったタイトルも戻す。
  // 下書きの復元は入力欄の持ち主（ai-agent-panel）が undo.draft を読んで行う。
  return event.kind === "back" && chat.launch
    ? { launch: undefined, title: chat.launch.undo.title, turns: [] }
    : { launch: undefined }
}
