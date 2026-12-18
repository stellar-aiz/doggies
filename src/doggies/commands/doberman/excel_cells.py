"""Excel（``.xlsx``・``.xlsm``）のシートの一覧と、指定した範囲のセルの保存値・数式（Issue #341）。

抜粋（``excerpt``）は先頭の行と列だけを 60 字に切って返すので、利用者が指したセルの値と計算式を確かめられない。
ここは指定されたシートの指定された範囲だけを、座標ごとに切らずに返す。

- 開き方は抜粋と同じ（openpyxl の read_only、``excerpt._book``）。同じファイルを 2 回開き、保存された計算結果
  （``data_only``）と数式を座標で突き合わせる。再計算・マクロの実行・外部参照先へのアクセスはしない。計算結果が
  保存されていない数式は、式だけを返して ``value_saved`` を false にする
- データテーブル（感度分析の表）は式の文字を持たないので、``formula`` の代わりに ``data_table`` に表の範囲・代入先の
  セル・向きを返す。文字で表せないほかの数式は ``formula_unreadable``
- 大きさと ZIP の形は開く前に抜粋と同じ検査をする（``XLSX_MAX_BYTES``・``excerpt._open_office``）
- 範囲は A1 形式の単一セルか矩形。空のセルを含めて ``MAX_CELLS`` を超える指定は、ファイルを開く前に断る
- 返すのは空でないセルだけで、行順・列順。値と式の字数の合計が ``MAX_CHARS`` を超える手前で止め、読み終えた
  最後の座標（``read_through``）と続きの開始座標（``next``）を返す。1 セルだけで上限を超えるセルは中身を返さず
  ``omitted`` と字数だけを返して次へ進む（そこで止まり続けない）
- シートの一覧はブックの順に ``SHEETS_PAGE`` 件ずつ。続きがあれば ``next_offset``

指定の検査（``reader``）から件数の集計までをここが持ち、読んだ結果は ``Outcome`` の形で返す。
指定の誤り（``Refused``）と資料の状態（``Outcome`` の理由）を分ける。前者は呼び出し側が ``context_tool_rejected`` に、
後者は ``context_document_read`` の ``outcome`` に残す。語彙の意味は ``doctor_data`` の docstring。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import column_index_from_string
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from doggies.commands.doberman import excerpt

SHEETS_PAGE = excerpt.MAX_SHEET_NAMES
MAX_CELLS = 1_000
MAX_CHARS = 8_000
_MAX_ROW = 1_048_576
_MAX_COL = 16_384
_CELL = re.compile(r"\$?([A-Za-z]{1,3})\$?([1-9][0-9]{0,6})\Z")
#: 数式のセルが持つ項目（どれか 1 つ）。
_FORMULA_KEYS = frozenset({"formula", "data_table", "formula_unreadable"})
RANGE_HELP = (
    "range は A1 形式の単一セル（例: C5）か矩形（例: A1:D20）で指定します。列全体・行全体・複数の範囲は使えません。"
)


#: 読み方が返す形: 会話に返す中身・記録する項目（中身は入れない）・読めなかった理由（読めたら ``None``）。
Outcome = tuple[dict, dict, str | None]


class Refused(Exception):
    """指定の誤り。``reason`` は理由の名前、``message`` は直し方。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(reason)
        self.reason, self.message = reason, message


@dataclass(frozen=True)
class Range:
    min_row: int
    min_col: int
    max_row: int
    max_col: int

    @property
    def cells(self) -> int:
        return (self.max_row - self.min_row + 1) * (self.max_col - self.min_col + 1)

    def __str__(self) -> str:
        first, last = _name(self.min_row, self.min_col), _name(self.max_row, self.max_col)
        return first if first == last else f"{first}:{last}"

    def __contains__(self, cell: tuple[int, int]) -> bool:
        return self.min_row <= cell[0] <= self.max_row and self.min_col <= cell[1] <= self.max_col


def _name(row: int, col: int) -> str:
    return f"{get_column_letter(col)}{row}"


def _cell(text: str) -> tuple[int, int] | None:
    if (found := _CELL.match(text.strip())) is None:
        return None
    row, col = int(found.group(2)), column_index_from_string(found.group(1).upper())
    return (row, col) if row <= _MAX_ROW and col <= _MAX_COL else None


