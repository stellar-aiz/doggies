"""案件の原点と現在地を把握するための議事録の選定（LLM 不使用、読み取り専用、Issue #272）。

最古の日付からと最新の日付までの、それぞれ ``days`` 日間（両端を含む）から最大 ``limit`` 件を選ぶ。日数と件数は
呼び出し側が与える。確認台帳・更新案の台帳は読まず、書かない。実行日も使わないので、同じ議事録と読み取り結果なら
いつ実行しても同じ結果になる。

- 期間は本文を読む前に、名前の日付（``date_from_name``）だけで決める。読めない資料があっても動かさない
- 読めた候補が ``limit`` 件以下なら全件。超えるなら最初と最後を確保し、その間を日数で等分した地点に最も近い
  未選定の 1 件を古い順に採る（等距離なら先のもの）。期間の間で枠を融通しない
- 並びは日付、時刻（無いものが先）、ファイル名、project 相対パスの順
- 中を一覧できないフォルダがあれば、その中の日付は分からないので、期間の起点も確かでない。読めた範囲で選び、
  ``unreadable_folder`` として返す
- 選ばなかった資料は、理由の名前（``NotSelected.reason``）と一緒にすべて返す。ログには書かない（呼び出し側が
  戻り値から残す）
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from doggies.commands.doberman import minutes_files
from doggies.domain.doberman.tag import date_from_name


@dataclass(frozen=True)
class SelectedMinutes:
    path: str  # project 相対（posix）
    date: str  # YYYY-MM-DD[THH:MM]
    sha256: str  # 本文の版（minutes_files.body_version）


@dataclass(frozen=True)
class NotSelected:
    path: str  # project 相対（posix）。unreadable_folder はフォルダ
    reason: str  # "undated" | "out_of_range" | "over_limit" | "unreadable" | "unreadable_folder"
    detail: str | None = None  # unreadable（minutes_files.SourceUnreadable）・unreadable_folder の理由の名前


@dataclass(frozen=True)
class Selection:
    selected: tuple[SelectedMinutes, ...]
    not_selected: tuple[NotSelected, ...]

    @property
    def status(self) -> str:
        """``no_minutes``（日付のある議事録が無い）・``all_unreadable``・``partially_unreadable``・``ok``。"""
        unreadable = any(item.reason in ("unreadable", "unreadable_folder") for item in self.not_selected)
        if not self.selected:
            return "all_unreadable" if unreadable else "no_minutes"
        return "partially_unreadable" if unreadable else "ok"


@dataclass(frozen=True, order=True)
class _Candidate:
    # 時刻の無い日付は時刻のある日付の接頭辞なので、文字列の順で先に並ぶ。
    date: str
    name: str
    path: str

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
    versions, unreadable = _read(project, [item for item in candidates if item in in_range])
    chosen = {item for window in windows for item in _spread([item for item in window if item in versions], limit)}

    def not_selected(item: _Candidate) -> NotSelected:
        if item in unreadable:
            return NotSelected(item.path, "unreadable", unreadable[item])
        return NotSelected(item.path, "over_limit" if item in in_range else "out_of_range")

    return Selection(
        tuple(SelectedMinutes(item.path, item.date, versions[item]) for item in candidates if item in chosen),
        (*(not_selected(item) for item in candidates if item not in chosen), *others),
    )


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


def _read(project: Path, items: list[_Candidate]) -> tuple[dict[_Candidate, str], dict[_Candidate, str]]:
    """読めた議事録の本文の版と、読めなかった理由の名前。1 件で全体を止めない。"""
    versions: dict[_Candidate, str] = {}
    unreadable: dict[_Candidate, str] = {}
    for item in items:
        try:
            _, versions[item] = minutes_files.read_checked(project, item.path)
        except minutes_files.SourceUnreadable as exc:
            unreadable[item] = exc.reason
    return versions, unreadable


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
