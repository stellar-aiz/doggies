"""案件の原点と現在地を把握するための議事録の選定（LLM 不使用、読み取り専用、Issue #272）。

選び方は 2 つ。``select`` は期間で選び、``search`` は確認事項の答えがありそうな未読の議事録を足す。どちらも、読む
議事録を同じ並びの ``Selection`` で返す。

``select``: 最古の日付からと最新の日付までの、それぞれ ``days`` 日間（両端を含む）から最大 ``limit`` 件を選ぶ。
日数と件数は呼び出し側が与える。確認台帳・更新案の台帳は読まず、書かない。実行日も使わないので、同じ議事録と
読み取り結果ならいつ実行しても同じ結果になる。

- 期間は本文を読む前に、名前の日付（``date_from_name``）だけで決める。読めない資料があっても動かさない
- 読めた候補が ``limit`` 件以下なら全件。超えるなら最初と最後を確保し、その間を日数で等分した地点に最も近い
  未選定の 1 件を古い順に採る（等距離なら先のもの）。期間の間で枠を融通しない
- 並びは日付、時刻（無いものが先）、ファイル名、project 相対パスの順
- 中を一覧できないフォルダがあれば、その中の日付は分からないので、期間の起点も確かでない。読めた範囲で選び、
  ``unreadable_folder`` として返す
- 選んだ議事録は、原文と本文の版を同じ 1 回の読み取りから ``Source`` で返す（``catchup.generate`` にそのまま渡す）
- 選ばなかった資料は、理由の名前（``NotSelected.reason``）と一緒にすべて返す。ログには書かない（呼び出し側が
  戻り値から残す）

``search``（Issue #289）: 期間か件数で外れた議事録だけを、検索語で探す。日付の無い議事録は対象にしない。何件まで
足すかと、入力の上限に収まるか（``fits``）は呼び出し側が与える。

- 一致は、全角半角と大文字小文字をそろえた部分一致。1 文字以下の語は捨て、1 つの問いで使うのは ``TERMS`` 語まで
- 1 件ずつ、まだ資料が当たっていない問いに多く一致するもの、一致した語の種類が多いもの、日付が新しいもの、パスの順に
  採る。同じ資料と検索語なら、いつ選んでも同じ結果になる
- 足すと入力の上限を超えるものは飛ばし、次に収まるものを探す
- 一致しても足さなかったもの、読めなかったものは、理由の名前と一緒にすべて返す。検索語は返さない
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from doggies.commands.doberman import minutes_files
from doggies.domain.doberman.catchup import Item, Source
from doggies.domain.doberman.tag import date_from_name

#: ``search`` が 1 つの問いで使う検索語の数の上限。
TERMS = 3


@dataclass(frozen=True)
class NotSelected:
    path: str  # project 相対（posix）。unreadable_folder はフォルダ
    reason: str  # "undated" | "out_of_range" | "over_limit" | "unreadable" | "unreadable_folder"
    detail: str | None = None  # unreadable（minutes_files.SourceUnreadable）・unreadable_folder の理由の名前


@dataclass(frozen=True)
class Selection:
    selected: tuple[Source, ...]  # 古い順
    not_selected: tuple[NotSelected, ...]

    @property
    def status(self) -> str:
        """``no_minutes``（日付のある議事録が無い）・``all_unreadable``・``partially_unreadable``・``ok``。"""
        unreadable = any(item.reason in ("unreadable", "unreadable_folder") for item in self.not_selected)
        if not self.selected:
            return "all_unreadable" if unreadable else "no_minutes"
        return "partially_unreadable" if unreadable else "ok"

    @property
    def unread(self) -> tuple[str, ...]:
        """期間か件数で外れた、まだ読ませていない議事録のパス。"""
        return tuple(item.path for item in self.not_selected if item.reason in ("out_of_range", "over_limit"))


@dataclass(frozen=True)
class Followup:
    """``search`` の結果。"""

    #: ``added``・``no_candidates``（未読が無い）・``no_questions``（確認事項が無い）・
    #: ``no_terms``（使える検索語が無い）・``no_match``（一致なし）・
    #: ``too_large``（一致したが、どれも入力の上限に収まらない）
    outcome: str
    selection: Selection  # 足した後。読めなかったものの理由は unreadable に変わる
    added: tuple[Source, ...] = ()  # 採った順
    skipped: tuple[NotSelected, ...] = ()  # reason は over_limit・too_large・unreadable


@dataclass(frozen=True, order=True)
class _Candidate:
    # 時刻の無い日付は時刻のある日付の接頭辞なので、文字列の順で先に並ぶ。
    date: str
    name: str
    path: str

    @classmethod
    def at(cls, path: str) -> _Candidate:
        name = Path(path).name
        return cls(date_from_name(name) or "", name, path)

    @property
    def day(self) -> date:
        return date.fromisoformat(self.date[:10])


def select(project: Path, *, days: int, limit: int) -> Selection:
    """最初と最後の ``days`` 日間から、それぞれ最大 ``limit`` 件を時系列順で返す。"""
    if days < 1 or limit < 2:
        raise ValueError("days must be at least 1 and limit at least 2")
    candidates, others = _candidates(project)
    if not candidates:
        return Selection((), others)
    first, last = candidates[0].day, candidates[-1].day
    windows = (
        [item for item in candidates if (item.day - first).days < days],
        [item for item in candidates if (last - item.day).days < days],
    )
    in_range = {*windows[0], *windows[1]}
    sources, unreadable = _read(project, [item for item in candidates if item in in_range])
    chosen = {item for window in windows for item in _spread([item for item in window if item in sources], limit)}

    def not_selected(item: _Candidate) -> NotSelected:
        if item in unreadable:
            return NotSelected(item.path, "unreadable", unreadable[item])
        return NotSelected(item.path, "over_limit" if item in in_range else "out_of_range")

    return Selection(
        tuple(sources[item] for item in candidates if item in chosen),
        (*(not_selected(item) for item in candidates if item not in chosen), *others),
    )


def search(
    project: Path,
    selection: Selection,
    questions: Sequence[Item],
    *,
    limit: int,
    fits: Callable[[Sequence[Source]], bool],
) -> Followup:
    """``selection`` の未読から、``questions`` の検索語に一致する議事録を最大 ``limit`` 件足す。

    ``fits`` は、読む議事録の全件を渡して入力の上限に収まるかを返す。
    """
    if not selection.unread:
        return Followup("no_candidates", selection)
    if not questions:
        return Followup("no_questions", selection)
    wanted = [terms for question in questions if (terms := _terms(question.search_terms))]
    if not wanted:
        return Followup("no_terms", selection)
    sources, unreadable = _read(project, sorted(map(_Candidate.at, selection.unread), key=lambda item: item.path))
    skipped = [NotSelected(item.path, "unreadable", reason) for item, reason in unreadable.items()]
    matched: list[tuple[Source, set[int], set[str]]] = []
    for source in sources.values():
        text = _normalize(source.text)
        hits = {number: found for number, terms in enumerate(wanted) if (found := {t for t in terms if t in text})}
        if hits:
            matched.append((source, set(hits), set().union(*hits.values())))
    matched.sort(key=lambda item: item[0].date, reverse=True)  # 安定なので、同じ日時はパスの順のまま

    added: list[Source] = []
    answered: set[int] = set()
    while matched and len(added) < limit:
        # max は同じ点なら先のもの（日付が新しく、パスが先）を返す。
        best = max(matched, key=lambda item: (len(item[1] - answered), len(item[2])))
        matched.remove(best)
        source, numbers, _ = best
        if fits([*selection.selected, *added, source]):
            added.append(source)
            answered |= numbers
        else:
            skipped.append(NotSelected(source.path, "too_large"))
    if added:
        outcome = "added"
    else:
        outcome = "too_large" if any(item.reason == "too_large" for item in skipped) else "no_match"
    skipped += [NotSelected(source.path, "over_limit") for source, *_ in matched]
    return Followup(outcome, _extend(selection, added, unreadable), tuple(added), tuple(skipped))


def _extend(selection: Selection, added: Sequence[Source], unreadable: dict[_Candidate, str]) -> Selection:
    """足した議事録を ``select`` と同じ並びで加え、読めなかったものの理由を置き換える。"""
    paths = {source.path for source in added}
    failed = {item.path: reason for item, reason in unreadable.items()}
    return Selection(
        tuple(sorted([*selection.selected, *added], key=lambda source: _Candidate.at(source.path))),
        tuple(
            replace(item, reason="unreadable", detail=failed[item.path]) if item.path in failed else item
            for item in selection.not_selected
            if item.path not in paths
        ),
    )


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _terms(values: Sequence[str]) -> list[str]:
    terms = dict.fromkeys(_normalize(value).strip() for value in values)
    return [term for term in terms if len(term) > 1][:TERMS]


def _candidates(project: Path) -> tuple[list[_Candidate], tuple[NotSelected, ...]]:
    """名前に日付のある議事録（時系列順）と、日付の無いもの・中を一覧できないフォルダ。"""
    root = project / minutes_files.MINUTES_RELDIR
    dated: list[_Candidate] = []
    others: list[NotSelected] = []

    def on_error(error: OSError) -> None:
        folder = Path(error.filename)
        if folder == root and isinstance(error, FileNotFoundError):
            return  # 議事録のフォルダがまだ無い案件は、資料なし
        others.append(NotSelected(folder.relative_to(project).as_posix(), "unreadable_folder", type(error).__name__))

    for file in minutes_files.find_minutes(root, project, on_error):
        path = file.relative_to(project).as_posix()
        if stamp := date_from_name(file.name):
            dated.append(_Candidate(stamp, file.name, path))
        else:
            others.append(NotSelected(path, "undated"))
    return sorted(dated), tuple(sorted(others, key=lambda item: item.path))


def _read(project: Path, items: list[_Candidate]) -> tuple[dict[_Candidate, Source], dict[_Candidate, str]]:
    """読めた議事録と、読めなかった理由の名前。1 件で全体を止めない。"""
    sources: dict[_Candidate, Source] = {}
    unreadable: dict[_Candidate, str] = {}
    for item in items:
        try:
            text, version = minutes_files.read_checked(project, item.path)
        except minutes_files.SourceUnreadable as exc:
            unreadable[item] = exc.reason
            continue
        sources[item] = Source(item.path, item.date, text, version)
    return sources, unreadable


def _spread(items: list[_Candidate], limit: int) -> list[_Candidate]:
    """時系列順の ``items`` から、両端を含めて日付が偏らないように ``limit`` 件を採る。"""
    if len(items) <= limit:
        return items
    first, *rest, last = items
    width = (last.day - first.day).days
    chosen = [first, last]
    for step in range(1, limit - 1):
        # 地点（width * step / (limit - 1) 日目）を丸めないよう、両辺を limit - 1 倍して比べる。
        # min は同じ距離なら時系列で先のものを返す。
        nearest = min(rest, key=lambda item: abs((item.day - first.day).days * (limit - 1) - width * step))
        rest.remove(nearest)
        chosen.append(nearest)
    return chosen
