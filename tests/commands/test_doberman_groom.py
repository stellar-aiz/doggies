"""doberman groom: 規則で選んだ候補だけを、利用者が選んだときにだけ消す（#3203）。"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import wave
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_folders, session_lock
from doggies.commands.doberman import groom
from doggies.commands.husky import journal as husky_journal
from doggies.paths import LOGS_DIR, long_path
from doggies.services.runlog import RunLog

from tests.commands.conversation_folder_fixtures import (
    doberman_conversation,
    exists,
    husky_conversation,
    isolate_temp,
    make_folder,
)
from tests.link_fixtures import make_dir_link

DOGS = ("shepherd", "husky", "doberman")


def _ts(now: datetime, days: int, seconds: int = 0) -> str:
    return (now - timedelta(days=days, seconds=seconds)).strftime("%Y%m%d-%H%M%S")


def _wav(path: Path, frames: int = 1600) -> None:
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(b"\0\0" * frames)


def _session(project: Path, ts: str, *, minutes: bool, transcript: str = "発言", audio: bool = True) -> Path:
    folder = project / ".doggies/sessions" / ts
    folder.mkdir(parents=True)
    (folder / "transcript.txt").write_text(transcript, encoding="utf-8")
    (folder / "manifest.json").write_text("{}", encoding="utf-8")
    if audio:
        _wav(folder / "audio.wav")
    if minutes:
        md = project / "1_Communication/Minutes" / f"{ts}_会議.md"
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text("議事録", encoding="utf-8")
        sidecar = {"minutes_rel": md.relative_to(project).as_posix(), "summary_text": ""}
        (folder / ".post-meeting-result.json").write_text(json.dumps(sidecar), encoding="utf-8")
    return folder


def _fixture(tmp_path: Path, now: datetime) -> tuple[Path, dict[str, str]]:
    """Issue の検証方針の (a)〜(f) と、音源別の録音だけの会議 (g)。"""
    project = tmp_path / "project"
    project.mkdir()
    ts = {
        "a": _ts(now, 40),
        "b": _ts(now, 10),
        "c": _ts(now, 41),
        "d": _ts(now, 42),
        "e": _ts(now, 5),
        "g": _ts(now, 6),
    }
    a = _session(project, ts["a"], minutes=True)
    (a / "transcription/abc").mkdir(parents=True)
    (a / "transcription/abc/part-0.json").write_text("{}", encoding="utf-8")
    _session(project, ts["b"], minutes=True)
    _session(project, ts["c"], minutes=False)
    _session(project, ts["d"], minutes=True, transcript="  \n")
    e = _session(project, ts["e"], minutes=False)
    _wav(e / "onsite.wav")
    _wav(e / "remote.wav")
    g = _session(project, ts["g"], minutes=False, audio=False)
    _wav(g / "onsite.wav")
    _wav(g / "remote.wav")
    for dog in DOGS:
        for days in range(31, 56):
            run = project / ".doggies/logs" / dog / f"{_ts(now, days)}-status"
            run.mkdir(parents=True)
            (run / "summary.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    return project, ts


def _groom(project: Path, *only: str) -> tuple[int, dict]:
    args = ["doberman", "groom", str(project), "--json"]
    for ident in only:
        args += ["--only", ident]
    result = CliRunner().invoke(cli, args)
    return result.exit_code, json.loads(result.stdout.strip().splitlines()[-1])["payload"]


def _summary(project: Path) -> dict:
    run = sorted((project / ".doggies/logs/doberman").glob("*-groom*"))[-1]
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))


def _files(project: Path) -> set[str]:
    """利用者とほかの犬のファイル（この機能自身の記録とロックを除く）。"""
    found = set()
    for path in project.rglob("*"):
        rel = path.relative_to(project).as_posix()
        if rel.startswith((".doggies/doberman", ".doggies/shepherd")) or "-groom" in rel:
            continue
        found.add(rel)
    return found


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-groom*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _ids(payload: dict, rule: int) -> set[str]:
    return {item["id"] for item in payload["candidates"] if item["rule"] == rule}


def test_plan_lists_candidates_and_deletes_nothing(tmp_path):
    """AC-1"""
    project, _ = _fixture(tmp_path, datetime.now())
    before = _files(project)
    code, payload = _groom(project)
    assert code == 0
    assert payload["candidates"]
    for item in payload["candidates"]:
        assert {"id", "rule", "path", "size_bytes", "reason", "reason_text", "loses"} <= item.keys()
        assert item["size_bytes"] > 0
    plan = json.loads((project / ".doggies/doberman/groom/plan.json").read_text(encoding="utf-8"))
    assert [c["id"] for c in plan["candidates"]] == [c["id"] for c in payload["candidates"]]
    assert _files(project) == before


def test_recording_is_a_candidate_only_after_minutes_30_days_and_transcript(tmp_path):
    """AC-2"""
    project, ts = _fixture(tmp_path, datetime.now())
    _, payload = _groom(project)
    assert _ids(payload, 3) == {f"r3:{ts['a']}:audio.wav"}
    reasons = {item.get("id"): item["reason"] for item in payload["excluded"]}
    assert reasons[f"r3:{ts['b']}:audio.wav"] == "too_recent"
    assert reasons[f"r3:{ts['c']}:audio.wav"] == "minutes_missing"
    assert reasons[f"r3:{ts['d']}:audio.wav"] == "transcript_empty"


def test_split_recordings_need_a_complete_mixed_audio(tmp_path):
    """AC-3（合成の途中で落ちた audio.wav も候補の根拠にしない）"""
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    broken = _session(project, _ts(now, 7), minutes=False, audio=False)
    _wav(broken / "onsite.wav")
    (broken / "audio.wav").write_bytes(b"RIFF")
    _, payload = _groom(project)
    assert _ids(payload, 1) == {f"r1:{ts['e']}:onsite.wav", f"r1:{ts['e']}:remote.wav"}
    reasons = {item.get("id"): item["reason"] for item in payload["excluded"]}
    assert reasons[f"r1:{ts['g']}:onsite.wav"] == "mixed_audio_missing"
    assert reasons[f"r1:{broken.name}:onsite.wav"] == "mixed_audio_incomplete"


def test_logs_keep_the_newest_20_per_dog(tmp_path):
    """AC-4"""
    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    _, payload = _groom(project)
    for dog in DOGS:
        expected = {f"r4:{dog}:{_ts(now, days)}-status" for days in range(51, 56)}
        assert {i for i in _ids(payload, 4) if i.startswith(f"r4:{dog}:")} == expected


def test_only_deletes_the_selected_recording(tmp_path):
    """AC-5"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    before = _files(project)
    code, report = _groom(project, f"r3:{ts['a']}:audio.wav")
    assert code == 0
    assert _summary(project)["status"] == "completed"
    assert [item["id"] for item in report["deleted"]] == [f"r3:{ts['a']}:audio.wav"]
    folder = f".doggies/sessions/{ts['a']}"
    assert before - _files(project) == {f"{folder}/audio.wav"}
    for name in ("transcript.txt", "manifest.json", ".post-meeting-result.json", "transcription"):
        assert (project / folder / name).exists()
    assert (project / f"1_Communication/Minutes/{ts['a']}_会議.md").is_file()


