"""新しく作る議事録の共通 frontmatter（#3202）。

LLM 応答を ``run_post_meeting_session`` → ``_write_minutes_md`` の経路に通し、保存された議事録の先頭を確かめる。
frontmatter の認識規則は desktop（``lib/markdown-frontmatter.test.ts``）と
PDF 化（``tests/services/test_markdown_pdf.py``）に同じ例を置き、3 か所の複製がずれないようにする。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from doggies.domain.common.tags import check_values, generic_declaration
from doggies.domain.shepherd.minutes import frontmatter_end, minutes_type, read_id, restore_id
from doggies.domain.shepherd.parsers import parse_minutes_fields
from doggies.domain.shepherd.session import (
    _derive_minutes_slug,
    _split_minutes_and_summary,
    _strip_code_fence,
    _write_minutes_md,
    run_post_meeting_session,
)
from doggies.services import shepherd_session_manifest
from doggies.services.runlog import RunLog
from tests.domain.shepherd.test_session import _FakeClaude, _MemTranscript, _rt

SESSION = "20260423-120000"
BODY = "# 定例_予算\n\n**参加者**: 山田、佐藤\n\n---\n\n## 要点\n\n- 予算を承認\n"
FIELDS = '{"participants": ["山田", "佐藤"], "topics": ["予算の見直し"]}'
KEYS = tuple(field.name for field in minutes_type().fields)
SUMMARY = "背景: a\nトピック: b\n議論の流れ: c\n結論: d"

#: 認識規則の共通の例（desktop / PDF 化のテストにも同じ例を置く）。(入力, 剥がした後の本文)
FRONTMATTER_CASES = [
    ("---\ntitle: 会議\nagenda:\n- 予算\n---\n# 会議\n本文\n", "# 会議\n本文\n"),
    ("# 会議\n本文\n", "# 会議\n本文\n"),
    ("---\ntitle: 会議\n# 会議\n本文\n", "---\ntitle: 会議\n# 会議\n本文\n"),
    ("---\r\ntitle: 会議\r\n...\r\n# 会議\r\n", "# 会議\r\n"),
    ("---\n\n本文の段落\n\n---\n後半\n", "---\n\n本文の段落\n\n---\n後半\n"),
    ("---\n本文: 日本語の文\n---\n後半\n", "---\n本文: 日本語の文\n---\n後半\n"),
    ("---\nnote: a\n普通の文\n---\n後半\n", "---\nnote: a\n普通の文\n---\n後半\n"),
    ("---\n---\n本文\n", "---\n---\n本文\n"),
]


def _events(runlog: RunLog) -> list[dict]:
    if not runlog.events_path.exists():
        return []
    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]


def _frontmatter_event(runlog: RunLog) -> dict:
    return next(e for e in _events(runlog) if e["event"] == "post_meeting_minutes_frontmatter")


def _split(text: str) -> tuple[dict, str]:
    end = frontmatter_end(text)
    assert text.startswith("---\n") and end
    return yaml.safe_load(text[4 : end - 4]), text[end:]


def _base(text: str) -> dict:
    """札を ``BaseLoader`` で読む（宣言の検査が受ける形）。"""
    return yaml.load(text[4 : frontmatter_end(text) - 4], Loader=yaml.BaseLoader)


def _session_dir(project: Path) -> Path:
    path = project / ".doggies" / "sessions" / SESSION
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _run(project: Path, response: str) -> tuple[RunLog, Path]:
    transcript = _MemTranscript()
    transcript.append("[onsite] 発言")
    runtime: Any = _rt(project, claude=_FakeClaude(post_result=response), transcript=transcript)
    with RunLog(cwd=project, dog="shepherd", run_kind="post-meeting") as runlog:
        await run_post_meeting_session(runtime, events=asyncio.Queue())
    saved = sorted((project / "1_Communication" / "Minutes").glob("*.md"))
    assert len(saved) == 1
    return runlog, saved[0]


@pytest.mark.parametrize(("text", "body"), FRONTMATTER_CASES)
def test_recognition_rule_cases(text, body):
    end = frontmatter_end(text)
    assert text[end:] == body


@pytest.mark.asyncio
async def test_ac1_saved_minutes_carry_only_the_declared_fields(tmp_path):
    """Issue #92 AC-1・AC-12: 先頭の札は宣言の項目（ID・題名・日時・参加者・話題）だけで、宣言の検査に通る。

    所要時間・取り込み方・言語・セッション番号・議題は書かず、議事録の ID は session の記録に残る。
    """
    session = _session_dir(tmp_path)
    shepherd_session_manifest.record_language(session, "en")
    shepherd_session_manifest.record_source_type(session, "live_meeting")
    response = f"{BODY}\n<!-- MINUTES:SUMMARY -->\n{SUMMARY}\n<!-- MINUTES:FIELDS -->\n{FIELDS}\n"
    runlog, path = await _run(tmp_path, response)
    text = path.read_text(encoding="utf-8")
    meta, _body = _split(text)
    assert tuple(meta) == KEYS == ("id", "title", "date", "participants", "topics")
    assert re.fullmatch(r"minutes_[0-9a-hjkmnp-tv-z]{26}", meta["id"])
    assert {k: v for k, v in meta.items() if k != "id"} == {
        "title": "定例_予算",
        "date": "2026-04-23T12:00:00",
        "participants": ["山田", "佐藤"],
        "topics": ["予算の見直し"],
    }
    assert check_values(generic_declaration(), "minutes", _base(text)) == ()
    for gone in ("started_at", "duration_minutes", "source_type", "language", "session_id", "agenda"):
        assert gone not in meta
    manifest = shepherd_session_manifest.read(session)
    assert manifest["minutes_id"] == meta["id"] and manifest["language"] == "en"
    event = _frontmatter_event(runlog)
    assert event["level"] == "info"
    assert event["payload"]["keys"] == list(KEYS) and event["payload"]["empty"] == []
    assert event["payload"]["rejected"] == {} and event["payload"]["fields_block"] == "ok"
    assert event["payload"]["id_source"] == "issued" and event["payload"]["id_issued_reason"] == "no_file"
    assert event["payload"]["id_recorded"] is True
    # 値（人名・ID）は RunLog に残さない
    dumped = json.dumps(event, ensure_ascii=False)
    assert "山田" not in dumped and meta["id"] not in dumped


@pytest.mark.asyncio
async def test_ac2_body_after_frontmatter_is_byte_identical(tmp_path):
    """AC-2: frontmatter より後ろは、導入前の保存内容（コードフェンスを剥がし末尾改行を 1 つ）と一致する。"""
    body = "\n" + BODY + "\n\n"
    response = f"{body}<!-- MINUTES:SUMMARY -->\n{SUMMARY}\n<!-- MINUTES:FIELDS -->\n{FIELDS}"
    _runlog, path = await _run(tmp_path, response)
    minutes_md, _summary = _split_minutes_and_summary(f"{body}<!-- MINUTES:SUMMARY -->\n{SUMMARY}")
    # 導入前と同じ書き方（write_text。Windows では改行が CRLF になる）でバイト列を作って比べる。
    legacy = tmp_path / "legacy.md"
    legacy.write_text(_strip_code_fence(minutes_md).rstrip("\n") + "\n", encoding="utf-8")
    text = path.read_bytes().decode("utf-8")
    assert text[frontmatter_end(text) :].encode("utf-8") == legacy.read_bytes()


@pytest.mark.asyncio
async def test_ac3_missing_fields_block_saves_with_empty_lists_and_names_them(tmp_path):
    """AC-3: 区切りが無い → 保存され、参加者・議題は空の一覧、RunLog に空の項目名が残る。"""
    runlog, path = await _run(tmp_path, f"{BODY}\n<!-- MINUTES:SUMMARY -->\n{SUMMARY}")
    meta, _body = _split(path.read_text(encoding="utf-8"))
    assert meta["participants"] == [] and meta["topics"] == []
    event = _frontmatter_event(runlog)
    assert event["level"] == "warn" and event["payload"]["fields_block"] == "missing"
    assert {"participants", "topics"} <= set(event["payload"]["empty"])


def test_ac4_ingest_records_source_type(tmp_path, monkeypatch):
    """AC-4: shepherd ingest は取り込みの種別を session の manifest に残す（言語は imported として既定）。"""
    from doggies.commands.shepherd import recordings

    captured: list[str] = []
    monkeypatch.setattr(
        recordings, "run_regenerate_minutes", lambda _dir, *, session_ts, **_kw: captured.append(session_ts) or 0
    )
    src = tmp_path / "20260423-120000.txt"
    src.write_text("発言\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    assert recordings.run_ingest(str(project), file=str(src)) == 0
    session = project / ".doggies" / "sessions" / captured[0]
    # 取り込み方は議事録ではなく session の記録にだけ残る（Issue #92）
    assert shepherd_session_manifest.read(session)["source_type"] == "transcript_import"
    assert shepherd_session_manifest.session_language(session) == ("ja", "imported")


@pytest.mark.asyncio
async def test_ac5_agent_frontmatter_is_replaced_not_duplicated(tmp_path):
    """AC-5: 応答の先頭の ``---`` ブロックは取り除き、frontmatter は 1 つだけ。"""
    response = f"\n---\ntitle: LLM が書いた\nparticipants: [x]\n---\n{BODY}<!-- MINUTES:SUMMARY -->\n{SUMMARY}"
    runlog, path = await _run(tmp_path, response)
    meta, body = _split(path.read_text(encoding="utf-8"))
    assert meta["title"] == "定例_予算"
    assert body.startswith("# 定例_予算\n") and frontmatter_end(body) == 0
    assert "LLM が書いた" not in path.read_text(encoding="utf-8")
    assert _frontmatter_event(runlog)["payload"]["agent_frontmatter_stripped"] is True


def test_ac6_title_with_yaml_specials_round_trips(tmp_path):
    """AC-6: 題名に ``:``・``#``・引用符を含んでも YAML として読め、題名は H1 の文字列と一致する。

    H1 は 1 行なので題名に改行は入らない。改行は参加者・議題の値で確かめる（1 つの空白に畳む）。
    """
    title = "定例: #2 \"予算\" 'Q3' - [議題] & *x*"
    fields = parse_minutes_fields(json.dumps({"participants": ["山田\n太郎", "# 佐藤: 部長"], "topics": ["a\r\nb"]}))
    path = _write_minutes_md(f"# {title}\r\n\n本文\n", tmp_path, SESSION, fields)
    assert path is not None
    text = path.read_text(encoding="utf-8")
    meta, _body = _split(text)
    assert meta["title"] == title
    assert meta["participants"] == ["山田 太郎", "# 佐藤: 部長"] and meta["topics"] == ["a b"]
    head = text[: frontmatter_end(text)]
    assert not any(line.startswith("#") for line in head.splitlines())


def test_ac7_slug_is_unchanged_by_frontmatter(tmp_path):
    """AC-7: frontmatter 付きの議事録から導く slug は、導入前（本文だけ）と同じ。"""
    path = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
    assert path is not None
    assert _derive_minutes_slug(path.read_text(encoding="utf-8")) == _derive_minutes_slug(BODY) == "定例_予算"
    assert path.name == "20260423_1200_定例_予算.md"


def test_date_has_no_offset_and_regenerating_gives_the_same_frontmatter(tmp_path):
    """Issue #92 AC-11: 同じ保存先へ作り直すと札はバイト単位で同じ（ID も日時も変わらない）。

    ``session_ts`` は時刻帯を持たない現地時刻。時差を足さない。
    """
    first = _write_minutes_md(BODY, tmp_path, SESSION)
    assert first is not None
    text = first.read_text(encoding="utf-8")
    second = _write_minutes_md(BODY, tmp_path, SESSION)
    assert second is not None and second == first and second.read_text(encoding="utf-8") == text
    assert _split(text)[0]["date"] == "2026-04-23T12:00:00"


def test_ac11_regenerating_keeps_the_id_and_a_new_place_gets_a_new_one(tmp_path):
    """Issue #92 AC-11: 同じ保存先なら ID を引き継ぐ。題名が変わり別の保存先なら新しい ID（同じ ID を 2 つ作らない）"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        first = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
        assert first is not None
        first_id = read_id(first.read_text(encoding="utf-8"))
        # 利用者が本文を直した後でも、作り直しは同じ ID
        first.write_text(first.read_text(encoding="utf-8") + "\n追記\n", encoding="utf-8")
        again = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
        renamed = _write_minutes_md(BODY.replace("定例_予算", "定例_予算2"), tmp_path, SESSION)
    assert again is not None and again == first and read_id(again.read_text(encoding="utf-8")) == first_id
    assert renamed is not None and renamed != first
    renamed_id = read_id(renamed.read_text(encoding="utf-8"))
    assert renamed_id is not None and renamed_id != first_id
    # session の記録は最後に作った議事録を指す
    assert shepherd_session_manifest.read(_session_dir(tmp_path))["minutes_id"] == renamed_id
    sources = [
        (e["payload"]["id_source"], e["payload"].get("id_issued_reason"))
        for e in _events(runlog)
        if e["event"] == "post_meeting_minutes_frontmatter"
    ]
    assert sources == [("issued", "no_file"), ("existing_file", None), ("issued", "no_file")]


