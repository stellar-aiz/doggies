"""個人索引の提案。採用した列の意味と原本の位置から、表示・手順・公開内容を決める。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cached_property

from jsonschema import Draft202012Validator

from doggies.domain.common.index_evidence import Invalid, explicit_use

TABLE = "personal_evidence"
VIEW = "personal_links"
_MARK = "<!-- doggies:index:2 -->"
_ORIGIN = {"source": "案件相対パス", "position": "行番号またはシート!セル", "sha256": "原本の版"}
_KINDS = ("value", "label", "unit", "book", "cell", "amount")
_VIEWS = {"all": "全件", "book": "使用したファイルが明記された行", "cell": "使用したセルまで明記された行"}
_STRING = {"type": "string"}


def _object(**fields: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": fields, "required": list(fields)}


_ROW = dict(source=_STRING, position=_STRING, label=_STRING, unit=_STRING)
_DEFINITION = _object(
    grain=_STRING,
    columns={
        "type": "array",
        "items": _object(kind={"type": "string", "enum": list(_KINDS)}, name=_STRING, meaning=_STRING),
    },
    key={"type": "array", "items": _STRING},
    view={"type": "string", "enum": list(_VIEWS)},
)
SCHEMA = _object(
    example=_STRING,
    rule=_STRING,
    definition=_DEFINITION,
    rows={
        "type": "array",
        "items": {"anyOf": [_object(**_ROW), _object(book=_STRING, cell=_STRING, **_ROW)]},
    },
)


def text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise Invalid("invalid_proposal")
    if not value.replace("　", " ").isprintable():
        raise Invalid("invalid_proposal")
    return value


@dataclass(frozen=True)
class Definition:
    """原本の位置と版は必須。用途別の列は取得方法ごとに最大1つ選べる。"""

    spec: dict
    names: dict[str, str]
    meanings: dict[str, str]
    key: tuple[str, ...]
    view: str

    @classmethod
    def parse(cls, spec: dict) -> Definition:
        names = {kind: kind for kind in _ORIGIN}
        meanings = dict(_ORIGIN)
        for column in spec["columns"]:
            kind, name = column["kind"], column["name"]
            if (
                not re.fullmatch("[a-z][a-z0-9_]{0,47}", name)
                or name in {"rowid", "oid", "book_sha256"}
                or (name in _KINDS and name != kind)
                or name in names.values()
                or kind in names
            ):
                raise Invalid("invalid_proposal")
            names[kind] = name
            meanings[name] = text(column["meaning"])
        if "book" in names:
            names["book_sha256"] = "book_sha256"
            meanings["book_sha256"] = "使用したファイルの版"
        key = tuple(spec["key"])
        view = spec["view"]
        if (
            key not in (("source",), ("source", "position"))
            or (view != "all" and view not in names)
            or ("amount" in names and "cell" not in names)
            or ("cell" in names and "book" not in names)
        ):
            raise Invalid("invalid_proposal")
        text(spec["grain"])
        return cls(spec, names, meanings, key, view)

    def describe(self) -> str:
        fields = "、".join(f"{name}（{self.meanings[name]}、{kind}）" for kind, name in self.names.items())
        return (
            f"{TABLE} は1行につき{self.spec['grain']}。キーは {', '.join(self.key)}。列は {fields}。"
            f"{VIEW} は{_VIEWS[self.view]}。"
        )

    def schema(self) -> dict[str, str]:
        columns = ", ".join(f'"{name}" TEXT' for name in self.names.values())
        where = "" if self.view == "all" else f""" WHERE "{self.names[self.view]}" <> ''"""
        return {
            TABLE: f"CREATE TABLE {TABLE} ({columns}, PRIMARY KEY({', '.join(self.key)}))",
            VIEW: f"CREATE VIEW {VIEW} AS SELECT * FROM {TABLE}{where}",
        }


@dataclass(frozen=True)
class Plan:
    purpose: str
    digests: dict[str, str]
    proposal: dict
    replaces: dict | None = None
    scope: tuple[str, ...] = ()

    @cached_property
    def definition(self) -> Definition:
        if not Draft202012Validator(SCHEMA).is_valid(self.proposal):
            raise Invalid("invalid_proposal")
        text(self.proposal["example"])
        text(self.proposal["rule"])
        if not 1 <= len(self.proposal["rows"]) <= 500:
            raise Invalid("invalid_proposal")
        return Definition.parse(self.proposal["definition"])

    def published_definition(self, version: str) -> Definition:
        """手順書だけが先に置換された場合に限り、置換対象だった版の定義と照合する。"""
        if self.replaces is not None and self.replaces.get("version") == version:
            old = self.replaces.get("definition")
            if not isinstance(old, dict) or not Draft202012Validator(_DEFINITION).is_valid(old):
                raise Invalid("invalid_guide")
            return Definition.parse(old)
        return self.definition

    def scope_text(self) -> str:
        if not self.scope:
            return "手動更新"
        return "巡回時に自動更新（各配下で指定原本と同じ拡張子の新規・訂正資料を含めて AI に渡す）　" + "、".join(
            self.scope
        )

    def guide(self, version: str, previous: Definition | None) -> bytes:
        """再構築用の宣言には原文・値・実行文を含めず、手書きの追記とは区別する。"""
        spec = {"purpose": self.purpose, "digests": self.digests, "proposal": self.proposal}
        if self.scope:
            spec["scope"] = list(self.scope)
        if previous and previous.schema() != self.definition.schema():
            spec["replaces"] = {"version": version, "definition": previous.spec}
        declaration = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
        return (
            f"# {self.purpose}\n\n"
            f"抽出方法　{self.proposal['rule']}\n\n"
            f"{self.scope_text()}\n\n"
            f"{self.definition.describe()}\n\n"
            "## 更新と再構築\n\n"
            "原本と下の版を照合して指定位置を読み直す。訂正は原本や共有メモリにも残し、"
            "更新範囲や定義を変える場合は対象を再指定して提案を確認する。旧版がない場合は復元できない。\n"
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
            if "replaces" in spec and not isinstance(spec["replaces"], dict):
                raise Invalid("invalid_guide")
            plan = cls(purpose, digests, spec["proposal"], spec.get("replaces"), tuple(spec.get("scope", [])))
            _ = plan.definition
            return plan
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise Invalid("invalid_guide") from exc

    def _link(self, row: dict, line: str, sources: dict[str, dict[str, str]]) -> dict[str, str]:
        book, cell = row.get("book", ""), row.get("cell", "")
        if not book and not cell:
            return dict(book="", cell="", amount="", book_sha256="")
        if "book" not in self.definition.names or (cell and "cell" not in self.definition.names):
            raise Invalid("invalid_proposal")
        if not text(book).lower().endswith(".xlsx") or book not in sources:
            raise Invalid("invalid_location")
        if cell and text(cell) not in sources[book]:
            raise Invalid("invalid_location")
        if row["source"].lower().endswith(".xlsx") or not explicit_use(line, book, cell, self.digests):
            raise Invalid("unconfirmed_link")
        return dict(book=book, cell=cell, amount=sources[book][cell] if cell else "", book_sha256=self.digests[book])

    def evidence(self, sources: dict[str, dict[str, str]]) -> list[dict[str, str]]:
        definition = self.definition
        result = []
        seen = set()
        for row in self.proposal["rows"]:
            path, pos = text(row["source"]), text(row["position"])
            value = sources.get(path, {}).get(pos)
            key = tuple(row[k] for k in definition.key)
            if value is None or key in seen:
                raise Invalid("invalid_location")
            seen.add(key)
            fields = dict(source=path, position=pos, value=value, sha256=self.digests[path])
            for kind in ("label", "unit"):
                if kind in definition.names:
                    fields[kind] = text(row[kind])
            fields.update(self._link(row, value, sources))
            result.append({name: fields[kind] for kind, name in definition.names.items()})
        return result

    def request(self, version: str, rows: list[dict[str, str]], *, previous: Definition | None) -> dict:
        """列名とビュー条件を検証した定義から生成し、原本からの値はリテラルで渡す。"""
        definition = self.definition
        schema = definition.schema()
        if previous and previous.schema() == schema:
            statements = [f"DELETE FROM {TABLE}"]
        else:
            statements = [f"DROP VIEW {VIEW}", f"DROP TABLE {TABLE}"] if previous else []
            statements.extend(schema.values())
        for row in rows:
            values = ",".join("'" + row[name].replace("'", "''") + "'" for name in definition.names.values())
            statements.append(f"INSERT INTO {TABLE} VALUES ({values})")
        docs = self.proposal["rule"] + "。" + definition.describe()
        catalog = {
            name: {"description": self.purpose + suffix, "documentation": docs, "sources": list(self.digests)}
            for name, suffix in ((TABLE, ""), (VIEW, f"（{_VIEWS[definition.view]}）"))
        }
        return {"expected": version, "sql": statements, "catalog": catalog}


# 会話本文は返させず、入力に付けた番号だけを機械が実在する記録に引き直す。
_NUMBERS = {"type": "array", "items": {"type": "integer"}}
CANDIDATE_SCHEMA = _object(
    candidates={
        "type": "array",
        "items": _object(purpose=_STRING, turns=_NUMBERS, tables=_NUMBERS, gap=_STRING, example=_STRING),
    }
)