def parse_range(text: str, start: str | None = None) -> tuple[Range, tuple[int, int]]:
    """範囲と、読み始める座標（``start`` が無ければ範囲の左上）。ファイルを開く前に呼ぶ。"""
    corners = [_cell(part) for part in text.split(":")]
    if len(corners) > 2 or None in corners:
        raise Refused("invalid_range", RANGE_HELP)
    (row_a, col_a), (row_b, col_b) = corners[0], corners[-1]  # type: ignore[misc]
    found = Range(min(row_a, row_b), min(col_a, col_b), max(row_a, row_b), max(col_a, col_b))
    if found.cells > MAX_CELLS:
        raise Refused(
            "range_too_large",
            f"1 回に読めるのは空のセルを含めて {MAX_CELLS} セルまでです（指定は {found.cells} セル）。"
            "範囲を分けて指定します。",
        )
    if start is None:
        return found, (found.min_row, found.min_col)
    first = _cell(start)
    if first is None or first not in found:
        raise Refused("invalid_start", "start は range の中の 1 セル（前の結果の next）を指定します。")
    return found, first


def reader(
    command: str, sheet: str | None, area: str | None, start: str | None, offset: int | None
) -> tuple[Callable[[Path], Outcome], dict]:
    """指定を確かめて、写しを読む処理と、読めなくても記録する指定の件数を返す。ファイルには触れない。

    ``command`` は ``sheets`` か ``range``。誤った指定は ``Refused``（開く前に断る）。
    """
    if command == "sheets":
        if sheet is not None or area is not None or start is not None or (offset or 0) < 0:
            raise Refused("invalid_params", "sheets は path と、続きを読むときの offset（0 以上）だけで呼びます。")
        return _checked(lambda copy: sheets(copy, offset or 0), {}), {}
    if offset is not None:
        raise Refused("invalid_params", "offset は sheets だけで使います。")
    if not sheet:
        raise Refused(
            "sheet_required", "sheet にシート名を指定します。シート名は command を sheets にして確かめられます。"
        )
    if not area:
        raise Refused("range_required", RANGE_HELP)
    found, first = parse_range(area, start)
    requested = {"cells_requested": found.cells}
    return _checked(lambda copy: cells(copy, sheet, found, first), requested), requested


def _checked(read_copy: Callable[[Path], Outcome], requested: dict) -> Callable[[Path], Outcome]:
    """開く前の検査をしてから読む。壊れたブックは資料の状態として返す。"""

    def run(copy: Path) -> Outcome:
        try:
            if (found := problem(copy)) is not None:
                return {}, requested, found
            return read_copy(copy)
        except OSError:
            raise
        except Exception as exc:  # noqa: BLE001 -- 壊れたブックは openpyxl・zipfile・XML で例外の型が違う（抜粋と同じ扱い）
            return {}, requested | {"error": type(exc).__name__}, "broken"

    return run


def problem(path: Path) -> str | None:
    """開く前の検査（抜粋と同じ）。開けるなら ``None``。"""
    if path.stat().st_size > excerpt.XLSX_MAX_BYTES:
        return "too_large_to_excerpt"
    archive = excerpt._open_office(path)
    if isinstance(archive, str):
        return archive
    archive.close()
    return None


def sheets(path: Path, offset: int) -> Outcome:
    """シート名をブックの順に ``SHEETS_PAGE`` 件。"""
    with excerpt._book(path) as book:
        names = list(book.sheetnames)
    page = names[offset : offset + SHEETS_PAGE]
    following = offset + len(page)
    payload = {
        "sheets": page,
        "total": len(names),
        "offset": offset,
        "next_offset": following if page and following < len(names) else None,
    }
    return payload, {"offset": offset, "sheets": len(page), "total": len(names)}, None


def _filled(path: Path, sheet: str, area: Range, *, formulas: bool) -> dict[tuple[int, int], tuple[object, bool]] | str:
    """範囲の中の空でないセル。座標 → (値, 数式か)。シートが無い・表のシートでないなら理由の名前。"""
    with excerpt._book(path, formulas=formulas) as book:
        if sheet not in book.sheetnames:
            return "sheet_not_found"
        page = book[sheet]
        if not hasattr(page, "iter_rows"):  # グラフだけのシート
            return "not_a_worksheet"
        found: dict[tuple[int, int], tuple[object, bool]] = {}
        rows = page.iter_rows(min_row=area.min_row, max_row=area.max_row, min_col=area.min_col, max_col=area.max_col)
        for row in rows:
            for cell in row:
                # 空のセルは座標を持たない（EmptyCell）。座標は読んだセル自身のものを使い、並びから数えない
                if cell.value is not None and (cell.row, cell.column) in area:
                    found[cell.row, cell.column] = (cell.value, cell.data_type == "f")
    return found