def test_meeting_stays_minuted_in_the_recordings_list(tmp_path):
    """AC-6"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    _groom(project, f"r3:{ts['a']}:audio.wav")
    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", str(project), "--json"])
    recordings = json.loads(result.stdout.strip().splitlines()[-1])["payload"]["recordings"]
    entry = next(item for item in recordings if item["session_ts"] == ts["a"])
    assert entry["minutes_rel"] == f"1_Communication/Minutes/{ts['a']}_会議.md"
    assert entry["audio_file"] is None


def test_second_run_without_only_deletes_nothing(tmp_path):
    """AC-7"""
    project, _ = _fixture(tmp_path, datetime.now())
    _groom(project)
    before = _files(project)
    code, payload = _groom(project)
    assert code == 0
    assert payload["candidates"]
    assert _files(project) == before


def test_conditions_are_checked_again_when_applying(tmp_path):
    """AC-8。#3256 AC-4: プランの後に条件が変わって消さなかったら、終了コードは 1。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    (project / f"1_Communication/Minutes/{ts['a']}_会議.md").unlink()
    code, report = _groom(project, f"r3:{ts['a']}:audio.wav")
    assert code == 1
    assert report["deleted"] == []
    assert {"id": f"r3:{ts['a']}:audio.wav", "rule": 3, "reason": "minutes_missing"} in report["kept"]
    assert (project / f".doggies/sessions/{ts['a']}/audio.wav").is_file()
    kept = [e["payload"] for e in _events(project) if e["event"] == "groom_kept"]
    assert {"id": f"r3:{ts['a']}:audio.wav", "rule": 3, "reason": "minutes_missing"} in kept


def test_busy_meeting_is_not_a_candidate(tmp_path):
    """AC-9"""
    project, ts = _fixture(tmp_path, datetime.now())
    with session_lock.acquire_session_lock(project, ts["a"], dog="shepherd"):
        _, payload = _groom(project)
    assert not [item for item in payload["candidates"] if ts["a"] in item["id"]]
    excluded = [e["payload"] for e in _events(project) if e["event"] == "groom_excluded"]
    assert {(item["id"], item["reason"]) for item in excluded if ts["a"] in item.get("id", "")} == {
        (f"r2:{ts['a']}:transcription", "session_busy"),
        (f"r3:{ts['a']}:audio.wav", "session_busy"),
    }


