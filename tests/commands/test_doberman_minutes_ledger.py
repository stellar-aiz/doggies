"""議事録の確認台帳・``doberman sniff``・``reframe --review-minutes``（#2583）と要点の前置（#2669）。"""

from __future__ import annotations

import contextlib
import json
from io import StringIO
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import digest, minutes_ledger
from tests.commands.doberman_helpers import run_one
import click
from doggies.domain.common.ports import TurnResult
from tests.commands.doberman_helpers import _FakeBackend, _install_fakes

_MINUTES = Path("1_Communication/Minutes")


def _minutes(project: Path, *names: str) -> list[Path]:
    root = project / _MINUTES
    root.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in names:
        (root / name).write_text(f"# {name}\n\n決定事項\n", encoding="utf-8")
        paths.append(root / name)
    return paths


def _cli(project: Path, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(cli, ["doberman", *args, "--json", str(project)])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _sniff(project: Path) -> dict:
    code, payload = _cli(project, "sniff")
    assert code == 0
    return payload


def _events(project: Path, kind: str) -> list[dict]:
    runs = sorted((project / ".doggies/logs/doberman").glob(f"*-{kind}*"))
    return [json.loads(line) for line in (runs[-1] / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class _FakeDigestBackend:
    """束ごとに議事録のパスを見出しにした要点を返す。``reply`` を渡すとその本文を返す。"""

    def __init__(self, reply: str | None = None, error: Exception | None = None) -> None:
        self.prompts: list[str] = []
        self._reply = reply
        self._error = error

    async def __aenter__(self) -> "_FakeDigestBackend":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        if self._reply is not None:
            return TurnResult(text=self._reply, session_id="digest")
        heads = [line for line in prompt.splitlines() if line.startswith("## ")]
        body = "\n".join(f"{head}\n- 決定事項の要点" for head in heads)
        return TurnResult(text=f"{body}\n{digest.END_LINE}", session_id="digest")


def _install_digest(monkeypatch: pytest.MonkeyPatch, backend: _FakeDigestBackend | None = None) -> _FakeDigestBackend:
    be = backend if backend is not None else _FakeDigestBackend()
    monkeypatch.setattr(digest, "resolve", lambda spec, *, ctx, backend_name: be)
    return be


def _review(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: _FakeBackend | None = None,
    digest_backend: _FakeDigestBackend | None = None,
):
    be = _install_fakes(monkeypatch, backend=backend)
    _install_digest(monkeypatch, digest_backend)
    out = StringIO()
    with contextlib.redirect_stdout(out):
        run_one(str(project), "未反映の議事録から更新案を作って", json_output=True, review_minutes=True)
    return be


def _ledger_files(project: Path) -> list[Path]:
    return sorted((project / minutes_ledger.LEDGER_RELDIR).glob("*.md"))


def test_sniff_lists_new_minutes_oldest_first(tmp_path):
    """AC-1"""
    _minutes(tmp_path, "20261003_1000_c.md", "20261001_1000_a.md", "20261002_1000_b.md")
    status = _sniff(tmp_path)
    assert status["unreviewed"] == [
        {"path": "1_Communication/Minutes/20261001_1000_a.md", "kind": "new"},
        {"path": "1_Communication/Minutes/20261002_1000_b.md", "kind": "new"},
        {"path": "1_Communication/Minutes/20261003_1000_c.md", "kind": "new"},
    ]


def test_sniff_ignores_minutes_under_the_old_meeting_folder(tmp_path):
    """#3162 AC-5: 旧名 ``1_Meeting/Minutes`` の議事録は読まれない。"""
    _minutes(tmp_path, "a.md")
    old = tmp_path / "1_Meeting" / "Minutes"
    old.mkdir(parents=True)
    (old / "b.md").write_text("# b\n", encoding="utf-8")
    assert _sniff(tmp_path)["unreviewed"] == [{"path": "1_Communication/Minutes/a.md", "kind": "new"}]


_COMPLETE = """---
title: 定例
started_at: '2026-10-14T10:30:00'
duration_minutes: 60
source_type: live_meeting
participants: [山田]
agenda: [予算]
language: ja
session_id: 20261014_1030
---

# 定例
"""


@pytest.fixture
def today_20261114(monkeypatch):
    """移動の段は実行日で当月を決めるので、日付を固定する。"""
    from datetime import date

    from doggies.commands.doberman import minutes_bury

    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 14))


def test_sniff_counts_minutes_to_tidy_without_llm(tmp_path, monkeypatch, today_20261114):
    """#3208 AC-1: 未反映の一覧に加え、移す予定・メタデータが未整備の件数と目次の状態を、何も変えず LLM なしで返す。"""
    from doggies.commands.doberman import minutes_tags

    monkeypatch.setattr(minutes_tags, "resolve", lambda *a, **k: pytest.fail("sniff must not call an LLM"))
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md", "20261003_1000_c.md")
    (tmp_path / _MINUTES / "20261114_1030_定例.md").write_text(_COMPLETE, encoding="utf-8")
    status = _sniff(tmp_path)
    assert len(status["unreviewed"]) == 4
    minutes = status["sniff"]["minutes"]
    assert minutes.pop("definition")["outcome"] == "absent"
    assert [move["from"] for move in minutes.pop("bury")["planned"]] == [
        "20261001_1000_a.md",
        "20261002_1000_b.md",
        "20261003_1000_c.md",
    ]
    assert minutes == {"incomplete": 3, "complete": 1, "unsupported": 0, "index": "stale", "movable": 3}
    assert sorted(p.name for p in (tmp_path / _MINUTES).iterdir()) == [
        "20261001_1000_a.md",
        "20261002_1000_b.md",
        "20261003_1000_c.md",
        "20261114_1030_定例.md",
    ]
    event = next(e for e in _events(tmp_path, "sniff") if e["event"] == "minutes_sniffed")
    assert {key: event["payload"][key] for key in ("target", "incomplete", "index", "movable")} == {
        "target": "minutes",
        "incomplete": 3,
        "index": "stale",
        "movable": 3,
    }


def test_sniff_reports_current_index_and_missing_minutes_folder(tmp_path, today_20261114):
    """#3208 AC-6: 整備済みで目次が最新なら件数 0・``current``。議事録のフォルダが無ければその旨。"""
    assert _sniff(tmp_path)["sniff"]["minutes"]["index"] == "minutes_dir_missing"
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261114_1030_定例.md").write_text(_COMPLETE, encoding="utf-8")
    CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--target", "minutes", "--limit", "0"])
    minutes = _sniff(tmp_path)["sniff"]["minutes"]
    del minutes["definition"], minutes["bury"]
    assert minutes == {
        "incomplete": 0,
        "complete": 1,
        "unsupported": 0,
        "index": "current",
        "movable": 0,
    }
    # #3407: 改名前の印の目次は機械が作ったもの（作り直せば印が変わるので stale）。人が書いた目次とは扱わない
    index = tmp_path / Path(".doggies/index/minutes/ALL_INDEX.md")
    index.write_bytes(
        index.read_bytes().replace(b"generated_by: doggies doberman\n", b"generated_by: doggies doberman sniff\n", 1)
    )
    assert _sniff(tmp_path)["sniff"]["minutes"]["index"] == "stale"
    index.write_text("# 人が書いた目次\n", encoding="utf-8")
    assert _sniff(tmp_path)["sniff"]["minutes"]["index"] == "unmarked"


def test_sniff_keeps_unreviewed_when_counting_fails(tmp_path, monkeypatch):
    """#3208: 未整備を数えられなくても、未反映の一覧は返し、理由を RunLog に残す。"""
    from doggies.commands.doberman import minutes_tags

    def broken(project, definition=None):
        raise PermissionError("denied")

    monkeypatch.setattr(minutes_tags, "scan", broken)
    _minutes(tmp_path, "20261001_1000_a.md")
    status = _sniff(tmp_path)
    assert status["unreviewed"] == [{"path": "1_Communication/Minutes/20261001_1000_a.md", "kind": "new"}]
    assert status["sniff"]["minutes"] == {"error": "PermissionError"}
    failed = [e["payload"] for e in _events(tmp_path, "sniff") if e["event"] == "minutes_sniff_failed"]
    assert failed[0]["reason"] == "PermissionError" and failed[0]["target"] == "minutes"


def test_review_turn_lists_targets_and_records_them(tmp_path, monkeypatch):
    """AC-2"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md", "20261003_1000_c.md")
    be = _review(tmp_path, monkeypatch)
    assert be.received_prompt is not None
    section = be.received_prompt.split("# 未確認議事録の要点（3 件）\n", 1)[1].split("\n\n# 依頼", 1)[0]
    assert section.splitlines()[:3] == [
        "- 1_Communication/Minutes/20261001_1000_a.md（新規）",
        "- 1_Communication/Minutes/20261002_1000_b.md（新規）",
        "- 1_Communication/Minutes/20261003_1000_c.md（新規）",
    ]
    assert "## 1_Communication/Minutes/20261003_1000_c.md\n- 決定事項の要点" in section
    assert digest.END_LINE not in be.received_prompt
    assert len(_ledger_files(tmp_path)) == 3
    assert _sniff(tmp_path)["unreviewed"] == []
    record = _ledger_files(tmp_path)[0].read_text(encoding="utf-8")
    assert 'outcome: "reviewed"' in record and "を 20" in record


def test_rename_is_not_counted_but_content_edit_is_revised(tmp_path, monkeypatch):
    """AC-3"""
    a, _ = _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    _review(tmp_path, monkeypatch)
    renamed = a.rename(a.with_name("20261001_1000_renamed.md"))
    assert _sniff(tmp_path)["unreviewed"] == []
    renamed.write_text(renamed.read_text(encoding="utf-8") + "追記\n", encoding="utf-8")
    # 改名後のパスには記録が無いので、改名と修正が重なると new になる。修正だけなら revised。
    b = tmp_path / _MINUTES / "20261002_1000_b.md"
    b.write_text(b.read_text(encoding="utf-8") + "修正\n", encoding="utf-8")
    kinds = {item["path"].rsplit("/", 1)[-1]: item["kind"] for item in _sniff(tmp_path)["unreviewed"]}
    assert kinds == {"20261001_1000_renamed.md": "new", "20261002_1000_b.md": "revised"}


class _FailingBackend(_FakeBackend):
    async def turn(self, prompt: str) -> TurnResult:
        self.received_prompt = prompt
        raise RuntimeError("boom")


def test_failed_turn_leaves_ledger_untouched(tmp_path, monkeypatch):
    """AC-4"""
    _minutes(tmp_path, "20261001_1000_a.md")
    with pytest.raises(click.ClickException):
        _review(tmp_path, monkeypatch, _FailingBackend())
    assert _ledger_files(tmp_path) == []
    assert len(_sniff(tmp_path)["unreviewed"]) == 1


def test_review_turn_takes_every_unreviewed_minutes(tmp_path, monkeypatch):
    """#2669 AC-3 / AC-6: 件数の上限は無く、反映しなかったターンでも全件を確認済みにする。"""
    names = [f"202610{day:02d}_1000_m.md" for day in range(1, 9)]
    _minutes(tmp_path, *names)
    _review(tmp_path, monkeypatch, _FakeBackend(text="反映不要です"))
    targets = next(e for e in _events(tmp_path, "chat") if e["event"] == "minutes_review_targets")["payload"]
    assert targets | {"files": names, "count": 8} == targets
    assert _sniff(tmp_path)["unreviewed"] == []


def test_broken_ledger_record_counts_as_unreviewed_and_is_logged(tmp_path, monkeypatch):
    """AC-7"""
    _minutes(tmp_path, "20261001_1000_a.md")
    _review(tmp_path, monkeypatch)
    (record,) = _ledger_files(tmp_path)
    record.write_text("壊れた記録\n", encoding="utf-8")
    assert len(_sniff(tmp_path)["unreviewed"]) == 1
    unreadable = next(e for e in _events(tmp_path, "sniff") if e["event"] == "ledger_unreadable")
    assert unreadable["payload"]["files"] == [record.name]


def test_free_text_turn_does_not_touch_ledger(tmp_path, monkeypatch):
    """AC-8"""
    _minutes(tmp_path, "20261001_1000_a.md")
    be = _install_fakes(monkeypatch)
    with contextlib.redirect_stdout(StringIO()):
        run_one(str(tmp_path), "直近の議事録を読んで", json_output=True)
    assert "# 今回確認する議事録" not in (be.received_prompt or "")
    assert _ledger_files(tmp_path) == []


def test_minutes_changed_during_turn_are_not_recorded(tmp_path, monkeypatch):
    """AC-18"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    backend = _FakeBackend(project_dir=tmp_path, writes={"1_Communication/Minutes/20261002_1000_b.md": "書き換え\n"})
    _review(tmp_path, monkeypatch, backend)
    assert _sniff(tmp_path)["unreviewed"] == [{"path": "1_Communication/Minutes/20261002_1000_b.md", "kind": "new"}]
    reviewed = next(e for e in _events(tmp_path, "chat") if e["event"] == "minutes_reviewed")["payload"]
    assert reviewed | {"files": ["20261001_1000_a.md"], "changed_during_turn": ["20261002_1000_b.md"]} == reviewed


def test_order_key_puts_legacy_before_timed_and_undated_last():
    names = ["memo.md", "20261001_0900_b.md", "20261001_a.md", "20260930_1800_c.md"]
    assert sorted(names, key=minutes_ledger.order_key) == [
        "20260930_1800_c.md",
        "20261001_a.md",
        "20261001_0900_b.md",
        "memo.md",
    ]


def test_review_without_unreviewed_minutes_fails_before_the_model(tmp_path, monkeypatch):
    _minutes(tmp_path)
    be = _install_fakes(monkeypatch)
    with pytest.raises(click.ClickException), contextlib.redirect_stdout(StringIO()):
        run_one(str(tmp_path), "更新案", json_output=True, review_minutes=True)
    assert be.received_prompt is None


def test_doctor_reports_review_and_ledger_failures_with_file_names(tmp_path, monkeypatch):
    """AC-15"""
    names = [f"202610{day:02d}_1000_議事録.md" for day in range(1, 8)]
    _minutes(tmp_path, *names)
    _review(tmp_path, monkeypatch)
    for _ in range(6):
        _sniff(tmp_path)
    _ledger_files(tmp_path)[0].write_text("壊れた記録\n", encoding="utf-8")
    _sniff(tmp_path)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    runs = json.loads(result.output)["runs"]
    kinds = [run["run_kind"] for run in runs]
    # 正常な sniff は出さず、失敗を含む sniff だけが出る。確認の run は押し出されない。
    assert "chat" in kinds
    assert all("ledger_unreadable" in run["failures"] for run in runs if run["run_kind"] == "sniff")
    events = {e["event"]: e for run in runs for e in run.get("events", [])}
    assert events["minutes_reviewed"]["files"] == names
    assert events["minutes_digest_bundles"] | {"count": 1, "files_per_bundle": [7]} == events["minutes_digest_bundles"]
    assert events["ledger_unreadable"]["files"][0].endswith(".md")


_DEFINITION = Path(".doggies/doberman/definitions/minutes.md")


def _define(project: Path, text: str) -> None:
    path = project / _DEFINITION
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_sniff_reports_rejected_definition_by_reason_and_location_only(tmp_path, today_20261114):
    """#3208 AC-7: 整備定義が拒否されたら、件数の代わりに理由と場所を返す。本文・値は出さない。未反映の一覧は返す。"""
    _minutes(tmp_path, "20261001_1000_a.md")
    _define(
        tmp_path,
        "---\nfields:\n  - name: kind\n    label: 種類\n    type: text\n    secret: 案件の機密値\n"
        "---\n機密の判断基準\n",
    )
    result = CliRunner().invoke(cli, ["doberman", "sniff", "--json", str(tmp_path)])
    assert result.exit_code == 0
    assert "機密" not in result.output
    status = json.loads(result.output.splitlines()[-1])["payload"]
    assert status["unreviewed"] == [{"path": "1_Communication/Minutes/20261001_1000_a.md", "kind": "new"}]
    minutes = status["sniff"]["minutes"]
    assert {key: minutes[key] for key in ("incomplete", "movable", "index")} == {
        "incomplete": 0,
        "movable": 0,
        "index": "skipped",
    }
    definition = minutes["definition"]
    assert {key: definition[key] for key in ("path", "outcome", "reason", "keyword", "location")} == {
        "path": ".doggies/doberman/definitions/minutes.md",
        "outcome": "rejected",
        "reason": "schema",
        "keyword": "additionalProperties",
        "location": "fields.0.secret",
    }
    assert (tmp_path / _MINUTES / "20261001_1000_a.md").exists()  # 何も動かさない
    rejected = [e["payload"] for e in _events(tmp_path, "sniff") if e["event"] == "definition_rejected"]
    assert rejected[0]["reason"] == "schema"
    assert "機密" not in (
        sorted((tmp_path / ".doggies/logs/doberman").glob("*-sniff*"))[-1] / "events.jsonl"
    ).read_text(encoding="utf-8")


def test_sniff_counts_definition_fields_like_sniff(tmp_path, today_20261114):
    """#3208 AC-2: 整備定義の項目が欠けた議事録も未整備に数える（patrol と同じ）。"""
    (tmp_path / _MINUTES).mkdir(parents=True)
    (tmp_path / _MINUTES / "20261114_1030_定例.md").write_text(_COMPLETE, encoding="utf-8")
    assert _sniff(tmp_path)["sniff"]["minutes"]["incomplete"] == 0
    _define(
        tmp_path, "---\nfields:\n  - name: kind\n    label: 種類\n    type: text\n    description: 会議の種類\n---\n"
    )
    minutes = _sniff(tmp_path)["sniff"]["minutes"]
    assert minutes["incomplete"] == 1
    assert minutes["definition"]["outcome"] == "loaded" and minutes["definition"]["fields"] == ["kind"]
    argv = ["doberman", "patrol", str(tmp_path), "--target", "minutes", "--dry-run", "--json"]
    result = CliRunner().invoke(cli, argv)
    assert json.loads(result.output.splitlines()[-1])["payload"]["tag"]["incomplete"] == 1


def test_issue35_read_source_reads_generated_files(tmp_path):
    """#35 AC-1: 生成の印のある ``INDEX.md`` も普通の議事録として、LLM が読め、未確認に数える。"""
    root = tmp_path / _MINUTES
    root.mkdir(parents=True)
    (root / "INDEX.md").write_text("﻿---\r\ngenerated_by: doggies doberman\r\n---\r\n# 目次\r\n", encoding="utf-8")
    (root / "202610").mkdir()
    (root / "202610" / "INDEX.md").write_text("# 人が置いた議事録\n", encoding="utf-8")
    marked = minutes_ledger.read_source(tmp_path, "1_Communication/Minutes/INDEX.md")
    assert marked["ok"] and marked["text"] == "---\r\ngenerated_by: doggies doberman\r\n---\r\n# 目次\r\n"
    read = minutes_ledger.read_source(tmp_path, "1_Communication/Minutes/202610/INDEX.md")
    assert read["ok"] and read["text"] == "# 人が置いた議事録\n"
    assert sorted(m.path for m in minutes_ledger.unreviewed(tmp_path)) == [
        "1_Communication/Minutes/202610/INDEX.md",
        "1_Communication/Minutes/INDEX.md",
    ]
