"""個人索引の作成と引用で共通の、原本内の位置と使用記載の判定。"""

from __future__ import annotations

import re
from collections.abc import Collection
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

MAX_SOURCE = 8 * 1024 * 1024
MAX_INPUT = 180_000


class Invalid(ValueError):
    """診断に使える固定の理由名だけを持つ。"""


def _cells(data: bytes) -> dict[str, str]:
    from openpyxl import load_workbook

    with ZipFile(BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 4 * MAX_SOURCE:
            raise Invalid("input_limit")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    cells = {}
    remaining = MAX_INPUT
    try:
        for sheet in book.worksheets:
            if (sheet.max_row or 0) > 10000 or (sheet.max_column or 0) > 256:
                raise Invalid("input_limit")
            # 作成アプリの自己申告より実際のセルが多い場合も切り捨てない。
            sheet.reset_dimensions()
            for row in sheet.iter_rows():
                remaining -= max(1, len(row))
                if remaining < 0:
                    raise Invalid("input_limit")
                for cell in row:
                    if cell.value is not None:
                        value = str(cell.value)
                        remaining -= len(value.encode())
                        if remaining < 0:
                            raise Invalid("input_limit")
                        cells[f"{sheet.title}!{cell.coordinate}"] = value
    finally:
        book.close()
    return cells


def positions(path: str, data: bytes) -> dict[str, str]:
    """同じ原本のバイト列から、行番号またはシート名とセル番地をキーに値を取り出す。"""
    try:
        if path.lower().endswith(".xlsx"):
            return _cells(data)
        if path.lower().endswith((".md", ".txt", ".csv")):
            if len(data) > MAX_INPUT:
                raise Invalid("input_limit")
            return {f"L{i}": line for i, line in enumerate(data.decode("utf-8-sig").splitlines(), 1) if line.strip()}
    except Invalid:
        raise
    except Exception as exc:
        raise Invalid("invalid_source") from exc
    raise Invalid("unsupported_source")


def explicit_use(line: str, book: str, cell: str, paths: Collection[str]) -> bool:
    """ファイルの使用とセルの使用は区別し、同名ファイルや別セルを推測で結ばない。"""
    name = PurePosixPath(book).name
    if sum(PurePosixPath(path).name == name for path in paths) != 1:
        return False
    locator = rf"[（(]{re.escape(cell)}[）)]" if cell else r"(?:[（(][^（）()]+![A-Z]+[1-9][0-9]*[）)])?"
    pattern = rf"(?:^|[\s「、。:：]){re.escape(name)}[」]?{locator}\s*を(使用|採用|参照)"
    return bool(re.search(pattern + r"(?:した|しました)?\s*(?:[。、]|$)", line))
