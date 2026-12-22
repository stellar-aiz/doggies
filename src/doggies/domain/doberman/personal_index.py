"""合意した SQLite の定義と原資料。抽出した行は手順書に複製しない。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from jsonschema import Draft202012Validator

from doggies.domain.common.index_evidence import Invalid

_MARK = "<!-- doggies:index:3 -->"
_LEGACY = "<!-- doggies:index:2 -->"
_STRING = {"type": "string"}


def _object(**fields: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": fields, "required": list(fields)}


_LIST = {"type": "array", "items": _STRING}
SCHEMA = _object(
    example=_STRING,
    rule=_STRING,
    ddl=_LIST,
    inserts=_LIST,
    conflict=_STRING,
    catalog={
        "type": "array",
        "items": _object(name=_STRING, description=_STRING, documentation=_STRING, sources=_LIST),
    },
)


def text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise Invalid("invalid_proposal")
    if not value.replace("　", " ").isprintable():
        raise Invalid("invalid_proposal")
    return value


@dataclass(frozen=True)
class Plan:
    purpose: str
    digests: dict[str, str]
    scope: tuple[str, ...]
    ddl: list[str]
    rule: str
    catalog: dict[str, dict]

    @classmethod
    def parse(cls, purpose, digests, scope, proposal):
        if not Draft202012Validator(SCHEMA).is_valid(proposal):
            raise Invalid("invalid_proposal")
        if proposal["conflict"]:
            raise Invalid("correction_conflict")
        catalog = {}
        paths = set()
        for entry in proposal["catalog"]:
            name = text(entry["name"])
            if name in catalog or not entry["sources"]:
                raise Invalid("invalid_proposal")
            paths.update(entry["sources"])
            catalog[name] = {k: v for k, v in entry.items() if k != "name"}
        if paths != set(digests) or not proposal["ddl"] or not proposal["rule"].strip():
            raise Invalid("invalid_proposal")
        return cls(text(purpose), digests, scope, proposal["ddl"], proposal["rule"], catalog)

    def fixed(self):
        return dict(
            ddl=self.ddl,
            rule=self.rule,
            catalog=[dict(name=n, **{k: v for k, v in e.items() if k != "sources"}) for n, e in self.catalog.items()],
        )

    def guide(self, notes: str) -> bytes:
        raw = json.dumps(asdict(self), ensure_ascii=False, indent=2)
        return (
            f"{_MARK}\n# 個人索引の手順\n\n{self.purpose}\n\n"
            "巡回範囲は scope 内の指定資料と同じ拡張子。空なら手動。欠落時は保留。\n"
            "同じ版から doggies doberman index --rebuild で全件を再抽出する。\n"
            "末尾の追記に訂正を残す。検査する条件は sql のコードブロックに真なら 1 を返す SELECT を一文ずつ記す。\n"
            f"```json\n{raw}\n```\n" + notes
        ).encode()

    @staticmethod
    def format_of(guide: bytes | None) -> str:
        if guide and guide.startswith(_MARK.encode()):
            return "current"
        if guide and _LEGACY.encode() in guide:
            return "legacy"
        return "other"

    @staticmethod
    def checks(notes: str) -> tuple[str, ...]:
        lines = notes.replace("\r\n", "\n")
        checks = tuple(re.findall(r"^```sql\n(.*?)^```[ \t]*$", lines, re.M | re.S))
        if len(checks) != lines.count("```sql"):
            raise Invalid("invalid_guide")
        return checks

    @classmethod
    def restore(cls, guide: bytes) -> Plan:
        content = guide.decode()
        if cls.format_of(guide) != "current":
            raise Invalid("legacy_guide" if cls.format_of(guide) == "legacy" else "invalid_guide")
        try:
            data = json.loads(content.split("```json\n", 1)[1].split("\n```\n", 1)[0])
            data["scope"] = tuple(data["scope"])
            plan = cls(**data)
            if (
                not isinstance(plan.digests, dict)
                or not isinstance(plan.catalog, dict)
                or not all(isinstance(p, str) for p in plan.scope)
            ):
                raise Invalid("invalid_guide")
            if not all(isinstance(e, dict) for e in plan.catalog.values()):
                raise Invalid("invalid_guide")
            cls.parse(
                plan.purpose,
                plan.digests,
                plan.scope,
                dict(
                    ddl=plan.ddl,
                    rule=plan.rule,
                    example="",
                    inserts=[],
                    conflict="",
                    catalog=[dict(e, name=n) for n, e in plan.catalog.items()],
                ),
            )
            if not content.startswith(plan.guide("").decode()):
                raise Invalid("invalid_guide")
            return plan
        except (ValueError, IndexError, TypeError, KeyError) as exc:
            raise Invalid("invalid_guide") from exc

    def notes(self, guide: bytes) -> str:
        return guide[len(self.guide("")) :].decode()


# 会話本文は返させず、入力に付けた番号だけを機械が実在する記録に引き直す。
_NUMBERS = {"type": "array", "items": {"type": "integer"}}
CANDIDATE_SCHEMA = _object(
    candidates={
        "type": "array",
        "items": _object(purpose=_STRING, turns=_NUMBERS, tables=_NUMBERS, gap=_STRING, example=_STRING),
    }
)
