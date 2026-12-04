"""新しく作る議事録の共通 frontmatter（#3202）。

LLM 応答を ``run_post_meeting_session`` → ``_write_minutes_md`` の経路に通し、保存された議事録の先頭を確かめる。
frontmatter の認識規則は desktop（``lib/markdown-frontmatter.test.ts``）と
PDF 化（``tests/services/test_markdown_pdf.py``）に同じ例を置き、3 か所の複製がずれないようにする。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from doggies.domain.shepherd.minutes import FRONTMATTER_KEYS, frontmatter_end
from doggies.domain.shepherd.parsers import MINUTES_FIELD_MAX_CHARS, MINUTES_FIELD_MAX_ITEMS, parse_minutes_fields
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
FIELDS = '{"participants": ["山田", "佐藤"], "agenda": ["予算の見直し"]}'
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
async def test_ac1_saved_minutes_start_with_eight_keys(tmp_path):
    """AC-1: 区切り付きの応答 → 先頭が frontmatter で 8 項目がそろい、yaml.safe_load で読める。"""
    session = _session_dir(tmp_path)
    shepherd_session_manifest.record_language(session, "en")
    shepherd_session_manifest.record_source_type(session, "live_meeting")
    shepherd_session_manifest.update(
        session,
        sources={
            "mic": {"started_at": 1000.0, "ended_at": 3700.0, "frames": 1, "incomplete": False},
            "system": {"started_at": 1010.0, "ended_at": 3690.0, "frames": 1, "incomplete": False},
        },
    )
    response = f"{BODY}\n<!-- MINUTES:SUMMARY -->\n{SUMMARY}\n<!-- MINUTES:FIELDS -->\n{FIELDS}\n"
    runlog, path = await _run(tmp_path, response)
    meta, _body = _split(path.read_text(encoding="utf-8"))
    assert tuple(meta) == FRONTMATTER_KEYS
    assert meta == {
        "title": "定例_予算",
        "started_at": "2026-04-23T12:00:00",
        "duration_minutes": 45,
        "source_type": "live_meeting",
        "participants": ["山田", "佐藤"],
        "agenda": ["予算の見直し"],
        "language": "en",
        "session_id": SESSION,
    }
    event = _frontmatter_event(runlog)
    assert event["level"] == "info"
    assert event["payload"]["keys"] == list(FRONTMATTER_KEYS) and event["payload"]["empty"] == []
    assert event["payload"]["fields_block"] == "ok" and event["payload"]["language_source"] == "manifest"
    # 値（人名）は RunLog に残さない
    assert "山田" not in json.dumps(event, ensure_ascii=False)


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
    assert meta["participants"] == [] and meta["agenda"] == []
    event = _frontmatter_event(runlog)
    assert event["level"] == "warn" and event["payload"]["fields_block"] == "missing"
    assert {"participants", "agenda"} <= set(event["payload"]["empty"])


@pytest.mark.parametrize(
    ("manifest", "source_type"),
    [(None, None), ("transcript_import", "transcript_import"), ("audio_import", "audio_import")],
)
def test_ac4_imported_meeting_has_no_duration(tmp_path, manifest, source_type):
    """AC-4: manifest の無い会議・取り込みの会議 → 所要時間は空、種別は記録どおり、言語は既定。"""
    session = _session_dir(tmp_path)
    if manifest is not None:
        shepherd_session_manifest.record_source_type(session, manifest)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        path = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
    assert path is not None
    meta, _body = _split(path.read_text(encoding="utf-8"))
    assert meta["duration_minutes"] is None and meta["source_type"] == source_type and meta["language"] == "ja"
    payload = _frontmatter_event(runlog)["payload"]
    assert payload["duration_reason"] == "no_sources" and payload["language_source"] == "default"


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
    fields = parse_minutes_fields(json.dumps({"participants": ["山田\n太郎", "# 佐藤: 部長"], "agenda": ["a\r\nb"]}))
    path = _write_minutes_md(f"# {title}\r\n\n本文\n", tmp_path, SESSION, fields)
    assert path is not None
    text = path.read_text(encoding="utf-8")
    meta, _body = _split(text)
    assert meta["title"] == title
    assert meta["participants"] == ["山田 太郎", "# 佐藤: 部長"] and meta["agenda"] == ["a b"]
    head = text[: frontmatter_end(text)]
    assert not any(line.startswith("#") for line in head.splitlines())


def test_ac7_slug_is_unchanged_by_frontmatter(tmp_path):
    """AC-7: frontmatter 付きの議事録から導く slug は、導入前（本文だけ）と同じ。"""
    path = _write_minutes_md(BODY, tmp_path, SESSION, parse_minutes_fields(FIELDS))
    assert path is not None
    assert _derive_minutes_slug(path.read_text(encoding="utf-8")) == _derive_minutes_slug(BODY) == "定例_予算"
    assert path.name == "20260423_1200_定例_予算.md"


def test_started_at_has_no_offset_and_regenerating_gives_the_same_frontmatter(tmp_path):
    """``session_ts`` は時刻帯を持たない現地時刻。時差を足さず、作り直しても同じ frontmatter になる。"""
    first = _write_minutes_md(BODY, tmp_path, SESSION)
    assert first is not None
    text = first.read_text(encoding="utf-8")
    second = _write_minutes_md(BODY, tmp_path, SESSION)
    assert second is not None and second.read_text(encoding="utf-8") == text
    assert _split(text)[0]["started_at"] == "2026-04-23T12:00:00"


def test_fields_parser_limits_and_shapes():
    long = "x" * (MINUTES_FIELD_MAX_CHARS + 1)
    many = [f"p{i}" for i in range(MINUTES_FIELD_MAX_ITEMS + 5)]
    parsed = parse_minutes_fields(json.dumps({"participants": many + [long, "p0", 1], "agenda": "予算", "x": 1}))
    assert parsed.block == "ok" and len(parsed.values["participants"]) == MINUTES_FIELD_MAX_ITEMS
    assert parsed.dropped == {"participants": 5 + 3} and parsed.errors == {"agenda": "not_list"}
    assert parsed.ignored_keys == ["x"]
    assert parse_minutes_fields("```json\n" + FIELDS + "\n```").values["agenda"] == ["予算の見直し"]
    assert parse_minutes_fields("{").block == "invalid_json"
    assert parse_minutes_fields("[]").block == "not_object"
    assert parse_minutes_fields("{}").errors == {"participants": "missing_key", "agenda": "missing_key"}


@pytest.mark.asyncio
async def test_fields_block_before_summary_is_still_split_out(tmp_path):
    """区切りの順が逆（参加者・議題が要約より前）でも、要約と議事録本文を汚さない。"""
    response = f"{BODY}<!-- MINUTES:FIELDS -->\n{FIELDS}\n<!-- MINUTES:SUMMARY -->\n{SUMMARY}"
    _runlog, path = await _run(tmp_path, response)
    meta, body = _split(path.read_text(encoding="utf-8"))
    assert meta["agenda"] == ["予算の見直し"] and "MINUTES:" not in body
