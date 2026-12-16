"""確認事項の答えがありそうな未読の議事録を、検索語で選ぶ（LLM 不使用、読み取り専用、Issue #289）。

``catchup_minutes.select`` が期間か件数で外した議事録だけを、案件内で文字列検索する。日付の無い議事録は対象にしない。
何件まで加えるかと、入力の上限に収まるか（``fits``）は呼び出し側が与える。

- 一致は、全角半角と大文字小文字をそろえた部分一致。1 文字以下の語は捨て、1 つの問いで使うのは ``TERMS`` 語まで
- 1 件ずつ、まだ資料が当たっていない問いに多く一致するもの、一致した語の種類が多いもの、日付が新しいもの、パスの順に
  採る。同じ資料と検索語なら、いつ選んでも同じ結果になる
- 加えると入力の上限を超えるものは飛ばし、次に収まるものを探す
- 一致しても加えなかったもの、読めなかったものは、理由の名前と一緒にすべて返す。ログには書かない。検索語は返さない
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from doggies.commands.doberman import minutes_files
from doggies.commands.doberman.catchup_minutes import NotSelected, Selection
from doggies.domain.doberman.catchup import Item, Source
from doggies.domain.doberman.tag import date_from_name

#: 1 つの問いで使う検索語の数の上限。
TERMS = 3


@dataclass(frozen=True)
class Followup:
    #: ``added``・``no_terms``（使える検索語が無い）・``no_match``（一致なし）・``too_large``（一致したが、どれも
    #: 入力の上限に収まらない）。探す前に終わった理由（no_candidates・no_questions）は呼び出し側が置く
    outcome: str
    added: tuple[Source, ...] = ()  # 採った順
    skipped: tuple[NotSelected, ...] = ()  # reason は over_limit・too_large・unreadable

    @property
    def unreadable(self) -> bool:
        return any(item.reason == "unreadable" for item in self.skipped)


def candidates(selection: Selection) -> list[str]:
    """まだ LLM に渡していない、日付のある議事録のパス。"""
    return [item.path for item in selection.not_selected if item.reason in ("out_of_range", "over_limit")]


def search(
    project: Path,
    paths: Sequence[str],
    questions: Sequence[Item],
    *,
    limit: int,
    fits: Callable[[Sequence[Source]], bool],
) -> Followup:
    """``paths`` から、``questions`` の検索語に一致する議事録を最大 ``limit`` 件選ぶ。"""
    wanted = [terms for question in questions if (terms := _terms(question.search_terms))]
    if not wanted:
        return Followup("no_terms")
    matched: list[tuple[Source, set[int], set[str]]] = []
    skipped: list[NotSelected] = []
    for path in sorted(paths):
        try:
            text, version = minutes_files.read_checked(project, path)
        except minutes_files.SourceUnreadable as exc:
            skipped.append(NotSelected(path, "unreadable", exc.reason))
            continue
        body = _normalize(text)
        hits = {number: found for number, terms in enumerate(wanted) if (found := {t for t in terms if t in body})}
        if hits:
            source = Source(path, date_from_name(Path(path).name) or "", text, version)
            matched.append((source, set(hits), set().union(*hits.values())))
    matched.sort(key=lambda item: item[0].date, reverse=True)  # 安定なので、同じ日時はパスの順のまま

    added: list[Source] = []
    answered: set[int] = set()
    while matched and len(added) < limit:
        # max は同じ点なら先のもの（日付が新しく、パスが先）を返す。
        best = max(matched, key=lambda item: (len(item[1] - answered), len(item[2])))
        matched.remove(best)
        source, numbers, _ = best
        if fits([*added, source]):
            added.append(source)
            answered |= numbers
        else:
            skipped.append(NotSelected(source.path, "too_large"))
    skipped += [NotSelected(source.path, "over_limit") for source, *_ in matched]
    if added:
        outcome = "added"
    else:
        outcome = "too_large" if any(item.reason == "too_large" for item in skipped) else "no_match"
    return Followup(outcome, tuple(added), tuple(skipped))


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _terms(values: Sequence[str]) -> list[str]:
    terms = dict.fromkeys(_normalize(value).strip() for value in values)
    return [term for term in terms if len(term) > 1][:TERMS]