def _plain(value: object) -> object:
    """JSON に載せる値。日時は ISO 形式、ほかの型は文字にする。"""
    if isinstance(value, (str, int, float)):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    return str(value)


def _true(flag: object) -> bool:
    return flag is True or str(flag).lower() in ("1", "true")


def _formula(raw: object) -> dict:
    """数式のセルの返す形。文字で表せる式は ``formula``、データテーブルは ``data_table``、どちらでもなければ
    ``formula_unreadable``（Python のオブジェクトの表記を式として返さない）。"""
    if isinstance(raw, str):
        return {"formula": raw}
    if isinstance(raw, ArrayFormula) and isinstance(raw.text, str):  # 配列数式は式の文字を持つ
        return {"formula": raw.text}
    if isinstance(raw, DataTableFormula):
        # データテーブル（感度分析）は左上のセルだけが定義を持ち、通常の式の文字は無い。代入先は保存された順
        # （r1・r2）のまま返し、行・列のどちらに当たるかは 1 入力のときだけ言う
        inputs = [str(cell) for cell in (raw.r1, raw.r2 if _true(raw.dt2D) else None) if cell]
        table: dict = {
            "range": str(raw.ref),
            "input_cells": inputs,
            "layout": "two_inputs" if _true(raw.dt2D) else "row_input" if _true(raw.dtr) else "column_input",
        }
        if _true(raw.del1) or _true(raw.del2):
            table["input_deleted"] = True
        return {"data_table": table}
    return {"formula_unreadable": True}


def _entry(written: dict, saved: dict, row: int, col: int) -> tuple[dict, int]:
    """空でないセル 1 つの返す形と、値と式の字数。上限を超えるセルは中身を落として字数 0。"""
    raw, is_formula = written[row, col]
    entry: dict = {"cell": _name(row, col)}
    if not is_formula:
        entry["value"] = _plain(raw)
    else:
        entry |= _formula(raw)
        if (row, col) in saved:
            entry["value"] = _plain(saved[row, col][0])
        else:
            entry["value_saved"] = False
    size = sum(len(str(entry[key])) for key in ("value", *_FORMULA_KEYS) if key in entry)
    if size > MAX_CHARS:
        return {"cell": entry["cell"], "omitted": "too_long", "chars": size}, 0
    return entry, size


def cells(path: Path, sheet: str, area: Range, start: tuple[int, int]) -> Outcome:
    """``start`` から行順・列順に、空でないセルの値と式。記録する項目は件数だけ（中身は入れない）。"""
    written = _filled(path, sheet, area, formulas=True)
    if isinstance(written, str):
        return {}, {"cells_requested": area.cells}, written
    saved = _filled(path, sheet, area, formulas=False)
    if isinstance(saved, str):
        return {}, {"cells_requested": area.cells}, saved
    listed: list[dict] = []
    chars = 0
    last = following = None
    coordinates = (
        (row, col)
        for row in range(start[0], area.max_row + 1)
        for col in range(start[1] if row == start[0] else area.min_col, area.max_col + 1)
    )
    for at in coordinates:
        if at in written:
            entry, size = _entry(written, saved, *at)
            if chars + size > MAX_CHARS:
                following = at
                break
            listed.append(entry)
            chars += size
        last = at
    counts = {
        "cells_requested": area.cells,
        # 読み始めから読み終えた座標までの数（空のセルを含む）
        "cells_read": _between(area, start, last) if last else 0,
        "filled": len(listed),
        "formulas": sum(not _FORMULA_KEYS.isdisjoint(entry) for entry in listed),
        "unsaved": sum(entry.get("value_saved") is False for entry in listed),
        "omitted": sum("omitted" in entry for entry in listed),
        "chars": chars,
    }
    payload = {
        "sheet": sheet,
        "range": str(area),
        "cells": listed,
        "read_through": _name(*last) if last else None,
        "complete": following is None,
        "next": _name(*following) if following else None,
    }
    return payload, {"basis": "read" if following is None else "partial", **counts}, None


def _between(area: Range, first: tuple[int, int], last: tuple[int, int]) -> int:
    width = area.max_col - area.min_col + 1
    return (last[0] - first[0]) * width + last[1] - first[1] + 1
