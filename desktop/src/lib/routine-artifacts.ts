// 作業支援AI（ハスキー）のルーチンの定義の発見（#1160 = #1132 J7、#3381）。
//
// ルーチンは 3_Work/Routine/{routine_name}/SKILL.md（ユーザーが書く定型作業の手順書）を
// 契約とする（core/dogs/husky/chat.md）。定義のフォルダは仕事のやり方だけを持ち、実行は
// ふつうの作業フォルダで行う。実行の結果は Husky の完了報告の末尾のパスから開く（#1953）ので、
// ここは定義の在り処を探すだけで、実行結果は探さない。
// wire（turn_completed = text のみ）には定義のパスが乗らないため、UI が FS を直読して
// 状態同期する（medium 思想 = 状態は FS が正）。
//
// 並びは名前の昇順。名前はスキルの名前と同じ規則（src/doggies/assets.py の SKILL_LEAF_RE、
// domain/doberman/work_tag.py の ROUTINE_NAME）で、スキルへ昇格するときにそのまま使える。

import { listTree, type TreeNode } from './tree'

const WORK_ROOT = '3_Work'
const ROUTINE_ROOT = 'Routine'
const DEFINITION = 'SKILL.md'
// 半角英数字と `_`・`-` の 64 字まで、先頭は英数字。
const ROUTINE_NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/

/**
 * ルーチンの定義の在り処だけを持つ。**本文は持たない**（#1919）。本文の所有者は useProjectFile
 * 1 つに寄せたので、走査が本文の写しを配ると所有者が再び増える。
 */
export type RoutineCandidate = {
  /** ルーチンの名前（= フォルダ名。例: `interview-summary`）。 */
  name: string
  /** SKILL.md のプロジェクト相対パス。 */
  path: string
}

export type RoutineScan = {
  /** 実行可能な候補（名前が規則に合うフォルダの `SKILL.md`）。名前の昇順。 */
  candidates: RoutineCandidate[]
  /**
   * 規則に合わず候補にできなかった定義のプロジェクト相対パス（#1389）。UI が警告として名指しする。
   * フォルダ名が規則に合わない `SKILL.md` と、`Routine/` の直下に置かれた `.md` の 2 種類。
   */
  misnamed: string[]
}

type Opts = { repoRoot: string; projectDir: string }

// 指定フォルダ名の子ノード配列を返す（無ければ空）。
function childrenOf(nodes: TreeNode[], name: string): TreeNode[] {
  return nodes.find((n) => n.type === 'folder' && n.name === name)?.children ?? []
}

/**
 * `3_Work/Routine/*\/SKILL.md` を走査し、ルーチンの定義を名前の昇順に列挙する。
 * folder-picker の候補一覧に使う（#1160）。
 *
 * 規則に合わない定義を黙って捨てると「ファイルが在るのに UI が無いと言う」沈黙になるため、
 * 弾いた事実を `misnamed` として返して呼び出し側が名指しで警告できるようにする（#1389）。
 * 旧形式（作業フォルダの指示書）は走査しない。候補にも警告にもしない（#3381）。
 */
export async function findRoutineCandidates(opts: Opts): Promise<RoutineScan> {
  const tree = await listTree(opts)
  const entries = [...childrenOf(childrenOf(tree, WORK_ROOT), ROUTINE_ROOT)].sort((a, b) =>
    a.name < b.name ? -1 : a.name > b.name ? 1 : 0
  )
  const candidates: RoutineCandidate[] = []
  const misnamed: string[] = []
  for (const entry of entries) {
    const path = `${WORK_ROOT}/${ROUTINE_ROOT}/${entry.name}`
    if (entry.type === 'file') {
      if (entry.name.endsWith('.md')) misnamed.push(path)
      continue
    }
    if (!(entry.children ?? []).some((n) => n.type === 'file' && n.name === DEFINITION)) continue
    if (ROUTINE_NAME.test(entry.name)) candidates.push({ name: entry.name, path: `${path}/${DEFINITION}` })
    else misnamed.push(`${path}/${DEFINITION}`)
  }
  return { candidates, misnamed }
}