def test_ac12_unreadable_manifest_is_not_overwritten(tmp_path):
    """Issue #92 AC-12: 壊れて読めない session の記録は上書きせず、議事録は出し、残せなかったことを RunLog に残す。"""
    manifest = _session_dir(tmp_path) / "manifest.json"
    manifest.write_text("{壊れた", encoding="utf-8")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        path = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
    assert path is not None and read_id(path.read_text(encoding="utf-8")) is not None
    assert manifest.read_text(encoding="utf-8") == "{壊れた"
    event = _frontmatter_event(runlog)
    assert event["level"] == "warn"
    assert event["payload"]["id_recorded"] is False and event["payload"]["id_unrecorded_reason"] == "unreadable"


@pytest.mark.parametrize(
    ("fields", "rejected"),
    [
        ({"participants": ["山田"], "topics": [f"話題{i}" for i in range(6)]}, {"topics": "too_many"}),
        ({"participants": ["山田"], "topics": ["x" * 51]}, {"topics": "too_long"}),
        ({"participants": [f"p{i}" for i in range(101)], "topics": ["予算"]}, {"participants": "too_many"}),
        ({"participants": ["山田", 1], "topics": ["予算"]}, {"participants": "not_text"}),
    ],
)
def test_ac3_values_over_the_declared_limits_empty_only_that_field(tmp_path, fields, rejected):
    """Issue #92 AC-3: 話題 6 つ（ほか宣言の上限超え）→ 議事録は出て、その項目だけ空、空にした理由は RunLog へ。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        path = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(json.dumps(fields)))
    assert path is not None
    meta, body = _split(path.read_text(encoding="utf-8"))
    (name,) = rejected
    assert meta[name] == []
    other = "participants" if name == "topics" else "topics"
    assert meta[other] == fields[other]
    assert body.startswith("# 定例_予算\n")
    event = _frontmatter_event(runlog)
    assert event["level"] == "warn" and event["payload"]["rejected"] == rejected
    assert name in event["payload"]["empty"]


def test_long_title_and_unreadable_time_are_left_empty(tmp_path):
    """題名が宣言の上限（200 字）を超える・会議の時刻が読めない → その項目を空にして議事録は出す。"""
    title = "長" * 201
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        path = _write_minutes_md(f"# {title}\n本文\n", tmp_path, "unknown-session")
    assert path is not None
    text = path.read_text(encoding="utf-8")
    meta, _body = _split(text)
    assert meta["title"] == "" and meta["date"] == ""
    assert check_values(generic_declaration(), "minutes", _base(text)) == ()
    payload = _frontmatter_event(runlog)["payload"]
    assert payload["rejected"] == {"title": "too_long"} and {"title", "date"} <= set(payload["empty"])


def test_fields_parser_shapes():
    """件数・字数・要素の型は見ない（札を作るときに宣言で検査する）。文字列の空と重複は捨てて数える。"""
    many = [f"p{i}" for i in range(105)]
    parsed = parse_minutes_fields(
        json.dumps({"participants": many + ["", "p0"], "topics": "予算", "agenda": [], "x": 1})
    )
    assert parsed.block == "ok" and parsed.values["participants"] == many
    assert parsed.dropped == {"participants": 2} and parsed.errors == {"topics": "not_list"}
    assert parsed.ignored_keys == ["agenda", "x"]
    mixed = parse_minutes_fields(json.dumps({"participants": ["山田", 1], "topics": ["予算"]}))
    assert mixed.values == {"participants": ["山田", 1], "topics": ["予算"]} and mixed.errors == {}
    assert parse_minutes_fields("```json\n" + FIELDS + "\n```").values["topics"] == ["予算の見直し"]
    assert parse_minutes_fields("{").block == "invalid_json"
    assert parse_minutes_fields("[]").block == "not_object"
    assert parse_minutes_fields("{}").errors == {"participants": "missing_key", "topics": "missing_key"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 変えられた ID は元に戻し、ほかの項目と本文はそのまま
        ("---\nid: minutes_x\ntitle: 会議\n---\n# 会議\n", "---\nid: ORIG\ntitle: 会議\n---\n# 会議\n"),
        # 消された ID は札の先頭に戻す
        (
            "---\ntitle: 会議\ntopics:\n- 予算\n---\n# 会議\n",
            "---\nid: ORIG\ntitle: 会議\ntopics:\n- 予算\n---\n# 会議\n",
        ),
        # 一覧に書き換えられた ID（続きの行ごと）を戻す。改行の形（CRLF）は変えない
        (
            "---\r\nid:\r\n- a\r\ntitle: 会議\r\n---\r\n# 会議\r\n",
            "---\r\nid: ORIG\r\ntitle: 会議\r\n---\r\n# 会議\r\n",
        ),
        # 札ごと消されたら ID だけの札を付ける
        ("# 会議\n", "---\nid: ORIG\n---\n# 会議\n"),
        # 同じなら何もしない
        ("---\nid: ORIG\n---\n# 会議\n", None),
    ],
)
def test_restore_id(text, expected):
    original = "minutes_0kmnp0000000000000000000"
    result = restore_id(text.replace("ORIG", original), original)
    if expected is None:
        assert result is None
        return
    assert result is not None
    restored, reason = result
    assert restored == expected.replace("ORIG", original) and read_id(restored) == original
    assert reason == ("changed" if "id: " in text else "removed")  # 文字列でない ID は消えた扱い


@pytest.mark.asyncio
async def test_fields_block_before_summary_is_still_split_out(tmp_path):
    """区切りの順が逆（参加者・議題が要約より前）でも、要約と議事録本文を汚さない。"""
    response = f"{BODY}<!-- MINUTES:FIELDS -->\n{FIELDS}\n<!-- MINUTES:SUMMARY -->\n{SUMMARY}"
    _runlog, path = await _run(tmp_path, response)
    meta, body = _split(path.read_text(encoding="utf-8"))
    assert meta["topics"] == ["予算の見直し"] and "MINUTES:" not in body
