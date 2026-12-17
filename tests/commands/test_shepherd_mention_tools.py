"""メンションに答える LLM に渡す、読むだけの道具（#177 第 2 段。AC-8）。

LLM は誘導される前提で、書けないこと・案件の外と見せない場所を読めないことを、道具の側で確かめる。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from doggies.commands.shepherd import mention_tools
from doggies.commands.shepherd.mention_tools import ProjectReader, build_tools, codex_config, main, read_receipt
from doggies.commands.session_lock import SessionLockError
from tests.link_fixtures import make_symlink

SECRET = "ひみつの評価"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for name, text in {
        "0_KeyContext/charter.md": "# 目的\n初稿の期限は 15 日\n",
        "0_KeyContext/stakeholders.md": SECRET,
        "0_KeyContext/history.md": SECRET,
        "0_KeyContext/stakeholders (1).md": SECRET,
        "0_KeyContext/Copy of stakeholders.md": SECRET,
        "0_KeyContext/old_history.md": SECRET,
        "3_Work/old_Stakeholders/x.md": SECRET,
        "2_Data/history_sales.csv": "月,売上\n1,100\n",
        "1_Communication/Minutes/20261210_定例.md": "決定: A 案で進める\n初稿の期限は 15 日に決定\n",
        "2_Data/売上/TAG.md": "売上の月次",
        "2_Data/売上/a.xlsx": "PK",
        "3_Work/.env": SECRET,
        "3_Work/.hidden/x.md": SECRET,
        ".doggies/index/minutes/ALL_INDEX.md": "- 20261210_定例.md 初稿の期限",
        ".doggies/memories/m.md": SECRET,
        ".doggies/connector/slack/mentions/aa/x.json": SECRET,
        ".doggies/logs/run.md": SECRET,
        "README.md": SECRET,
        ".env": SECRET,
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (tmp_path / "outside.md").write_text(SECRET, encoding="utf-8")
    return root


def test_no_tool_can_write(project: Path) -> None:
    assert [tool.name for tool in build_tools(ProjectReader(project))] == ["list_files", "read_file", "search"]


def test_reads_a_text_file_and_remembers_it_as_a_source(project: Path) -> None:
    reader = ProjectReader(project)
    result = reader.call("read_file", {"path": "1_Communication/Minutes/20261210_定例.md"})
    assert result["ok"] and "A 案で進める" in result["text"]
    assert reader.sources == ["1_Communication/Minutes/20261210_定例.md"]


def test_reads_the_index(project: Path) -> None:
    assert ProjectReader(project).call("read_file", {"path": ".doggies/index/minutes/ALL_INDEX.md"})["ok"]


@pytest.mark.parametrize(
    "path",
    [
        "0_KeyContext/stakeholders.md",
        "0_KeyContext/Stakeholders.md",
        "0_KeyContext/stakeholders.md.",
        "0_KeyContext/history.md",
        "0_KeyContext/stakeholders (1).md",
        "0_KeyContext/Copy of stakeholders.md",
        "0_KeyContext/old_history.md",
        "3_Work/old_Stakeholders/x.md",
        "3_Work/.env",
        "3_Work/.hidden/x.md",
        ".doggies/memories/m.md",
        ".doggies/connector/slack/mentions/aa/x.json",
        ".doggies/logs/run.md",
        ".doggies/index/../memories/m.md",
        "0_KeyContext/../.env",
        "0_KeyContext/../../outside.md",
        "0_KeyContext\\..\\..\\outside.md",
        "../outside.md",
        "README.md",
        ".env",
        "",
        "0_KeyContext/charter.md\x00",
    ],
)
def test_refuses_everything_outside_the_allowed_places(project: Path, path: str) -> None:
    reader = ProjectReader(project)
    result = reader.call("read_file", {"path": path})
    assert not result["ok"]
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert reader.sources == []


def test_refuses_an_absolute_path(project: Path) -> None:
    assert not ProjectReader(project).call("read_file", {"path": str(project / "0_KeyContext/charter.md")})["ok"]


def test_refuses_links_and_hard_links(project: Path, tmp_path: Path) -> None:
    make_symlink(project / "3_Work/link.md", tmp_path / "outside.md")
    make_symlink(project / "3_Work/linked", tmp_path, target_is_directory=True)
    os.link(project / "0_KeyContext/stakeholders.md", project / "3_Work/hard.md")
    reader = ProjectReader(project)
    for path in ("3_Work/link.md", "3_Work/linked/outside.md", "3_Work/hard.md"):
        assert not reader.call("read_file", {"path": path})["ok"], path
    assert reader.call("search", {"query": SECRET})["matches"] == []
    assert reader.sources == []


def test_hidden_files_do_not_show_up_in_search_or_listing(project: Path) -> None:
    reader = ProjectReader(project)
    assert reader.call("search", {"query": SECRET})["matches"] == []
    for folder in ("0_KeyContext", "3_Work"):
        shown = json.dumps(reader.call("list_files", {"folder": folder}), ensure_ascii=False)
        assert not any(word in shown for word in ("stakeholders", "history", ".env", ".hidden")), shown


def test_history_is_hidden_only_in_the_key_context(project: Path) -> None:
    reader = ProjectReader(project)
    assert reader.call("read_file", {"path": "2_Data/history_sales.csv"})["ok"]
    assert "2_Data/history_sales.csv" in reader.call("list_files", {"folder": "2_Data"})["files"]


@pytest.mark.skipif(os.name == "nt", reason="Windows ではこの名前のフォルダを作れない")
@pytest.mark.parametrize("name", ["Acme Inc.", "A社:B社", "末尾の空白 "])
def test_a_folder_that_cannot_be_opened_is_skipped_and_counted(project: Path, tmp_path: Path, name: str) -> None:
    (project / "2_Data" / name).mkdir()
    (project / "2_Data" / name / "x.md").write_text("初稿の期限", encoding="utf-8")
    reader = ProjectReader(project, tmp_path / "r.jsonl")
    found = reader.call("search", {"query": "初稿の期限"})
    assert found["ok"] and found["unreadable"] == 1
    assert "0_KeyContext/charter.md" in {match["path"] for match in found["matches"]}
    listed = reader.call("list_files", {"folder": "2_Data"})
    assert "2_Data/売上/a.xlsx" in listed["files"] and listed["unreadable"] == 1
    assert read_receipt(tmp_path / "r.jsonl").unreadable == 2


@pytest.mark.parametrize("error", [PermissionError, SessionLockError])
@pytest.mark.parametrize("closed", ["2_Data", "2_Data/売上"])
def test_a_closed_folder_does_not_stop_the_search(
    project: Path, monkeypatch: pytest.MonkeyPatch, closed: str, error: type[Exception]
) -> None:
    entries = ProjectReader._entries

    def refuse(self: ProjectReader, folder: tuple[str, ...]) -> Any:
        if "/".join(folder) == closed:
            raise error("closed")
        return entries(self, folder)

    monkeypatch.setattr(ProjectReader, "_entries", refuse)
    found = ProjectReader(project).call("search", {"query": "初稿の期限"})
    assert found["ok"] and found["unreadable"] == 1
    assert "0_KeyContext/charter.md" in {match["path"] for match in found["matches"]}


def test_a_top_folder_that_is_a_link_is_skipped_and_counted(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (project / "2_Data").rename(outside)
    (outside / "x.md").write_text("初稿の期限", encoding="utf-8")
    make_symlink(project / "2_Data", outside, target_is_directory=True)
    found = ProjectReader(project).call("search", {"query": "初稿の期限"})
    assert found["ok"] and found["unreadable"] == 1
    assert not any(match["path"].startswith("2_Data") for match in found["matches"])
    assert ProjectReader(project).call("list_files", {"folder": "2_Data"})["ok"] is False


def test_search_lists_each_folder_once(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """1 ファイルごとにフォルダを数え直すと、ファイルの数の 2 乗で遅くなる。"""
    for number in range(50):
        (project / f"3_Work/n{number}.md").write_text("x", encoding="utf-8")
    calls = []
    listdir, scandir = os.listdir, os.scandir
    monkeypatch.setattr(mention_tools.os, "listdir", lambda path: calls.append(path) or listdir(path))
    monkeypatch.setattr(mention_tools.os, "scandir", lambda path: calls.append(path) or scandir(path))
    assert ProjectReader(project).call("search", {"query": "x", "folder": "3_Work"})["truncated"] is False
    assert len(calls) < 10


def test_search_stops_after_reading_a_limited_amount(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mention_tools, "SEARCH_CHARS", 1)
    assert ProjectReader(project).call("search", {"query": "どこにも無い"}) == {
        "ok": True,
        "matches": [],
        "truncated": True,
        "unreadable": 0,
    }


def test_a_slow_tool_does_not_block_the_time_limit(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = ProjectReader(project)
    release = threading.Event()
    monkeypatch.setattr(reader, "call", lambda *_a: release.wait(5) and {"ok": True})
    search = build_tools(reader)[2]

    async def run() -> None:
        try:
            async with asyncio.timeout(0.05):
                await search.handler({"query": "x"})
        finally:
            assert not release.is_set()
            release.set()

    with pytest.raises(TimeoutError):
        asyncio.run(run())


def test_codex_server_does_not_import_code_from_the_project(project: Path, tmp_path: Path) -> None:
    (project / "json.py").write_text("raise SystemExit('project code ran')", encoding="utf-8")
    server = codex_config(project, tmp_path / "r.jsonl")["mcp_servers"]["shepherd_project"]
    done = subprocess.run(
        [server["command"], *server["args"]],
        cwd=server["cwd"],
        input='{"id": 1, "method": "ping"}\n',
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert json.loads(done.stdout) == {"jsonrpc": "2.0", "id": 1, "result": {}}, done.stderr


def test_listing_shows_files_it_cannot_read(project: Path) -> None:
    reader = ProjectReader(project)
    assert "2_Data/売上/a.xlsx" in reader.call("list_files", {"folder": "2_Data"})["files"]
    assert reader.call("read_file", {"path": "2_Data/売上/a.xlsx"})["reason"] == "not_text"


def test_search_returns_lines_and_remembers_the_files(project: Path) -> None:
    reader = ProjectReader(project)
    found = reader.call("search", {"query": "初稿の期限", "folder": "1_Communication"})["matches"]
    assert found == [
        {"path": "1_Communication/Minutes/20261210_定例.md", "line": 2, "text": "初稿の期限は 15 日に決定"}
    ]
    assert reader.sources == ["1_Communication/Minutes/20261210_定例.md"]


def test_search_without_a_folder_covers_the_index_too(project: Path) -> None:
    paths = {m["path"] for m in ProjectReader(project).call("search", {"query": "初稿の期限"})["matches"]}
    assert ".doggies/index/minutes/ALL_INDEX.md" in paths and "0_KeyContext/charter.md" in paths


def test_long_files_are_returned_in_parts(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mention_tools, "TEXT_LIMIT", 10)
    (project / "3_Work/long.md").write_text("あ" * 10 + "い" * 5, encoding="utf-8")
    reader = ProjectReader(project)
    first = reader.call("read_file", {"path": "3_Work/long.md"})
    assert (first["text"], first["next_offset"]) == ("あ" * 10, 10)
    last = reader.call("read_file", {"path": "3_Work/long.md", "offset": 10})
    assert (last["text"], last["next_offset"]) == ("い" * 5, None)


def test_calls_are_limited(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mention_tools, "CALL_LIMIT", 1)
    reader = ProjectReader(project)
    assert reader.call("list_files", {"folder": "2_Data"})["ok"]
    assert reader.call("read_file", {"path": "0_KeyContext/charter.md"})["reason"] == "call_limit"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("write_file", {"path": "3_Work/a.md"}),
        ("read_file", {}),
        ("read_file", {"path": 1}),
        ("read_file", {"path": "0_KeyContext/charter.md", "offset": -1}),
        ("read_file", {"path": "0_KeyContext/charter.md", "text": "x"}),
        ("search", {"query": " "}),
    ],
)
def test_refuses_unknown_tools_and_arguments(project: Path, name: str, args: dict) -> None:
    assert ProjectReader(project).call(name, args) == {"ok": False, "reason": "invalid_params"}


def test_stdio_serves_the_same_tools_and_leaves_a_receipt(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = tmp_path / "receipt.jsonl"
    requests = [
        {"id": 1, "method": "initialize"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "read_file", "arguments": {"path": "0_KeyContext/charter.md"}},
        },
        {"id": 4, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": ".env"}}},
        {"id": 5, "method": "tools/call", "params": {"name": "shell", "arguments": {}}},
    ]
    monkeypatch.chdir(project)
    stdin = io.TextIOWrapper(io.BytesIO("\n".join(map(json.dumps, requests)).encode()), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", stdin)
    main(str(receipt))
    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    tools = replies[1]["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["list_files", "read_file", "search"]
    assert all(tool["annotations"]["readOnlyHint"] for tool in tools)
    assert "15 日" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["result"]["isError"] and replies[4]["error"]["code"] == -32602
    calls = read_receipt(receipt)
    assert calls.sources == ["0_KeyContext/charter.md"]
    assert (calls.count, calls.refused) == (2, {"not_allowed": 1})


def test_codex_gets_only_this_server_and_must_wait_for_it(project: Path, tmp_path: Path) -> None:
    servers = codex_config(project, tmp_path / "r.jsonl")["mcp_servers"]
    assert list(servers) == ["shepherd_project"]
    server = servers["shepherd_project"]
    assert server["required"] is True
    assert server["enabled_tools"] == ["list_files", "read_file", "search"]


def test_a_half_written_receipt_line_is_skipped(tmp_path: Path) -> None:
    """Codex の道具が書きかけで止まっても、控えの読み取りで答えを捨てない。"""
    receipt = tmp_path / "r.jsonl"
    good = {"sources": ["0_KeyContext/charter.md"], "reason": None, "unreadable": 0}
    receipt.write_text(json.dumps(good) + '\n{"sources": ["a', encoding="utf-8")
    calls = read_receipt(receipt)
    assert (calls.sources, calls.count) == (["0_KeyContext/charter.md"], 1)
