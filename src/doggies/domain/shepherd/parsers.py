"""Shepherd の応答 JSON parser。

`parse_pre_meeting_context` は backend の ``TurnResult.structured_output``（backend が
structured output で形を保証した dict）を第一入力に取り、`schema/shepherd_pre_meeting.json`
で validate する。structured output が乗らなかった turn だけ最終テキストから
JSON を切り出す経路に落ちる（#1347）。失敗時は ``PreMeetingResult(context=None,
invalid_response=raw)`` を合成する soft-fail 設計。schema を変更したら本
ファイルの `_build_pre_meeting_context` 分岐も追従が必要。

会議中の助言の parser（``parse_advice`` / ``advice_schema``）は #3185 で無くなった。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache

import jsonschema

from doggies.assets import SCHEMA_DIR
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.minutes import LLM_PROPERTIES
from doggies.domain.shepherd.types import (
    MinutesSummary,
    AgendaPosition,
    PreMeetingContext,
    PreMeetingResult,
)
from doggies.domain.common.json_text import extract_json_block


_PRE_MEETING_SCHEMA_FILE = SCHEMA_DIR / "shepherd_pre_meeting.json"


@lru_cache(maxsize=1)
def pre_meeting_schema() -> dict:
    """pre-meeting の正典 schema を返す（``output_schema()`` と parser の同源）。

    戻り値は cache 済みの共有 dict。呼び出し側で書き換えてはいけない。
    """
    return json.loads(_PRE_MEETING_SCHEMA_FILE.read_text(encoding="utf-8"))


#: ``structured_output`` が乗った turn の印。RunLog / doctor が読む語彙（#1347）。
SOURCE_STRUCTURED = "structured_output"
#: ``structured_output`` が空で最終テキストから JSON を切り出した turn の印（#1347）。
SOURCE_TEXT_FALLBACK = "text_fallback"


def structured_source(result: TurnResult) -> str:
    """``result`` を parse するとき **どちらの入力が使われるか** を返す（#1347）。

    parser の入力選択と RunLog に残す印を同じ 1 箇所から取るためのヘルパ。
    「schema を渡したのに structured output が乗らない」＝ backend が schema を
    拒否している疑いであり、``doctor`` はこの印の連続を手掛かりに切り分ける。
    """
    return SOURCE_STRUCTURED if isinstance(result.structured_output, dict) else SOURCE_TEXT_FALLBACK


def structured_payload(structured: object, text: str) -> dict:
    """turn から検証対象の JSON オブジェクトを 1 つ取り出す（#1347）。

    backend が形を保証した ``structured`` が第一入力で、それが無い turn だけ ``text``
    （最終メッセージ）から JSON を切り出す。取り出せない / object でない場合は
    ``json.JSONDecodeError`` か ``TypeError`` を送出するので、呼び出し側は validate の
    例外と同じ except で soft-fail できる。shepherd の parser（pre-meeting / lead）が共有する
    唯一の入力選択。
    """
    if isinstance(structured, dict):
        return structured
    payload = json.loads(extract_json_block(text))
    if not isinstance(payload, dict):
        raise TypeError(f"expected a JSON object, got {type(payload).__name__}")
    return payload


def _build_pre_meeting_context(data: dict) -> PreMeetingContext:
    return PreMeetingContext(
        root_question=data["root_question"],
        day_one_hypothesis=list(data["day_one_hypothesis"]),
        recent_decisions=list(data["recent_decisions"]),
        suggested_agenda=list(data["suggested_agenda"]),
        position_to_agenda=[
            AgendaPosition(position=p["position"], reasons=list(p["reasons"])) for p in data["position_to_agenda"]
        ],
    )


def parse_pre_meeting_context(result: TurnResult) -> PreMeetingResult:
    """turn の結果を pre-meeting context として parse + schema validate する。

    ``result.structured_output`` が第一入力で、無い turn だけ
    最終テキストから JSON を切り出す（#1347）。

    Soft fail: parse / validate に失敗したら ``PreMeetingResult(context=None,
    invalid_response=result.text)`` を返す。呼び出し側は ``result.context is None``
    で分岐し、repair turn（#906）に落ちる。
    """
    try:
        data = structured_payload(result.structured_output, result.text)
        jsonschema.validate(instance=data, schema=pre_meeting_schema())
    except (json.JSONDecodeError, jsonschema.ValidationError, TypeError):
        return PreMeetingResult(context=None, invalid_response=result.text)

    return PreMeetingResult(context=_build_pre_meeting_context(data), invalid_response=None)


#: 議論サマリの固定ラベル → ``MinutesSummary`` のフィールド名（#2196）。並びがプロンプトの指示順。
MINUTES_SUMMARY_LABELS: dict[str, str] = {
    "背景": "background",
    "トピック": "topic",
    "議論の流れ": "discussion",
    "結論": "conclusion",
}

# 行頭のラベル行。LLM の軽微な揺れ（行頭の箇条書き記号・ラベルを囲む ``**``・全角コロン）だけを許す。
_SUMMARY_LABEL_LINE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?(" + "|".join(map(re.escape, MINUTES_SUMMARY_LABELS)) + r")(?:\*\*)?\s*[:：]\s*(.*)$"
)


def parse_minutes_summary(text: str) -> MinutesSummary | None:
    """議論サマリの生テキストを型付き 4 欄に読む（#2196）。揃わなければ ``None``。

    行頭ラベル（背景 / トピック / 議論の流れ / 結論）で欄を拾い、ラベルの無い続きの行は直前の欄に
    連結する。4 欄のどれかが空・同じラベルが 2 回出る（どちらを採るか曖昧）・最初のラベルより前に
    本文がある（旧形式の番号付き箇条書き等）は ``None``。``None`` のとき呼び出し側は生テキストの
    まま配信を続ける（議事録の配信は止めない）。
    """
    fields: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        match = _SUMMARY_LABEL_LINE.match(line)
        if match is not None:
            current = MINUTES_SUMMARY_LABELS[match.group(1)]
            if current in fields:
                return None
            fields[current] = [match.group(2).strip()]
        elif line.strip():
            if current is None:
                return None
            fields[current].append(line.strip())
    values = {name: " ".join(part for part in fields.get(name, []) if part) for name in MINUTES_SUMMARY_LABELS.values()}
    if not all(values.values()):
        return None
    return MinutesSummary(**values)


def minutes_field_keys() -> tuple[str, ...]:
    """議事録の参加者・話題を LLM が返すキー（Issue #92）。タグの同名の Property へそのまま入る。

    どの Property を聞くかは Shepherd が持つ（``minutes.LLM_PROPERTIES``）。件数と字数の上限は型の定義が持ち、
    検査はタグを作るとき（``minutes.build_frontmatter``）に型の定義で行う。
    """
    return LLM_PROPERTIES


@dataclass(frozen=True)
class MinutesFields:
    """LLM が区切りの後ろに返した参加者・話題と、読み取りの結末（#3202、Issue #92）。

    ``block`` は ``ok`` / ``missing``（区切りが無い）/ ``invalid_json`` / ``not_object``。
    ``errors`` はキーごとの問題（``missing_key`` / ``not_list``。その Property は空）、``dropped`` はキーごとに
    捨てた要素（空・重複）の数、``ignored_keys`` は知らないキーの名前。どれも値そのもの（人名など）は持たない。
    """

    values: dict[str, list]
    block: str
    errors: dict[str, str] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    ignored_keys: list[str] = field(default_factory=list)


def _clean_items(raw: list) -> tuple[list, int]:
    """文字列の空白と改行を 1 つの空白に畳み、空と重複を捨てて数える。

    文字列でない要素はそのまま残す（タグを作るときの型の定義の検査が ``not_text`` で Property ごと外す）。
    """
    items: list = []
    dropped = 0
    for item in raw:
        if not isinstance(item, str):
            items.append(item)
            continue
        text = " ".join(item.split())
        if not text or text in items:
            dropped += 1
            continue
        items.append(text)
    return items, dropped


def parse_minutes_fields(text: str | None, keys: tuple[str, ...] | None = None) -> MinutesFields:
    """区切りの後ろの 1 行 JSON（``{"participants": [...], "topics": [...]}``）を読む（#3202、Issue #92）。

    読めない部分は空の一覧にする（議事録の保存は止めない）。推測で埋めない。件数・字数は見ない（型の定義で検査する）。
    ``keys`` は聞いた Property（省略時は ``minutes_field_keys()`` の全部。チャットの議事録は話題だけを聞く。#161）。
    """
    keys = minutes_field_keys() if keys is None else keys
    empty: dict[str, list] = {key: [] for key in keys}
    if text is None:
        return MinutesFields(empty, "missing")
    body = text.strip()
    if body.startswith("```"):
        lines = body.splitlines()
        body = "\n".join(lines[1:-1] if len(lines) >= 2 and lines[-1].strip() == "```" else lines[1:])
    try:
        data = json.loads(body)
    except ValueError:
        return MinutesFields(empty, "invalid_json")
    if not isinstance(data, dict):
        return MinutesFields(empty, "not_object")
    values: dict[str, list] = {}
    errors: dict[str, str] = {}
    dropped: dict[str, int] = {}
    for key in keys:
        raw = data.get(key)
        if not isinstance(raw, list):
            errors[key] = "missing_key" if key not in data else "not_list"
            values[key] = []
            continue
        values[key], count = _clean_items(raw)
        if count:
            dropped[key] = count
    ignored = sorted(str(key) for key in data if key not in keys)
    return MinutesFields(values, "ok", errors, dropped, ignored)
