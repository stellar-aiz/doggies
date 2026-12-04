"""Storage guarantees for all dog writers, including competing processes."""

from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path

import pytest

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.project_memory import MEMORY_DIR, MISSING, SENSITIVE_RULE, ProjectMemory, discovery, usage
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_dir_link, make_symlink


def test_absent_read_is_non_mutating(tmp_path):
    memory = ProjectMemory(tmp_path)
    assert memory.operate("list")["files"] == []
    assert memory.operate("read", path="phase.md")["version"] == MISSING
    assert discovery(tmp_path) == ""
    assert not list(tmp_path.iterdir())


def test_create_edit_delete_and_stale_rejection(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    first = memory.operate("write", path="definitions/sales.md", expected=MISSING, text="売上は総額")
    assert first["ok"]
    second = memory.operate("write", path="definitions/sales.md", expected=first["version"], text="売上は返品控除後")
    assert second["ok"]
    rejected = memory.operate("write", path="definitions/sales.md", expected=first["version"], text="古い定義で上書き")
    assert rejected["reason"] == "conflict"
    assert memory.operate("delete", path="definitions/sales.md", expected=first["version"])["reason"] == "conflict"
    assert memory.operate("read", path="definitions/sales.md")["text"] == "売上は返品控除後"
    assert memory.operate("delete", path="definitions/sales.md", expected=second["version"])["changed"]


@pytest.mark.parametrize(
    "path", ["../charter.md", "../../outside.md", "/tmp/memory.md", "..\\charter.md", "C:/x.md", "x.txt"]
)
def test_reject_escape_and_non_markdown(tmp_path, path):
    memory = ProjectMemory(tmp_path, writable=True)
    for command in ("read", "write", "delete"):
        assert memory.operate(command, path=path, expected=MISSING)["reason"] == "path_outside_memory"


def test_read_only_and_missing_version(tmp_path):
    assert ProjectMemory(tmp_path).operate("write", path="phase.md", expected=MISSING)["reason"] == "read_only"
    assert (
        ProjectMemory(tmp_path, writable=True).operate("write", path="phase.md")["reason"]
        == "expected_version_required"
    )
    assert not (tmp_path / MEMORY_DIR).exists()


def test_symlink_to_other_project_and_charter_rejected(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (a / MEMORY_DIR).mkdir(parents=True)
    (b / MEMORY_DIR).mkdir(parents=True)
    secret = b / MEMORY_DIR / "secret.md"
    secret.write_text("other client")
    make_symlink(a / MEMORY_DIR / "link.md", secret)
    memory = ProjectMemory(a, writable=True)
    assert memory.operate("read", path="link.md")["reason"] == "symlink_rejected"
    assert memory.operate("write", path="link.md", expected=MISSING, text="bad")["reason"] == "symlink_rejected"
    assert memory.operate("list")["files"] == []
    assert secret.read_text() == "other client"


def test_symlink_parent_and_lock_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    make_dir_link(project / "0_KeyContext", outside)
    assert ProjectMemory(project).operate("list")["reason"] == "symlink_rejected"
    (project / "0_KeyContext").unlink()
    make_dir_link(project / ".doggies", outside)
    result = ProjectMemory(project, writable=True).operate("write", path="x.md", expected=MISSING, text="x")
    assert result["reason"] == "symlink_rejected"
    assert list(outside.iterdir()) == []


def test_no_bodies_in_discovery_or_logs(tmp_path):
    with RunLog(cwd=tmp_path, dog="husky", run_kind="memory-test") as log:
        memory = ProjectMemory(tmp_path, writable=True)
        saved = memory.operate("write", path="phase.md", expected=MISSING, text="PRIVATE MEMORY BODY")
        memory.operate("read", path="phase.md")
        memory.operate("write", path="phase.md", expected=MISSING, text="stale")
        memory.operate("delete", path="phase.md", expected=saved["version"])
        events_path = log.dir / "events.jsonl"
    text = events_path.read_text()
    events = [json.loads(line) for line in text.splitlines()]
    operations = [e["payload"] for e in events if e["event"] == "memory_operation"]
    assert any(e.get("reason") == "conflict" for e in operations)
    assert len(operations) == 4
    assert "PRIVATE MEMORY BODY" not in text
    memory.operate("write", path="phase.md", expected=MISSING, text="PRIVATE MEMORY BODY")
    assert "memory search" in discovery(tmp_path)
    assert "phase.md" not in discovery(tmp_path)
    assert "PRIVATE MEMORY BODY" not in discovery(tmp_path)


def _race_writer(project, version, barrier, queue, value):
    memory = ProjectMemory(Path(project), writable=True)
    barrier.wait(timeout=20)
    queue.put(memory.operate("write", path="shared.md", expected=version, text=value))


def test_two_processes_never_silently_overwrite(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    version = memory.operate("write", path="shared.md", expected=MISSING, text="base")["version"]
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(2), ctx.Queue()
    processes = [
        ctx.Process(target=_race_writer, args=(str(tmp_path), version, barrier, queue, str(n))) for n in range(2)
    ]
    for process in processes:
        process.start()
    results = [queue.get(timeout=30) for _ in processes]
    for process in processes:
        process.join(timeout=20)
        assert process.exitcode == 0
    assert sum(result["ok"] for result in results) == 1
    assert {result.get("reason") for result in results} <= {None, "conflict", "busy"}
    latest = memory.operate("read", path="shared.md")
    assert memory.operate("write", path="shared.md", expected=latest["version"], text="merged")["ok"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO fixture")
def test_fifo_does_not_block(tmp_path):
    root = tmp_path / MEMORY_DIR
    root.mkdir(parents=True)
    os.mkfifo(root / "pipe.md")
    assert ProjectMemory(tmp_path).operate("read", path="pipe.md")["reason"] == "invalid_file_type"


def test_failed_replace_keeps_original(tmp_path, monkeypatch):
    memory = ProjectMemory(tmp_path, writable=True)
    original = memory.operate("write", path="x.md", expected=MISSING, text="original")

    def fail(*args):
        raise PermissionError("fixture")

    monkeypatch.setattr(os, "replace", fail)
    result = memory.operate("write", path="x.md", expected=original["version"], text="new")
    assert result["reason"] == "PermissionError"
    assert memory.operate("read", path="x.md")["text"] == "original"
    assert not list((tmp_path / MEMORY_DIR).glob(".memory-*"))


@pytest.mark.parametrize("intent", ["expired", "superseded", "duplicate", "user_update"])
def test_forgetting_keeps_no_recovery_copy(tmp_path, intent):
    memory = ProjectMemory(tmp_path, writable=True)
    first = memory.operate("write", path="phase.md", expected=MISSING, text="EXPIRED_SECRET\nkeep")
    second = memory.operate("write", path="phase.md", expected=first["version"], text="keep", intent=intent)
    assert second["ok"] and second["changed"] and second["stage"] == "complete"
    assert memory.operate("read", path="phase.md")["text"] == "keep"
    assert not (tmp_path / ".doggies/memory-history").exists()
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert b"EXPIRED_SECRET" not in file.read_bytes()
    assert memory.operate("delete", path="phase.md", expected=second["version"], intent=intent)["ok"]
    assert memory.operate("delete", path="phase.md", expected=MISSING)["changed"] is False
    assert memory.operate("list")["files"] == []
    assert discovery(tmp_path) == ""
    assert {f.relative_to(tmp_path).as_posix() for f in tmp_path.rglob("*") if f.is_file()} == {
        ".doggies/locks/project-memory.lock"
    }


def test_delete_failure_keeps_current_and_retry_succeeds(tmp_path, monkeypatch):
    memory = ProjectMemory(tmp_path, writable=True)
    first = memory.operate("write", path="x.md", expected=MISSING, text="keep until successful delete")
    unlink = Path.unlink

    def fail(target, *args, **kwargs):
        if target == tmp_path / MEMORY_DIR / "x.md":
            raise PermissionError("injected")
        return unlink(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        result = memory.operate("delete", path="x.md", expected=first["version"], intent="expired")
    assert result["reason"] == "PermissionError" and result["stage"] == "active"
    assert not result["changed"] and result["version"] == first["version"]
    assert memory.operate("read", path="x.md")["text"] == "keep until successful delete"
    assert memory.operate("delete", path="x.md", expected=first["version"], intent="expired")["ok"]
    assert not (tmp_path / ".doggies/memory-history").exists()


def test_forgetting_log_records_intent_and_versions_without_body(tmp_path):
    with RunLog(cwd=tmp_path, dog="memory", run_kind="test") as log:
        memory = ProjectMemory(tmp_path, writable=True)
        first = memory.operate("write", path="x.md", expected=MISSING, text="PRIVATE ORIGINAL")
        result = memory.operate("delete", path="x.md", expected=first["version"], intent="expired")
        rejected = memory.operate("write", path="x.md", expected=MISSING, text="bad", intent="PRIVATE REASON")
        assert rejected["reason"] == "invalid_intent"
        events_path = log.dir / "events.jsonl"
    text = events_path.read_text()
    assert "PRIVATE ORIGINAL" not in text and "PRIVATE REASON" not in text
    events = [json.loads(line) for line in text.splitlines() if json.loads(line)["event"] == "memory_operation"]
    deletion = next(e for e in events if e["payload"]["command"] == "delete")
    assert deletion["payload"]["intent"] == "expired"
    assert deletion["payload"]["before_version"] == first["version"]
    assert deletion["payload"]["version"] == result["version"] == MISSING
    assert deletion["stage"] == "complete"


def test_migration_preserves_bytes_and_is_idempotent(tmp_path):
    from doggies.services.project_memory import LEGACY_MEMORY_DIR, migrate

    old = tmp_path / LEGACY_MEMORY_DIR
    (old / "nested").mkdir(parents=True)
    body = b"# bytes\r\n\xff\x00"
    (old / "nested/x.md").write_bytes(body)
    assert ProjectMemory(tmp_path).operate("list")["reason"] == "migration_required"
    with pytest.raises(ValueError, match="migration_required"):
        discovery(tmp_path)
    assert migrate(tmp_path)["state"] == "migrated"
    assert (tmp_path / MEMORY_DIR / "nested/x.md").read_bytes() == body
    assert not old.exists()
    assert migrate(tmp_path) == {"ok": True, "changed": False, "state": "current", "stage": "complete"}


def test_migration_absent_is_read_only(tmp_path):
    from doggies.services.project_memory import migrate

    assert migrate(tmp_path)["state"] == "empty"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("hazard", ["both", "symlink", "hardlink", "rename", "busy"])
def test_migration_rejects_hazards_without_losing_source(tmp_path, monkeypatch, hazard):
    from doggies.services.project_memory import LEGACY_MEMORY_DIR, _locked, migrate

    old = tmp_path / LEGACY_MEMORY_DIR
    old.mkdir(parents=True)
    (old / "x.md").write_text("PRIVATE ORIGINAL")
    if hazard == "both":
        (tmp_path / MEMORY_DIR).mkdir(parents=True)
        (tmp_path / MEMORY_DIR / "x.md").write_text("NEW ORIGINAL")
    elif hazard == "symlink":
        make_dir_link(old / "link", tmp_path)
    elif hazard == "hardlink":
        os.link(old / "x.md", old / "link.md")
    elif hazard == "rename":

        def fail(*args):
            raise PermissionError("injected")

        monkeypatch.setattr(Path, "rename", fail)
    if hazard == "busy":
        with _locked(tmp_path):
            result = migrate(tmp_path)
    else:
        result = migrate(tmp_path)
    assert not result["ok"]
    assert (
        result["reason"]
        == {
            "both": "migration_conflict",
            "symlink": "symlink_rejected",
            "hardlink": "invalid_file_type",
            "rename": "PermissionError",
            "busy": "busy",
        }[hazard]
    )
    assert (old / "x.md").read_text() == "PRIVATE ORIGINAL"
    if hazard == "both":
        assert (tmp_path / MEMORY_DIR / "x.md").read_text() == "NEW ORIGINAL"
    if hazard == "rename":
        monkeypatch.undo()
        assert migrate(tmp_path)["changed"]
        assert (tmp_path / MEMORY_DIR / "x.md").read_text() == "PRIVATE ORIGINAL"


def test_migration_log_has_states_not_bodies(tmp_path):
    from doggies.services.project_memory import LEGACY_MEMORY_DIR, migrate

    old = tmp_path / LEGACY_MEMORY_DIR
    old.mkdir(parents=True)
    (old / "x.md").write_text("PRIVATE MIGRATION BODY")
    with RunLog(cwd=tmp_path, dog="memory", run_kind="migrate") as log:
        assert migrate(tmp_path)["changed"]
        assert not migrate(tmp_path)["changed"]
        events_path = log.dir / "events.jsonl"
    text = events_path.read_text()
    assert "PRIVATE MIGRATION BODY" not in text
    assert '"migrated"' in text and '"current"' in text


def test_shepherd_discovers_memory_without_charter_directory(tmp_path):
    from doggies.commands.shepherd.prompt_context import read_charter_context

    memory = ProjectMemory(tmp_path, writable=True)
    assert memory.operate("write", path="phase.md", expected=MISSING, text="private")["ok"]
    context = read_charter_context(tmp_path)
    assert ".doggies/memories/" in context and "phase.md" not in context
    assert "private" not in context


def test_search_finds_late_definition_and_reads_current_body(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    for n in range(50):
        memory.operate("write", path=f"a{n:03}.md", expected=MISSING, text="無関係な会議メモ")
    memory.operate(
        "write",
        path="z_sales.md",
        expected=MISSING,
        text="---\ndescription: 国内事業の売上定義\n---\n売上は返品控除後。",
    )
    assert "z_sales.md" not in discovery(tmp_path)
    found = memory.operate("search", query="売上 定義")
    assert found["ok"] and found["results"][0]["path"] == "z_sales.md"
    assert found["scanned_bytes"] > 0
    assert memory.operate("read", path=found["results"][0]["path"])["text"].endswith("売上は返品控除後。")


def test_search_pages_and_restarts_after_change(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    for n in range(45):
        memory.operate("write", path=f"a{n:03}.md", expected=MISSING, text="売上")
    first = memory.operate("search", query="売上")
    assert len(first["results"]) == 20 and first["omitted_count"] == 25
    second = memory.operate("search", query="売上", cursor=first["next_cursor"])
    assert len(second["results"]) == 20
    memory.operate("write", path="new.md", expected=MISSING, text="売上")
    assert (
        memory.operate("search", query="売上", cursor=second["next_cursor"])["reason"]
        == "memory_changed_restart_search"
    )


def test_search_normalizes_ranks_and_reflects_deletion(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    versions = {}
    for path, body in (
        ("a_report.md", "---\ndescription: KＰＩ定義\n---\n補足"),
        ("b_kpi.md", "補足"),
        ("c_report.md", "本文に kpi を記載"),
    ):
        versions[path] = memory.operate("write", path=path, expected=MISSING, text=body)["version"]
    first = memory.operate("search", query="ＫＰＩ")
    second = memory.operate("search", query="kpi")
    assert [item["path"] for item in first["results"]] == ["b_kpi.md", "a_report.md", "c_report.md"]
    assert first["results"] == second["results"]
    assert memory.operate("delete", path="b_kpi.md", expected=versions["b_kpi.md"])["ok"]
    latest = memory.operate("search", query="kpi")
    assert [item["path"] for item in latest["results"]] == ["a_report.md", "c_report.md"]
    assert memory.operate("read", path="b_kpi.md")["version"] == MISSING


def test_search_invalid_metadata_is_body_searchable_and_not_logged(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    text = "---\ndescription: [bad\nunknown: retained\n---\nPRIVATE 売上定義"
    memory.operate("write", path="broken.md", expected=MISSING, text=text)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="memory-test") as log:
        result = memory.operate("search", query="売上定義")
        event_path = log.dir / "events.jsonl"
    assert result["results"][0]["path"] == "broken.md"
    assert result["invalid_metadata_count"] == 1
    assert result["invalid_metadata_reasons"] == {"invalid_yaml": 1}
    assert "PRIVATE" not in event_path.read_text()
    assert "売上定義" not in event_path.read_text()
    assert memory.operate("read", path="broken.md")["text"] == text


def test_unknown_frontmatter_keys_survive_body_updates(tmp_path):
    memory = ProjectMemory(tmp_path, writable=True)
    original = "---\ndescription: 旧説明\nsource_note: 架空の議事録\n---\n売上定義は総額"
    saved = memory.operate("write", path="sales.md", expected=MISSING, text=original)
    assert saved["ok"]
    removed = memory.operate(
        "write",
        path="sales.md",
        expected=saved["version"],
        text="---\ndescription: 新説明\n---\n売上定義は返品控除後",
    )
    assert removed["reason"] == "metadata_preservation_required"
    assert memory.operate("read", path="sales.md")["text"] == original
    updated = memory.operate(
        "write",
        path="sales.md",
        expected=saved["version"],
        text="---\ndescription: 新説明\nsource_note: 架空の議事録\n---\n売上定義は返品控除後",
    )
    assert updated["ok"]
    assert memory.operate("search", query="返品控除後")["results"][0]["path"] == "sales.md"


def test_search_read_failure_is_distinct_from_no_hit(tmp_path):
    root = tmp_path / MEMORY_DIR
    root.mkdir(parents=True)
    (root / "too_large.md").write_bytes(b"x" * (128 * 1024 + 1))
    memory = ProjectMemory(tmp_path)
    failed = memory.operate("search", query="売上")
    assert failed["ok"] is False and failed["reason"] == "file_too_large"
    assert failed["scan_complete"] is False and failed["scanned_count"] == 0
    assert "results" not in failed
    (root / "too_large.md").unlink()
    empty = memory.operate("search", query="売上")
    assert empty["ok"] and empty["scan_complete"] is True and empty["matched_count"] == 0


def test_search_excludes_pending_sensitive_candidate(tmp_path):
    pending = tmp_path / ".doggies/pending-memory"
    pending.mkdir(parents=True)
    (pending / "staff.json").write_text("架空の人事変更", encoding="utf-8")
    memory = ProjectMemory(tmp_path)
    found = memory.operate("search", query="人事変更")
    assert found["ok"] and found["matched_count"] == 0 and found["scan_complete"] is True
    assert memory.operate("read", path="staff.md")["version"] == MISSING


def test_ten_thousand_long_metadata_results_stay_bounded(tmp_path):
    root = tmp_path / MEMORY_DIR
    root.mkdir(parents=True)
    for number in range(10_000):
        # 名前は Windows のパスの上限（260 文字）に収める。長いのは説明の側。
        (root / f"{number:05}_{'long' * 20}.md").write_text(
            f"---\ndescription: 売上 {'説明' * 110}\n---\n架空の売上定義 {number}", encoding="utf-8"
        )
    memory = ProjectMemory(tmp_path)
    first = memory.operate("search", query="売上", limit=40)
    assert first["ok"] and first["scanned_count"] == 10_000 and first["matched_count"] == 10_000
    assert first["next_cursor"] and first["omitted_count"] > 0
    assert len(json.dumps(first, ensure_ascii=False).encode()) <= 16 * 1024
    assert first["returned_bytes"] == len(json.dumps(first, ensure_ascii=False).encode())
    second = memory.operate("search", query="売上", cursor=first["next_cursor"], limit=40)
    assert second["ok"] and second["results"][0]["path"] != first["results"][0]["path"]
    listed = memory.operate("list", limit=40)
    assert listed["next_cursor"] and len(json.dumps(listed, ensure_ascii=False).encode()) <= 16 * 1024
    assert memory.operate("list", cursor=listed["next_cursor"], limit=40)["ok"]
    assert len(discovery(tmp_path).encode()) <= 4 * 1024


def test_detail_list_returns_description_and_update_time_in_list_order(tmp_path):
    """[LOGIC] #3079 AC-9"""
    memory = ProjectMemory(tmp_path, writable=True)
    texts = {
        "b.md": "---\ndescription: 単位は百万円\nsensitive: true\n---\n# 単位\n本文\n",
        "a/c.md": "# 売上定義\n返品控除後。\n",
        "d.md": "---\ndescription: [broken\n---\n\n## 壊れた見出し\n",
    }
    for path, text in texts.items():
        assert memory.operate("write", path=path, expected=MISSING, text=text)["ok"]
    plain = memory.operate("list")
    detailed = memory.operate("list", detail=True)
    assert "entries" not in plain and plain["files"] == ["a/c.md", "b.md", "d.md"]
    assert [entry["path"] for entry in detailed["entries"]] == plain["files"]
    assert [entry["description"] for entry in detailed["entries"]] == ["売上定義", "単位は百万円", "壊れた見出し"]
    assert all(entry["updated_at"].endswith("+00:00") for entry in detailed["entries"])
    assert "本文" not in json.dumps(detailed, ensure_ascii=False)
    paged = memory.operate("list", detail=True, limit=2)
    rest = memory.operate("list", detail=True, limit=2, cursor=paged["next_cursor"])
    assert [e["path"] for e in paged["entries"] + rest["entries"]] == plain["files"]
    assert memory.operate("list", detail="yes")["reason"] == "invalid_detail"  # type: ignore[arg-type]


def test_origin_is_recorded_only_for_known_callers(tmp_path):
    """[LOGIC] #3079 AC-3: desktop の操作は RunLog で犬の操作と区別でき、本文は残らない。"""
    with RunLog(cwd=tmp_path, dog="memory", run_kind="test") as log:
        user = ProjectMemory(tmp_path, writable=True, origin="desktop")
        first = user.operate("write", path="x.md", expected=MISSING, text="PRIVATE BODY")
        dog = ProjectMemory(tmp_path, writable=True)
        dog.operate("write", path="x.md", expected=first["version"], text="dog edit")
        # The model cannot claim the user's origin through operation arguments.
        with pytest.raises(TypeError):
            dog.operate("list", origin="desktop")  # type: ignore[call-arg]
        with pytest.raises(ValueError, match="invalid_origin"):
            ProjectMemory(tmp_path, origin="dog")
        events_path = log.dir / "events.jsonl"
    text = events_path.read_text(encoding="utf-8")
    assert "PRIVATE BODY" not in text
    events = [json.loads(line) for line in text.splitlines() if json.loads(line)["event"] == "memory_operation"]
    by_user, by_dog = (event["payload"] for event in events)
    assert by_user["origin"] == "desktop" and by_user["command"] == "write" and by_user["intent"] == "user_update"
    assert "origin" not in by_dog


def test_detail_list_reads_description_of_crlf_memory(tmp_path):
    """#3079: Windows で手編集された CRLF の記憶も、一覧には `---` ではなく説明を出す。"""
    target = tmp_path / MEMORY_DIR / "unit.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"---\r\ndescription: unit is JPY million\r\n---\r\n# Unit\r\n")
    plain = tmp_path / MEMORY_DIR / "plain.md"
    plain.write_bytes(b"\r\n# Plain heading\r\n")
    entries = ProjectMemory(tmp_path).operate("list", detail=True)["entries"]
    assert [e["description"] for e in entries] == ["Plain heading", "unit is JPY million"]


# 共有メモリに書き込める stage（#3683）。書き込みの手順と人事情報の扱いは道具の説明（usage）だけが持つ。
WRITER_STAGES = ("husky-chat", "doberman-reframe", "shepherd-correct")


def _memory_section(prompt: str) -> str:
    _, _, rest = prompt.partition("\n## メモリ\n")
    assert rest, "メモリの節が無い"
    return rest.split("\n## ", 1)[0]


def test_sensitive_rule_is_in_the_writer_tool_description_only():
    """AC-1: 人事情報の扱いは書き込み用の道具の説明が持ち、読むだけの説明には無い。"""
    assert SENSITIVE_RULE in usage(writable=True)
    assert "人事センシティブ" not in usage(writable=False)


@pytest.mark.parametrize("name", WRITER_STAGES)
def test_writer_prompt_leaves_the_sensitive_rule_to_the_tool(name):
    """AC-1: 書き込める stage の指示文に人事情報の扱いの写しを置かない。"""
    assert "人事センシティブ" not in load_stage_manifest(name).system_prompt


@pytest.mark.parametrize("name", WRITER_STAGES)
def test_writer_memory_section_leaves_the_write_steps_to_the_tool(name):
    """AC-3: 版の照合・intent・衝突の扱いは道具の説明に任せ、メモリの節には書かない。"""
    section = _memory_section(load_stage_manifest(name).system_prompt)
    for word in ("expected", "intent", "conflict", "user_update"):
        assert word not in section, f"{name} のメモリの節に {word}"
