"""1用途の根拠表。AI は原本の位置を選び、値・版・表とビューの定義は機械が決める。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

_FIELDS = ("source", "position", "label", "unit", "book", "cell")
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "example": {"type": "string"},
        "rule": {"type": "string"},
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {key: {"type": "string"} for key in _FIELDS},
                "required": list(_FIELDS),
            },
        },
    },
    "required": ["example", "rule", "rows"],
}
TABLE = "personal_evidence"
VIEW = "personal_links"
_MARK = "<!-- doggies:index:1 -->"
_COLUMNS = ("source", "position", "label", "unit", "value", "sha256", "book", "cell", "amount", "book_sha256")


DEFINITIONS = {
    TABLE: f"CREATE TABLE {TABLE} ("
    + ", ".join(f"{name} TEXT" for name in _COLUMNS)
    + ", PRIMARY KEY(source, position))",
    VIEW: f"CREATE VIEW {VIEW} AS SELECT * FROM {TABLE} WHERE book <> ''",
}


class Invalid(ValueError):
    """診断に使える固定の理由名だけを持つ。"""


def text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise Invalid("invalid_proposal")
    if not value.replace("　", " ").isprintable():
        raise Invalid("invalid_proposal")
    return value


def _explicit(line: str, book: str, cell: str, paths: dict[str, str]) -> bool:
    """試算の名前が一意で、同じ行に使用を明記した場合だけ対応を認める。"""
    name = PurePosixPath(book).name
    if sum(PurePosixPath(path).name == name for path in paths) != 1:
        return False
    # 別版の名前の末尾だけが一致する場合、否定や予定、他のセルを指す場合は採らない。
    pattern = rf"(?:^|[\s「、。:：]){re.escape(name)}[」]?(?:[（(]{re.escape(cell)}[）)])?\s*を(使用|採用|参照)"
    return bool(re.search(pattern + r"(?:した|しました)?\s*(?:[。、]|$)", line))


@dataclass(frozen=True)
class Plan:
    purpose: str
    digests: dict[str, str]
    proposal: dict

    def guide(self) -> bytes:
        """手で書き足す部分と、再構築に使う宣言を区別する。原文・値・実行文は保存しない。"""
        declaration = json.dumps(vars(self), ensure_ascii=False, separators=(",", ":"))
        return (
            f"# {self.purpose}\n\n"
            f"抽出方法　{self.proposal['rule']}\n\n"
            f"{TABLE} は原本の1行または1セルを1件とし、source（案件相対パス）と position（行番号またはシート!セル）"
            "をキーにする。value は原文、sha256 は内容の版、label は分類、unit は単位。\n"
            f"{VIEW} は使用の明記がある行に限る。book と cell で試算を引き、amount と book_sha256 を原本で照合する。"
            "明記のない対応は未確認。訂正版と当時の版を区別する。\n\n"
            "## 更新と再構築\n\n"
            "原本と下の版を照合して指定位置を読み直す。訂正は原本や共有メモリにも残し、"
            "原本が変わった場合は対象を再指定して提案を確認する。旧版がない場合は復元できない。\n"
            "同じ版からの再構築には次の1行を使う。追記はこの行の外に残す。\n\n"
            f"{_MARK}\n{declaration}\n"
        ).encode()

    @classmethod
    def restore(cls, guide: bytes) -> Plan:
        try:
            _, data = guide.decode().replace("\r\n", "\n").split(_MARK + "\n")
            spec = json.loads(data.split("\n", 1)[0])
            purpose, digests = text(spec["purpose"]), spec["digests"]
            if not isinstance(digests, dict) or not digests:
                raise Invalid("invalid_guide")
            return cls(purpose, digests, spec["proposal"])
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise Invalid("invalid_guide") from exc

    def evidence(self, sources: dict[str, dict[str, str]]) -> list[tuple[str, ...]]:
        plan = self.proposal
        if not isinstance(plan, dict) or set(plan) != {"example", "rule", "rows"}:
            raise Invalid("invalid_proposal")
        text(plan["example"])
        text(plan["rule"])
        rows = plan["rows"]
        if not isinstance(rows, list) or not rows or len(rows) > 500:
            raise Invalid("invalid_proposal")
        result = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or row.keys() != set(_FIELDS):
                raise Invalid("invalid_proposal")
            path, pos, label, unit = (text(row[k]) for k in _FIELDS[:4])
            value = sources.get(path, {}).get(pos)
            if value is None or (path, pos) in seen:
                raise Invalid("invalid_location")
            seen.add((path, pos))
            book, cell = row["book"], row["cell"]
            amount = digest = ""
            if book != "" or cell != "":
                if not text(book).lower().endswith(".xlsx") or text(cell) not in sources.get(book, {}):
                    raise Invalid("invalid_location")
                if path.lower().endswith(".xlsx") or not _explicit(value, book, cell, self.digests):
                    raise Invalid("unconfirmed_link")
                amount, digest = sources[book][cell], self.digests[book]
            result.append((path, pos, label, unit, value, self.digests[path], book, cell, amount, digest))
        return result

    def request(self, version: str, rows: list[tuple[str, ...]], *, replace: bool) -> dict:
        """SQL の構造と識別子は固定。原本からの値は文字列リテラルとして渡す。"""
        statements = [f"DELETE FROM {TABLE}"] if replace else list(DEFINITIONS.values())
        for row in rows:
            values = ",".join("'" + value.replace("'", "''") + "'" for value in row)
            statements.append(f"INSERT INTO {TABLE} VALUES ({values})")
        docs = self.proposal["rule"] + "。1行1根拠。単位は unit、版は sha256。試算との対応は book・cell・book_sha256。"
        catalog = {
            name: {"description": self.purpose + suffix, "documentation": docs, "sources": list(self.digests)}
            for name, suffix in ((TABLE, ""), (VIEW, "（試算との対応を明記した行）"))
        }
        return {"expected": version, "sql": statements, "catalog": catalog}