def test_rewritten_plan_paths_are_refused(tmp_path):
    """AC-10"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    outside = tmp_path / "outside.txt"
    outside.write_text("外", encoding="utf-8")
    memory = project / ".doggies/memories/note.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("記憶", encoding="utf-8")
    minutes = f"1_Communication/Minutes/{ts['a']}_会議.md"
    plan_path = project / ".doggies/doberman/groom/plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    targets = {
        f"r3:{ts['a']}:audio.wav": "../outside.txt",
        f"r2:{ts['a']}:transcription": minutes,
        f"r1:{ts['e']}:onsite.wav": ".doggies/memories/note.md",
    }
    for item in plan["candidates"]:
        if item["id"] in targets:
            item["path"] = targets[item["id"]]
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    code, report = _groom(project, *targets)
    assert code == 1
    assert report["deleted"] == []
    assert {(item["id"], item["reason"]) for item in report["kept"] if item["id"] in targets} == {
        (ident, "path_not_allowed") for ident in targets
    }
    assert outside.is_file() and memory.is_file() and (project / minutes).is_file()
    kept = [e["payload"] for e in _events(project) if e["event"] == "groom_kept"]
    assert sum(item["reason"] == "path_not_allowed" for item in kept) == 3


def test_doctor_reads_what_was_deleted(tmp_path):
    """AC-11"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    _, report = _groom(project, f"r3:{ts['a']}:audio.wav")
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    assert result.exit_code == 0
    runs = json.loads(result.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_applied" in str(r["events"]))
    deleted = [e for e in run["events"] if e["event"] == "groom_deleted"]
    assert deleted == [
        {
            "event": "groom_deleted",
            "id": f"r3:{ts['a']}:audio.wav",
            "session": ts["a"],
            "rule": 3,
            "size_bytes": 3244,
            "path": "audio.wav",
        }
    ]
    applied = next(e for e in run["events"] if e["event"] == "groom_applied")
    assert applied["freed_bytes"] == report["freed_bytes"] == 3244


def test_doctor_names_meeting_and_dog_run_of_each_deletion(tmp_path):
    """#3227 AC-1〜AC-3: doctor の出力だけで会議・犬の実行が読め、パスの上位は出ない。"""
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    _groom(project)
    run_name = f"{_ts(now, 55)}-status"
    ids = (
        f"r1:{ts['e']}:onsite.wav",
        f"r2:{ts['a']}:transcription",
        f"r3:{ts['a']}:audio.wav",
        f"r4:husky:{run_name}",
    )
    _groom(project, *ids)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    assert result.exit_code == 0
    runs = json.loads(result.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_applied" in str(r["events"]))
    deleted = {e["id"]: e for e in run["events"] if e["event"] == "groom_deleted"}
    assert {i: (e.get("session"), e.get("dog"), e.get("run"), e["path"]) for i, e in deleted.items()} == {
        ids[0]: (ts["e"], None, None, "onsite.wav"),
        ids[1]: (ts["a"], None, None, "transcription"),
        ids[2]: (ts["a"], None, None, "audio.wav"),
        ids[3]: (None, "husky", run_name, run_name),
    }
    plan_run = next(r for r in runs if r["run_kind"] == "groom" and "groom_planned" in str(r["events"]))
    candidates = [e for e in plan_run["events"] if e["event"] == "groom_candidate"]
    assert candidates and all(("session" in e) != ("dog" in e) for e in candidates)
    text = json.dumps(runs, ensure_ascii=False)
    assert str(project) not in text and tmp_path.name not in text and ".doggies/" not in text


def test_meeting_and_dog_names_stay_out_of_envelope_and_plan(tmp_path):
    """名前の項目は RunLog にだけ足す。標準出力の envelope と plan.json の形は変えない。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _, planned = _groom(project)
    plan = json.loads((project / ".doggies/doberman/groom/plan.json").read_text(encoding="utf-8"))
    _, applied = _groom(project, f"r3:{ts['a']}:audio.wav", f"r4:husky:{_ts(datetime.now(), 55)}-status")
    items = planned["candidates"] + plan["candidates"] + applied["deleted"] + applied["kept"] + applied["failed"]
    assert items and not any({"session", "dog", "run"} & item.keys() for item in items)
    logged = [e["payload"] for e in _events(project) if e["event"] == "groom_deleted"]
    assert logged and all("session" in p or "dog" in p for p in logged)


def test_selected_folders_are_removed(tmp_path):
    """文字起こしの途中経過と古い実行ログはフォルダごと消える。"""
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    _groom(project)
    run = f"r4:husky:{_ts(now, 55)}-status"
    code, report = _groom(project, f"r2:{ts['a']}:transcription", run)
    assert code == 0
    assert {item["id"] for item in report["deleted"]} == {f"r2:{ts['a']}:transcription", run}
    assert not (project / f".doggies/sessions/{ts['a']}/transcription").exists()
    assert not (project / f".doggies/logs/husky/{_ts(now, 55)}-status").exists()
    assert (project / f".doggies/logs/husky/{_ts(now, 54)}-status").is_dir()


def test_linked_folder_is_never_followed(tmp_path):
    """リンクになった文字起こしの途中経過は候補にならず、プランに書き足しても外は消えない。"""
    project, ts = _fixture(tmp_path, datetime.now())
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("外", encoding="utf-8")
    make_dir_link(project / f".doggies/sessions/{ts['b']}/transcription", outside)
    ident = f"r2:{ts['b']}:transcription"
    _, payload = _groom(project)
    assert ident not in _ids(payload, 2)
    assert {"id": ident, "rule": 2, "path": f".doggies/sessions/{ts['b']}/transcription", "reason": "linked_entry"} in (
        payload["excluded"]
    )
    plan_path = project / ".doggies/doberman/groom/plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["candidates"].append({"id": ident, "rule": 2, "path": f".doggies/sessions/{ts['b']}/transcription"})
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    _, report = _groom(project, ident)
    assert {"id": ident, "rule": 2, "reason": "linked_entry"} in report["kept"]
    assert (outside / "keep.txt").is_file()


def test_only_without_a_plan_refuses(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    code, payload = _groom(project, "r3:20260101-000000:audio.wav")
    assert code == 1
    assert payload["reason"] == "plan_missing"
    refused = [e["payload"] for e in _events(project) if e["event"] == "groom_refused"]
    assert refused == [{"reason": "plan_missing"}]


def test_unknown_id_deletes_nothing_and_exits_one(tmp_path):
    """#3256 AC-2: プランに無い id だけを選ぶと、何も消さず、理由を出し、終了コードは 1。"""
    project, _ = _fixture(tmp_path, datetime.now())
    _groom(project)
    before = _files(project)
    unknown = "r3:20000101-000000:audio.wav"
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--only", unknown])
    assert result.exit_code == 1
    envelope = json.loads(result.stdout.strip().splitlines()[-1])
    assert envelope["level"] == "error"
    assert envelope["payload"]["deleted"] == []
    assert {"id": unknown, "reason": "not_in_plan"} in envelope["payload"]["kept"]
    summary = _summary(project)
    assert summary["status"] == "failed"
    assert summary["failed_reasons"] == [{"reason": "groom_not_deleted", "count": 1}]
    # --json なしでも、消さなかったものを理由つきで出す。
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--only", unknown])
    assert result.exit_code == 1
    assert f"消しませんでした: {unknown}（not_in_plan）" in result.output
    assert _files(project) == before


def test_deletable_and_unknown_ids_together_exit_one(tmp_path):
    """#3256 AC-3: 消せる id とプランに無い id を一緒に選ぶと、消せる方は消え、終了コードは 1。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    audio = f"r3:{ts['a']}:audio.wav"
    code, report = _groom(project, audio, "r3:20000101-000000:audio.wav")
    assert code == 1
    assert [item["id"] for item in report["deleted"]] == [audio]
    assert not (project / f".doggies/sessions/{ts['a']}/audio.wav").exists()
    assert [item["reason"] for item in _summary(project)["failed_reasons"]] == ["groom_not_deleted"]


def test_plan_without_candidates_exits_zero(tmp_path):
    """#3256 AC-5: 引数なしは、候補が 0 件でも終了コード 0。"""
    project = tmp_path / "project"
    project.mkdir()
    code, payload = _groom(project)
    assert code == 0
    assert payload["candidates"] == []
    assert _summary(project)["status"] == "completed"


def test_doctor_reads_what_was_not_deleted(tmp_path):
    """#3256 AC-7: 消さなかったものがある実行は、doctor で理由つきの失敗として読める。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    (project / f"1_Communication/Minutes/{ts['a']}_会議.md").unlink()
    _groom(project, f"r3:{ts['a']}:audio.wav", "r3:20000101-000000:audio.wav")
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(result.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_applied" in str(r["events"]))
    assert run["failures"] == ["groom_not_deleted"]
    kept = {(e["id"], e["reason"]) for e in run["events"] if e["event"] == "groom_kept"}
    assert {(f"r3:{ts['a']}:audio.wav", "minutes_missing"), ("r3:20000101-000000:audio.wav", "not_in_plan")} <= kept
    applied = next(e for e in run["events"] if e["event"] == "groom_applied")
    assert applied["not_deleted"] == 2 and applied["deleted"] == 0


def test_age_is_counted_from_the_injected_now(tmp_path):
    """経過日数はフォルダ名の日時と ``now`` で数える（更新日時は使わない）。"""
    now = datetime(2026, 6, 1, 12, 0, 0)
    project, ts = _fixture(tmp_path, now)
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        early, _ = groom.scan(project, log=log, now=now)
        later, _ = groom.scan(project, log=log, now=now + timedelta(days=25))
    assert f"r3:{ts['b']}:audio.wav" not in {item["id"] for item in early}
    assert f"r3:{ts['b']}:audio.wav" in {item["id"] for item in later}


def test_minutes_moved_by_patrol_still_count_as_done(tmp_path):
    """#3205: patrol が議事録を月フォルダへ移しても、同じ名前がちょうど 1 件なら議事録ありとする（#3223 と同じ）。"""
    project = tmp_path
    session = _session(project, "20261001-100000", minutes=True)
    minutes = project / "1_Communication/Minutes"
    (minutes / "202610").mkdir()
    (minutes / "20261001-100000_会議.md").rename(minutes / "202610" / "20261001-100000_会議.md")
    assert groom._minutes_done(project, session)
    (minutes / "メモ").mkdir()
    (minutes / "メモ" / "20261001-100000_会議.md").write_text("同名", encoding="utf-8")
    assert not groom._minutes_done(project, session)  # 同名が複数あれば選ばない
    for path in minutes.rglob("20261001-100000_会議.md"):
        path.unlink()
    assert not groom._minutes_done(project, session)


# ---------------------------------------------------------------------------
# 規則 5: 30 日使っていない会話の会話用フォルダ（#3364）
# ---------------------------------------------------------------------------


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project.resolve()


def _chat_records(project: Path) -> dict[str, bytes]:
    """プロジェクト側の会話の記録（記録・ターン・再開用の記録・ロック）の中身。"""
    root = project / ".doggies/chat"
    return {p.relative_to(project).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _rule5(payload: dict) -> dict[str, dict]:
    return {item["id"]: item for item in payload["candidates"] if item["rule"] == 5}


def _cid(kind: str, key: str, form: str = conversation_folders.PLAIN) -> str:
    return f"r5:{kind}:{key}:{form}"


def test_conversations_unused_30_days_are_candidates_with_size_and_loses(tmp_path, monkeypatch):
    """#3364 AC-5: 30 日以上の会話のフォルダだけが、サイズと「消すと失うもの」つきで候補に出る。"""
    temp = isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    saved = husky_conversation(project, now, 30.01)
    unsaved = husky_conversation(project, now, 30.01, resume=False)
    recent = husky_conversation(project, now, 29)
    doberman = doberman_conversation(project, now, 31)
    folders = {
        ("husky", saved): make_folder("husky", project, saved, size=1000),
        ("husky", unsaved): make_folder("husky", project, unsaved, size=2000),
        ("husky", recent): make_folder("husky", project, recent),
        ("doberman", doberman): make_folder("doberman", project, doberman, size=3000),
    }
    code, payload = _groom(project)
    assert code == 0
    found = _rule5(payload)
    assert {ident: (item["size_bytes"], item["loses"], item["path"]) for ident, item in found.items()} == {
        _cid("husky", saved): (1000, "なし（次に開くと会話の記録から書き戻します）", folders[("husky", saved)].name),
        _cid("husky", unsaved): (2000, "この会話の続きができなくなります", folders[("husky", unsaved)].name),
        _cid("doberman", doberman): (3000, "この会話の続きができなくなります", folders[("doberman", doberman)].name),
    }
    assert {item["continuation"] for item in found.values()} == {"restored", "lost"}
    # 何も消さず、引くために作ったフォルダ（もう一方のパスの形・置き場の確かめ用）は残さない。
    assert set(temp.iterdir()) == set(folders.values())
    scanned = {
        e["payload"]["dog"]: e["payload"] for e in _events(project) if e["event"] == "groom_conversations_scanned"
    }
    husky = scanned["husky"]
    assert (husky["conversations"], husky["kept_recent"], husky["candidates"]) == (3, 1, 2)


def test_unrelated_and_running_conversation_folders_are_not_candidates(tmp_path, monkeypatch):
    """#3364 AC-6: 記録の無い会話・別のプロジェクトの会話・動いている会話のフォルダは候補に出ない。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    other = other.resolve()
    orphan = make_folder("husky", project, f"sk1-{'d' * 32}")
    elsewhere_key = husky_conversation(other, now, 60)
    elsewhere = make_folder("husky", other, elsewhere_key)
    running_key = doberman_conversation(project, now, 60)
    running = make_folder("doberman", project, running_key)
    with conversation_folders.acquire_lock("doberman", project, running_key):
        code, payload = _groom(project)
    assert code == 0
    assert _rule5(payload) == {}
    excluded = [e["payload"] for e in _events(project) if e["event"] == "groom_excluded"]
    assert [(item["id"], item["reason"], item["dog"], item["conversation"]) for item in excluded] == [
        (f"r5:doberman:{running_key}", "conversation_busy", "doberman", running_key)
    ]
    assert exists(orphan) and exists(elsewhere) and exists(running)


def test_only_deletes_the_selected_conversation_folder(tmp_path, monkeypatch):
    """#3364 AC-7: 選んだフォルダだけが消え、名前とサイズが RunLog に残る。会話の記録は変わらない。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    chosen = husky_conversation(project, now, 45)
    other = doberman_conversation(project, now, 45)
    chosen_folder = make_folder("husky", project, chosen, size=1500)
    other_folder = make_folder("doberman", project, other)
    _groom(project)
    before = _chat_records(project)
    code, report = _groom(project, _cid("husky", chosen))
    assert code == 0
    assert report["deleted"] == [
        {"id": _cid("husky", chosen), "rule": 5, "path": chosen_folder.name, "size_bytes": 1500}
    ]
    assert not exists(chosen_folder) and exists(other_folder)
    assert _chat_records(project) == before
    deleted = [e["payload"] for e in _events(project) if e["event"] == "groom_deleted"]
    assert [(d["path"], d["size_bytes"], d["dog"], d["conversation"]) for d in deleted] == [
        (chosen_folder.name, 1500, "husky", chosen)
    ]
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    assert result.exit_code == 0
    run = next(r for r in json.loads(result.output)["runs"] if "groom_applied" in str(r["events"]))
    assert [e for e in run["events"] if e["event"] == "groom_deleted"] == [
        {
            "event": "groom_deleted",
            "id": _cid("husky", chosen),
            "dog": "husky",
            "conversation": chosen,
            "rule": 5,
            "size_bytes": 1500,
            "path": chosen_folder.name,
        }
    ]


def test_conversation_conditions_are_checked_again_when_applying(tmp_path, monkeypatch):
    """プランの後に使った会話・プランのパスを書き換えた候補は消さない。プランのパスでは消さない。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    used = husky_conversation(project, now, 45)
    rewritten = doberman_conversation(project, now, 45)
    used_folder = make_folder("husky", project, used)
    rewritten_folder = make_folder("doberman", project, rewritten)
    victim = make_folder("husky", project, f"sk1-{'e' * 32}")
    _groom(project)
    husky_journal.write_turn(
        project,
        run_id=f"tk1-{'f' * 32}",
        prompt="p",
        reply="r",
        session_id="sid",
        resume_session_id=None,
        chat_key=used,
    )
    plan_path = project / ".doggies/doberman/groom/plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    for item in plan["candidates"]:
        if item["id"] == _cid("doberman", rewritten):
            item["path"] = victim.name
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    code, report = _groom(project, _cid("husky", used), _cid("doberman", rewritten))
    assert code == 1
    assert report["deleted"] == []
    assert {(item["id"], item["reason"]) for item in report["kept"]} == {
        (_cid("husky", used), "too_recent"),
        (_cid("doberman", rewritten), "plan_entry_mismatch"),
    }
    assert exists(used_folder) and exists(rewritten_folder) and exists(victim)


@pytest.mark.skipif(os.name != "nt", reason="拡張長のパスの形・260 文字・読み取り専用の属性は Windows のもの")
def test_extended_path_folder_with_long_paths_and_read_only_files_is_removed(tmp_path, monkeypatch):
    """desktop が拡張長のパスで始めた会話のフォルダも候補に出て、長いパスと読み取り専用のファイルごと消える。"""
    temp = isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    key = husky_conversation(project, now, 45)
    folder = make_folder("husky", project, key, conversation_folders.EXTENDED)
    deep = Path(long_path(folder))
    for index in range(6):
        deep = deep / (f"{index}" * 50)
    deep.mkdir(parents=True)
    leaf = deep / "pack-0123.pack"
    leaf.write_bytes(b"y" * 10)
    os.chmod(leaf, stat.S_IREAD)
    assert len(str(leaf)) - len(long_path("C:\\")) + len("C:\\") > 300
    _, payload = _groom(project)
    item = _rule5(payload)[_cid("husky", key, conversation_folders.EXTENDED)]
    assert (item["path"], item["size_bytes"]) == (folder.name, 1010)
    code, report = _groom(project, item["id"])
    assert code == 0 and report["freed_bytes"] == 1010
    assert not exists(folder)
    assert list(temp.iterdir()) == []


def test_plan_in_use_reports_retry_and_keeps_previous_plan(tmp_path):
    """#3455: plan.json をほかのプロセスが開いていたら、待ってもう一度と伝えて終了コード 1。前のプランは残り、
    一時ファイルは残らない。doctor は理由と OS の番号を読める。閉じた後の再実行は候補つきで通る。"""
    winapi = pytest.importorskip("_winapi", reason="Windows の共有違反（winerror 32）")

    project = tmp_path / "project"
    meeting = _ts(datetime.now(), 40)
    session = _session(project, meeting, minutes=True)
    audio = session / "audio.wav"
    original_audio = audio.read_bytes()
    code, first = _groom(project)
    assert code == 0 and first["candidates"]
    plan_path = project / ".doggies/doberman/groom/plan.json"
    before = plan_path.read_bytes()

    handle = winapi.CreateFile(str(plan_path), winapi.GENERIC_READ, 0, 0, winapi.OPEN_EXISTING, 0, 0)
    try:
        result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json"])
    finally:
        winapi.CloseHandle(handle)
    assert result.exit_code == 1
    envelope = json.loads(result.stdout.strip().splitlines()[-1])
    assert (envelope["event"], envelope["level"]) == ("error", "error")
    assert envelope["payload"]["reason"] == "plan_in_use"
    assert "plan.json" in envelope["payload"]["message"]
    assert "もう一度" in envelope["payload"]["message"]
    assert plan_path.read_bytes() == before
    assert list(plan_path.parent.glob("*.tmp")) == []

    summary = _summary(project)
    assert summary["status"] == "failed"
    assert summary["failed_reasons"] == [{"reason": "plan_in_use", "winerror": 32}]
    failed = [e for e in _events(project) if e["event"] == "groom_plan_save_failed"]
    assert len(failed) == 1
    assert failed[0]["level"] == "error"
    assert failed[0]["stage"] == "groom"
    assert {"reason": "plan_in_use", "winerror": 32, "file": "plan.json"}.items() <= failed[0]["payload"].items()

    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(doctor.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_plan_save_failed" in str(r["events"]))
    event = next(e for e in run["events"] if e["event"] == "groom_plan_save_failed")
    assert (event["reason"], event["winerror"], event["file"]) == ("plan_in_use", 32, "plan.json")
    assert event["candidates"] == len(first["candidates"])
    assert "groom_plan_save_failed" in run["failures"]

    # 閉じた後に実行し直すと、候補つきでプランを保存できる。
    code, retried = _groom(project)
    assert code == 0
    assert {item["id"] for item in retried["candidates"]} == {item["id"] for item in first["candidates"]}
    saved = json.loads(plan_path.read_text(encoding="utf-8"))
    assert saved["run_id"] != json.loads(before)["run_id"]
    assert list(plan_path.parent.glob("*.tmp")) == []
    assert audio.read_bytes() == original_audio


def _publish_fixture(tmp_path: Path) -> tuple[Path, Path, bytes]:
    project = tmp_path / "project"
    folder = project / groom.PLAN_RELDIR
    folder.mkdir(parents=True)
    original = b'{"version": 1}\n'
    (folder / groom.PLAN_NAME).write_bytes(original)
    return project, folder, original


def test_failed_replacement_removes_only_its_temporary_and_keeps_the_original(tmp_path, monkeypatch):
    """#3455: 置き換えに失敗したら、作った一時ファイルだけを消し、元のファイルと元の例外を残す。"""
    project, folder, original = _publish_fixture(tmp_path)
    foreign = folder / ".0badc0de.tmp"
    foreign.write_bytes(b"other")
    failure = PermissionError(13, "in use")

    def refuse(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(groom.records.os, "replace", refuse)
    with pytest.raises(PermissionError) as raised:
        groom.records.publish_document(project, groom.PLAN_RELDIR, groom.PLAN_NAME, {"version": 2})
    assert raised.value is failure
    assert (folder / groom.PLAN_NAME).read_bytes() == original
    assert list(folder.glob("*.tmp")) == [foreign]


def test_temporary_that_could_not_be_created_is_not_removed(tmp_path, monkeypatch):
    """#3455: 一時ファイルを作れなかった（同じ名前が既にある）ときは、その名前のファイルを消さない。"""
    project, folder, original = _publish_fixture(tmp_path)
    foreign = folder / ".0badc0de.tmp"
    foreign.write_bytes(b"other")
    monkeypatch.setattr(groom.records, "_temporary_name", lambda: foreign.name)
    with pytest.raises(FileExistsError):
        groom.records.publish_document(project, groom.PLAN_RELDIR, groom.PLAN_NAME, {"version": 2})
    assert foreign.read_bytes() == b"other"
    assert (folder / groom.PLAN_NAME).read_bytes() == original


def test_exclusive_publication_keeps_an_existing_reservation(tmp_path):
    """#3455: 初回の排他作成は、既にある名前を消さずに失敗する（予約を守る）。"""
    project, folder, original = _publish_fixture(tmp_path)
    with pytest.raises(FileExistsError):
        groom.records.publish_document(project, groom.PLAN_RELDIR, groom.PLAN_NAME, {"version": 2}, exclusive=True)
    assert (folder / groom.PLAN_NAME).read_bytes() == original
    assert list(folder.glob("*.tmp")) == []


def test_other_os_errors_on_plan_save_are_not_reported_as_in_use(tmp_path, monkeypatch):
    """#3455: 共有違反（winerror 32）以外の保存の失敗は、使用中と言い換えずにそのまま上げる。"""
    project = tmp_path / "project"
    project.mkdir()

    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(groom.records, "publish_document", refuse)
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json"])
    assert result.exit_code != 0
    assert "plan_in_use" not in result.output
    assert result.exception is not None
    assert _summary(project)["status"] == "failed"
    assert not any(e["event"] == "groom_plan_save_failed" for e in _events(project))


# ---------------------------------------------------------------------------
# 走査の単位ごとの途中経過（#3607）
# ---------------------------------------------------------------------------


def _lines(result) -> list[dict]:
    return [json.loads(line) for line in result.stdout.strip().splitlines()]


def test_progress_streams_each_unit_then_the_unchanged_final_plan(tmp_path):
    """#3607: --progress は単位ごとの groom_scanned を出してから、保存したプランと同じ groom_planned を出す。"""
    project, _ = _fixture(tmp_path, datetime.now())
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--progress"])
    assert result.exit_code == 0, result.output
    lines = _lines(result)
    scanned, final = lines[:-1], lines[-1]
    assert [line["event"] for line in scanned] == ["groom_scanned"] * 3
    assert final["event"] == "groom_planned"
    by_unit = {line["payload"]["unit"]: line["payload"] for line in scanned}
    assert {unit: payload["rules"] for unit, payload in by_unit.items()} == {
        "sessions": [1, 2, 3],
        "logs": [4],
        "conversations": [5],
    }
    streamed = [item for payload in by_unit.values() for item in payload["candidates"]]
    assert sorted(streamed, key=lambda c: c["id"]) == sorted(final["payload"]["candidates"], key=lambda c: c["id"])
    for payload in by_unit.values():
        assert {item["rule"] for item in payload["candidates"]} <= set(payload["rules"])
        assert payload["total_bytes"] == sum(item["size_bytes"] for item in payload["candidates"])
        assert all({"reason_text", "loses"} <= item.keys() for item in payload["candidates"])
    plan = json.loads((project / ".doggies/doberman/groom/plan.json").read_text(encoding="utf-8"))
    assert [c["id"] for c in plan["candidates"]] == [c["id"] for c in final["payload"]["candidates"]]
    assert set(final["payload"]) == {"candidates", "excluded", "total_bytes", "plan_path", "notice"}


def test_without_progress_the_output_is_one_final_line(tmp_path):
    """#3607: --progress を付けなければ、出力は今までどおり groom_planned の 1 行だけ。"""
    project, _ = _fixture(tmp_path, datetime.now())
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json"])
    assert result.exit_code == 0
    assert [line["event"] for line in _lines(result)] == ["groom_planned"]


@pytest.mark.parametrize("extra", [[], ["--json", "--only", "r1:x:onsite.wav"]])
def test_progress_needs_json_and_a_plan_run(tmp_path, extra):
    project = tmp_path / "project"
    project.mkdir()
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--progress", *extra])
    assert result.exit_code == 2
    assert "--progress" in result.output
    assert not (project / ".doggies/doberman/groom/plan.json").exists()


def test_slow_unit_does_not_hold_back_the_others_and_order_stays_fixed(tmp_path, monkeypatch):
    """#3607: 会議フォルダの走査が終わらなくても、ほかの単位の結果は先に届く。結果と RunLog の順は単位の順。"""
    import threading

    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        expected, expected_excluded = groom.scan(project, log=log, now=now)

    others_done = threading.Event()
    original = groom._scan_sessions

    def slow_sessions(*args):
        assert others_done.wait(timeout=10), "ほかの単位が会議フォルダの走査を待っていた"
        return original(*args)

    monkeypatch.setattr(groom, "_scan_sessions", slow_sessions)
    arrived: list[str] = []

    def on_scanned(unit, rules, candidates):
        arrived.append(unit)
        assert all(item["rule"] in rules for item in candidates)
        if {"logs", "conversations"} <= set(arrived):
            others_done.set()

    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        candidates, excluded = groom.scan(project, log=log, now=now, on_scanned=on_scanned)
        events_path = log.events_path
    assert arrived[-1] == "sessions" and sorted(arrived) == ["conversations", "logs", "sessions"]
    # 先の scan の RunLog が規則 4 の数に入るので、規則 1〜3 で比べる（会議フォルダの結果は同じになる）。
    assert [c["id"] for c in candidates if c["rule"] <= 3] == [c["id"] for c in expected if c["rule"] <= 3]
    assert candidates == sorted(candidates, key=lambda c: (c["rule"], c["path"]))
    assert [e for e in excluded if "rule" in e and e["rule"] <= 3] == [
        e for e in expected_excluded if "rule" in e and e["rule"] <= 3
    ]
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    units = [e["payload"]["unit"] for e in events if e["event"] == "groom_scanned"]
    assert units == ["sessions", "logs", "conversations"]
    assert all(isinstance(e["payload"]["elapsed_ms"], int) for e in events if e["event"] == "groom_scanned")


def test_scan_units_each_see_the_callers_contextvars(tmp_path, monkeypatch):
    """#3607: 各単位のワーカーは呼び手の ContextVar（現在の RunLog 等）を見る。単位ごとに別のコピーで走る。"""
    from doggies.services.runlog import current_runlog

    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    seen: dict[str, object] = {}

    def probe(unit, original):
        def wrapper(*args):
            seen[unit] = current_runlog()
            return original(*args)

        return wrapper

    for unit in ("sessions", "logs", "conversations"):
        name = f"_scan_{unit}"
        monkeypatch.setattr(groom, name, probe(unit, getattr(groom, name)))
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        groom.scan(project, log=log, now=now)
        assert all(seen[unit] is log for unit in ("sessions", "logs", "conversations"))
    assert set(seen) == {"sessions", "logs", "conversations"}


def test_a_failed_unit_saves_no_plan_and_names_the_unit(tmp_path, monkeypatch):
    """#3607: 1 単位でも失敗したら、ほかの単位が届いていてもプランを作らない（前のプランは残す）。
    doctor は単位を読める。"""
    project, _ = _fixture(tmp_path, datetime.now())
    code, first = _groom(project)
    assert code == 0 and first["candidates"]
    plan_path = project / ".doggies/doberman/groom/plan.json"
    before = plan_path.read_bytes()

    def broken(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(groom, "_scan_conversations", broken)
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--progress"])
    assert result.exit_code != 0
    assert "groom_planned" not in result.stdout
    assert plan_path.read_bytes() == before
    assert _summary(project)["status"] == "failed"
    events = _events(project)
    failed = [e for e in events if e["event"] == "groom_scan_failed"]
    assert [(e["level"], e["payload"]["unit"], e["payload"]["reason"]) for e in failed] == [
        ("error", "conversations", "RuntimeError")
    ]
    assert sorted(e["payload"]["unit"] for e in events if e["event"] == "groom_scanned") == ["logs", "sessions"]
    assert not any(e["event"] in ("groom_candidate", "groom_planned") for e in events)

    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(doctor.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_scan_failed" in str(r["events"]))
    event = next(e for e in run["events"] if e["event"] == "groom_scan_failed")
    assert (event["unit"], event["reason"]) == ("conversations", "RuntimeError")
    assert "groom_scan_failed" in run["failures"]


def _read_only(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#39）")
def test_read_only_run_folder_and_subfolder_are_removed(tmp_path):
    """#39 AC-1: 読み取り専用の属性が付いた規則 4 の run フォルダとその下のフォルダも消え、サイズは中身の論理サイズ。"""
    project = _project(tmp_path)
    now = datetime.now()
    logs = project / LOGS_DIR / "doberman"
    for days in range(31, 31 + groom.KEEP_NEWEST_RUNS):  # 新しい 20 件は残るので、その外に置く
        (logs / f"{_ts(now, days)}-status").mkdir(parents=True)
    run = logs / f"{_ts(now, 55)}-status"
    sub = run / "sub"
    sub.mkdir(parents=True)
    (sub / "a.txt").write_bytes(b"x" * 7)
    (run / "events.jsonl").write_bytes(b"y" * 3)
    for folder in (sub, run):
        _read_only(folder)
    _, payload = _groom(project)
    item = next(i for i in payload["candidates"] if i["rule"] == 4 and i["path"].endswith(run.name))
    code, report = _groom(project, item["id"])
    assert code == 0 and not report["failed"]
    assert [d["size_bytes"] for d in report["deleted"]] == [10]
    assert not run.exists()


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#39）")
def test_read_only_transcription_folder_is_removed(tmp_path):
    """#39 AC-2: 規則 2 の ``transcription/`` 自身が読み取り専用でも消える。"""
    project = tmp_path / "project"
    meeting = _ts(datetime.now(), 40)
    session = _session(project, meeting, minutes=True)
    folder = session / "transcription"
    (folder / "abc").mkdir(parents=True)
    (folder / "abc/part-0.json").write_text("{}", encoding="utf-8")
    _read_only(folder)
    _, payload = _groom(project)
    ids = [i["id"] for i in payload["candidates"] if i["rule"] == 2]
    assert ids
    _, report = _groom(project, *ids)
    assert not report["failed"] and not folder.exists()


@pytest.mark.parametrize(
    ("number", "reason"),
    [
        ({"errno": 13, "winerror": 5}, "access_denied"),
        ({"errno": 13, "winerror": 32}, "in_use"),
        ({"errno": 5}, "os_error"),
    ],
)
def test_os_refusal_becomes_a_named_reason_with_stage_entry_and_numbers(tmp_path, number, reason):
    """#39 AC-4 / AC-6: OS の拒否は理由名になり、段階・パス・OS の番号・元の型名が記録に残る（OS を問わない部分）。"""
    exc = PermissionError(number["errno"], "denied")
    if "winerror" in number:
        exc.winerror = number["winerror"]  # type: ignore[attr-defined]
    failed = groom.GroomDeleteFailed("rmdir", tmp_path / "a" / "b", exc)
    outcome, record = groom._failed({"id": "i", "rule": 4}, "p", failed, tmp_path)
    assert (outcome, record["reason"], record["stage"], record["entry"], record["error"]) == (
        "failed",
        reason,
        "rmdir",
        "a/b",
        "PermissionError",
    )
    assert {k: record[k] for k in ("errno", "winerror") if k in record} == number


# ---------------------------------------------------------------------------
# 標準入力で渡す選択（Issue #281）
# ---------------------------------------------------------------------------


def _groom_stdin(project: Path, line: bytes, *extra: str):
    return CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--only-stdin", *extra], input=line)


def _old_runs(project: Path, count: int) -> list[str]:
    """規則 4 の候補になる古い実行 ``count`` 件と、残る新しい 20 件を作り、候補の id を返す。"""
    now = datetime.now()
    names = [f"{_ts(now, 31 + i)}-status" for i in range(groom.KEEP_NEWEST_RUNS + count)]
    for name in names:
        (project / LOGS_DIR / "husky" / name).mkdir(parents=True)
        (project / LOGS_DIR / "husky" / name / "summary.json").write_text("{}", encoding="utf-8")
    return [f"r4:husky:{name}" for name in names[groom.KEEP_NEWEST_RUNS :]]


def test_stdin_selection_over_the_windows_limit_is_applied_without_eof(tmp_path):
    """AC-2: 引数なら 32,767 文字を超える選択を、1 回の起動で消せる。標準入力は開いたままで、EOF を待たない。"""
    project = _project(tmp_path)
    ids = _old_runs(project, 1_063)
    chosen, left = ids[:-1], ids[-1]
    _groom(project)
    command = [sys.executable, "-c", "from doggies.cli import cli; cli()", "doberman", "groom", str(project), "--json"]
    old_way = [*command, *(arg for ident in chosen for arg in ("--only", ident))]
    assert len(subprocess.list2cmdline(old_way)) > 32_767
    if os.name == "nt":  # 旧方式は起動そのものが WinError 206 で失敗する（1 件も消えない）。
        with pytest.raises(OSError) as refused:
            subprocess.run(old_way, check=False)
        assert refused.value.winerror == 206  # type: ignore[attr-defined]
    args = [*command, "--only-stdin"]
    assert not any("r4:" in arg for arg in args)
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        watchdog = threading.Timer(120, proc.kill)  # EOF を待つ退行なら、ここで止めて失敗にする
        watchdog.start()
        try:
            proc.stdin.write(json.dumps(chosen).encode() + b"\n")
            proc.stdin.flush()
            report = json.loads(proc.stdout.readline())["payload"]
            assert proc.wait() == 0
        finally:
            watchdog.cancel()
    assert {item["id"] for item in report["deleted"]} == set(chosen)
    assert report["failed"] == []
    assert [item["id"] for item in report["kept"]] == [left]
    assert len(list((project / LOGS_DIR / "husky").iterdir())) == groom.KEEP_NEWEST_RUNS + 1
    received = [e["payload"] for e in _events(project) if e["event"] == "groom_selection_received"]
    assert [(e["selected"], e["unique"]) for e in received] == [(1_062, 1_062)]
    assert received[0]["args_chars"] < 1_000 < 32_767 < received[0]["stdin_bytes"]


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (b"", "selection_missing"),
        (b"\n", "selection_missing"),
        (b"[]\n", "selection_empty"),
        (b'["r3:a:audio.wav"\n', "selection_not_json"),
        (b'["\xff"]\n', "selection_not_json"),
        (b'{"ids": []}\n', "selection_not_list"),
        (b'["SELECTED", ""]\n', "selection_invalid_id"),
        (b'["SELECTED", 1]\n', "selection_invalid_id"),
    ],
)
def test_broken_stdin_selection_deletes_nothing_and_keeps_the_plan(tmp_path, line, reason):
    """AC-3・AC-5: 入力が壊れていれば全件を中止し、調べ直さず、プランも変えない。診断には大きさだけが残る。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    plan = project / groom.PLAN_RELDIR / groom.PLAN_NAME
    before, files = plan.read_bytes(), _files(project)
    selected = f"r3:{ts['a']}:audio.wav"
    result = _groom_stdin(project, line.replace(b"SELECTED", selected.encode()))
    assert result.exit_code == 1
    envelope = json.loads(result.stdout.strip().splitlines()[-1])
    assert (envelope["event"], envelope["payload"]["reason"]) == ("error", reason)
    assert plan.read_bytes() == before and _files(project) == files
    events = _events(project)
    assert not {"groom_scanned", "groom_planned", "groom_deleted"} & {e["event"] for e in events}
    assert selected not in json.dumps(events, ensure_ascii=False)
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    refused = [e for run in json.loads(doctor.output)["runs"] for e in run["events"] if e["event"] == "groom_refused"]
    assert [(e["reason"], e["source"], e["stdin_bytes"] > 0) for e in refused] == [(reason, "stdin", line != b"")]
    assert refused[0]["args_chars"] > 0


@pytest.mark.parametrize("extra", [("--only", "r3:a:audio.wav"), ("--progress",)])
def test_stdin_selection_is_not_combined_with_other_modes(tmp_path, extra):
    """AC-3: ``--only`` や ``--progress`` とは併用できず、何も始めない。"""
    project, _ = _fixture(tmp_path, datetime.now())
    _groom(project)
    plan = project / groom.PLAN_RELDIR / groom.PLAN_NAME
    before, files = plan.read_bytes(), _files(project)
    result = _groom_stdin(project, b'["r3:a:audio.wav"]\n', *extra)
    assert result.exit_code != 0
    assert plan.read_bytes() == before and _files(project) == files


def test_unreadable_stdin_selection_names_the_os_error(tmp_path, monkeypatch):
    """AC-5: 標準入力を読めないときは、OS の番号が残る。"""
    project, _ = _fixture(tmp_path, datetime.now())

    class Broken:
        def readline(self) -> bytes:
            raise OSError(5, "Input/output error")

    monkeypatch.setattr(groom.sys, "stdin", SimpleNamespace(buffer=Broken()))
    assert groom.run_groom(str(project), only=(), only_stdin=True, json_output=False) == 1
    refused = [e["payload"] for e in _events(project) if e["event"] == "groom_refused"]
    assert [(e["reason"], e["errno"]) for e in refused] == [("selection_unreadable", 5)]


def test_stdin_selection_deletes_duplicates_once_and_keeps_unknown_ids(tmp_path):
    """AC-4: 重複は 1 回だけ消し、プランに無い id は保留にする。プランに無い id だけなら何も消さない。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    audio, unknown = f"r3:{ts['a']}:audio.wav", "r3:20000101-000000:audio.wav"
    files = _files(project)
    result = _groom_stdin(project, json.dumps([unknown]).encode() + b"\n")
    report = json.loads(result.stdout.strip().splitlines()[-1])["payload"]
    assert result.exit_code == 1 and report["deleted"] == [] and _files(project) == files
    result = _groom_stdin(project, json.dumps([audio, audio, unknown]).encode() + b"\r\n")
    report = json.loads(result.stdout.strip().splitlines()[-1])["payload"]
    assert result.exit_code == 1
    assert [item["id"] for item in report["deleted"]] == [audio]
    assert {"id": unknown, "reason": "not_in_plan"} in report["kept"]
    assert files - _files(project) == {f".doggies/sessions/{ts['a']}/audio.wav"}
