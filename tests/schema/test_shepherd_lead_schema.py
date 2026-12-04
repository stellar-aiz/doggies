"""Validate core/schema/shepherd_lead.json shape (#770)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "core" / "schema" / "shepherd_lead.json"


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _base() -> dict:
    return {
        "client": "○○株式会社",
        "last_client_meeting": "1_Communication/Minutes/20260601_client.md",
        "internal_meetings": ["1_Communication/Minutes/20260605_社内PS.md"],
        "previous_discussion": ["KPI 設計を議論した", "宿題をいただいた"],
        "next_topics": ["ロードマップを共有したい", "優先度を決定したい"],
    }


class TestShepherdLeadSchema:
    def test_schema_is_valid_jsonschema(self, schema):
        jsonschema.Draft202012Validator.check_schema(schema)

    def test_minimal_valid_instance(self, schema):
        jsonschema.validate(instance=_base(), schema=schema)

    def test_internal_meetings_may_be_empty(self, schema):
        inst = _base()
        inst["internal_meetings"] = []
        jsonschema.validate(instance=inst, schema=schema)

    def test_updated_at_is_not_part_of_contract(self, schema):
        # updated_at は system 合成値であり schema に無い → additionalProperties で弾かれる。
        inst = _base()
        inst["updated_at"] = "2026-06-15 10:00"
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=inst, schema=schema)

    def test_missing_required_field_rejected(self, schema):
        inst = _base()
        del inst["client"]
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=inst, schema=schema)

    def test_empty_next_topics_rejected(self, schema):
        inst = _base()
        inst["next_topics"] = []
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=inst, schema=schema)

    def test_too_many_next_topics_is_accepted(self, schema):
        """#1347: 件数は description の目安。provider が ``maxItems`` を非対応なので強制しない。"""
        inst = _base()
        inst["next_topics"] = [f"論点{i}" for i in range(6)]
        jsonschema.validate(instance=inst, schema=schema)

    def test_no_count_or_length_constraints(self, schema):
        """#1347: 数量・文字数の制約を schema に書かない（provider 非対応キーワード）。"""
        import json as _json

        dumped = _json.dumps(schema)
        assert "maxItems" not in dumped
        assert "maxLength" not in dumped
        assert "minLength" not in dumped
        # 「0 件」は形の失敗なので minItems は残す。
        assert schema["properties"]["next_topics"]["minItems"] == 1
