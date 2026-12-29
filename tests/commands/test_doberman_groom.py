"""doberman groom: 規則で選んだ候補だけを、利用者が選んだときにだけ消す（#3203）。"""

from __future__ import annotations

import json
import os
import stat
import wave
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.commands import pinned_files
from doggies.cli import cli
from doggies.commands import conversation_folders, saved_conversations, session_lock
from doggies.commands.doberman import groom, records
from doggies.paths import LOGS_DIR, long_path
from doggies.services.runlog import RunLog
from doggies.services.runlog_paths import project_logs

from tests.commands.conversation_folder_fixtures import (
    doberman_conversation,
    exists,
    husky_conversation,
    save_turn,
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
            run = project_logs(project) / dog / f"{_ts(now, days)}-status"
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
    run = sorted((project_logs(project) / "doberman").glob("*-groom*"))[-1]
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
    run = sorted((project_logs(project) / "doberman").glob("*-groom*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _ids(payload: dict, rule: int) -> set[str]:
    return {item["id"] for item in payload["candidates"] if item["rule"] == rule}


def _fail_delete_in(monkeypatch, session_name: str) -> None:
    """この会議フォルダの中の削除だけを失敗させる。"""
    delete = groom._delete

    def fail_one(root, parent, name, **kwargs):
        if parent.name == session_name:
            raise PermissionError()
        return delete(root, parent, name, **kwargs)

    monkeypatch.setattr(groom, "_delete", fail_one)


def test_automatic_keeps_new_rules_manual_by_default(tmp_path, monkeypatch):
    from doggies.commands.doberman.groom_rules import Rule

    project, _ = _fixture(tmp_path, datetime.now())
    monkeypatch.setitem(groom.RULES, 9, Rule(unit="sessions", reason="new", text="", loses=""))
    monkeypatch.setattr(groom, "scan", lambda *a, **kw: ([{"id": "new", "rule": 9}], [], []))
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        assert not groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)


def test_patrol_groom_deletes_recordings_30_days_after_meeting_with_partial_failure(tmp_path, monkeypatch):
    """Issue #567 AC-1（未設定）: 会議から 30 日以上の録音・途中経過だけ消え、新しい会議は残る。失敗は数で残す。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    expired = make_folder("husky", project, husky_conversation(project, now, 45))
    recent = make_folder("doberman", project, doberman_conversation(project, now, 1))
    sessions = project / ".doggies/sessions"
    _fail_delete_in(monkeypatch, ts["c"])
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        assert groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: False)
        assert (sessions / ts["a"] / "audio.wav").exists()
        assert groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)
    assert not (sessions / ts["a"] / "audio.wav").exists()
    assert not (sessions / ts["a"] / "transcription").exists()
    assert not (sessions / ts["d"] / "audio.wav").exists()
    assert (sessions / ts["c"] / "audio.wav").exists()  # 失敗した 1 件
    for name in ("transcript.txt", "manifest.json", ".post-meeting-result.json"):
        assert (sessions / ts["a"] / name).exists()
    assert (project / f"1_Communication/Minutes/{ts['a']}_会議.md").is_file()
    for key in ("b", "e", "g"):
        assert list((sessions / ts[key]).glob("*.wav"))
    assert not list((project_logs(project) / "husky").iterdir())  # #571: 30 日以上は直近 20 件も消える
    assert not exists(expired) and exists(recent)
    path = next(project_logs(project).glob("doberman/*-patrol-all/events.jsonl"))
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    summary = next(e["payload"] for e in events if e["event"] == "groom_applied")
    assert summary["deleted"] > 0 and summary["failed"] == 1
    kept = {e["payload"]["id"]: e["payload"]["reason"] for e in events if e["event"] == "groom_kept"}
    assert kept[f"r3:{ts['b']}:audio.wav"] == kept[f"r1:{ts['e']}:onsite.wav"] == "too_recent"


def test_patrol_groom_keeps_every_recording_when_the_setting_is_off(tmp_path, monkeypatch):
    """Issue #567 AC-2: OFF なら新旧の会議の録音・途中経過はすべて残り、ログ等は従来どおり整理される。"""
    from doggies.commands import project_settings

    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    project_settings.set_value(project, "doberman.auto_delete_recordings", "false")
    sessions = project / ".doggies/sessions"
    before = {path for path in sessions.rglob("*")}
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        assert groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)
    assert {path for path in sessions.rglob("*") if ".lock" not in path.name} >= before
    assert not list((project_logs(project) / "husky").iterdir())  # #571: 30 日以上は直近 20 件も消える
    path = next(project_logs(project).glob("doberman/*-patrol-all/events.jsonl"))
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    kept = {e["payload"]["id"]: e["payload"]["reason"] for e in events if e["event"] == "groom_kept"}
    assert kept[f"r3:{ts['a']}:audio.wav"] == kept[f"r2:{ts['a']}:transcription"] == "permission_required"
    assert kept[f"r1:{ts['e']}:onsite.wav"] == "permission_required"
    assert not [e for e in events if e["event"] == "groom_deleted" and e["payload"].get("session")]


@pytest.mark.parametrize("setting", [None, "true"])
@pytest.mark.parametrize(
    ("offset", "deleted"), [(timedelta(seconds=-1), False), (timedelta(0), True), (timedelta(days=3), True)]
)
def test_automatic_deletes_exactly_from_30_days_after_the_meeting(tmp_path, setting, offset, deleted):
    """Issue #567 AC-1: 時刻を固定し、会議から 30 日直前は全対象が残り、ちょうど 30 日とそれ以降は全対象が消える。"""
    from doggies.commands import project_settings

    meeting = datetime(2026, 6, 1, 12, 0, 0)
    project = tmp_path / "project"
    folder = _session(project, meeting.strftime("%Y%m%d-%H%M%S"), minutes=False)
    _wav(folder / "onsite.wav")
    _wav(folder / "remote.wav")
    (folder / "transcription").mkdir()
    (folder / "audio.m4a").write_bytes(b"m4a")
    if setting is not None:
        project_settings.set_value(project, "doberman.auto_delete_recordings", setting)
    targets = ("onsite.wav", "remote.wav", "transcription", "audio.wav", "audio.m4a")
    clock = lambda: meeting + timedelta(days=30) + offset  # noqa: E731
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        groom.automatic(project, log, clock=clock, execute_if=lambda _: True)
    assert [(folder / name).exists() for name in targets] == [not deleted] * len(targets)
    assert (folder / "transcript.txt").is_file() and (folder / "manifest.json").is_file()


def test_plan_lists_candidates_and_deletes_nothing(tmp_path):
    """AC-1。Issue #350 AC-1: 候補の一覧は保存せず、最後の envelope に保存先も無い。"""
    project, _ = _fixture(tmp_path, datetime.now())
    before = _files(project)
    code, payload = _groom(project)
    assert code == 0
    assert payload["candidates"]
    for item in payload["candidates"]:
        assert {"id", "rule", "path", "size_bytes", "reason", "reason_text", "loses"} <= item.keys()
        assert item["size_bytes"] > 0
    assert "plan_path" not in payload and payload["failed_units"] == []
    assert not (project / ".doggies/doberman/groom").exists()
    assert _files(project) == before


@pytest.mark.parametrize("minutes", [True, False])
@pytest.mark.parametrize("transcript", ["発言", "  \n", None])
@pytest.mark.parametrize("mixed", ["complete", "incomplete", "missing"])
def test_every_recording_and_transcription_work_is_offered_whatever_else_the_meeting_has(
    tmp_path, minutes, transcript, mixed
):
    """Issue #567 AC-3: 合成の成否・議事録・文字起こし本文によらず、新旧の会議の録音と途中経過が規則 1〜3 に出る。"""
    now = datetime.now()
    project = tmp_path / "project"
    for days in (2, 40):
        folder = _session(
            project, _ts(now, days), minutes=minutes, transcript=transcript or "", audio=mixed == "complete"
        )
        if transcript is None:
            (folder / "transcript.txt").unlink()
        if mixed == "incomplete":
            (folder / "audio.wav").write_bytes(b"RIFF")
        _wav(folder / "onsite.wav")
        _wav(folder / "remote.wav")
        (folder / "transcription").mkdir()
    _, payload = _groom(project)
    names = ("onsite.wav", "remote.wav", "transcription") + (() if mixed == "missing" else ("audio.wav",))
    rules = {"onsite.wav": 1, "remote.wav": 1, "transcription": 2, "audio.wav": 3}
    expected = {f"r{rules[name]}:{_ts(now, days)}:{name}" for days in (2, 40) for name in names}
    assert {item["id"] for item in payload["candidates"]} == expected
    assert payload["excluded"] == []


def test_old_recording_deletion_keeps_the_rest_and_the_recordings_list_works(tmp_path):
    """Issue #532 AC-5・AC-8・AC-11。Issue #567 AC-4: 30 日未満の録音も手動で選んで消せる。"""
    now = datetime.now()
    project = tmp_path / "project"
    kept = _session(project, _ts(now, 40), minutes=False)
    lost = _session(project, _ts(now, 1), minutes=False, transcript="")
    before = _files(project)
    ids = [f"r3:{folder.name}:audio.wav" for folder in (kept, lost)]
    code, report = _groom(project, *ids)
    assert code == 0 and [item["id"] for item in report["deleted"]] == ids
    removed = {f".doggies/sessions/{folder.name}/audio.wav" for folder in (kept, lost)}
    assert before - _files(project) == removed
    deleted = [e["payload"] for e in _events(project) if e["event"] == "groom_deleted"]
    assert [(e["rule"], e["session"]) for e in deleted] == [(3, kept.name), (3, lost.name)]
    assert all(e["size_bytes"] > 0 for e in deleted)
    result = CliRunner().invoke(cli, ["shepherd", "list-recordings", str(project), "--json"])
    assert result.exit_code == 0
    recordings = json.loads(result.stdout.strip().splitlines()[-1])["payload"]["recordings"]
    assert [(item["session_ts"], item["minutes_rel"]) for item in recordings] == [(kept.name, None)]
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project)])
    assert ids[0] in doctor.output and ids[1] in doctor.output


def test_recording_conditions_are_checked_again_when_applying(tmp_path):
    """Issue #532 AC-7・AC-11。Issue #567 AC-6: 使用中・リンク・旧規則 7 の id は消さず、30 日未満は手動なら消す。"""
    now = datetime.now()
    project = tmp_path / "project"
    busy = _session(project, _ts(now, 40), minutes=False)
    recent = _session(project, _ts(now, 29), minutes=False)
    outside = _session(tmp_path / "other", _ts(now, 50), minutes=False)
    linked = project / ".doggies/sessions" / outside.name
    make_dir_link(linked, outside)
    reasons = {
        f"r3:{busy.name}:audio.wav": "session_busy",
        f"r3:{linked.name}:audio.wav": "linked_entry",
        f"r3:{busy.name}:transcript.txt": "path_not_allowed",
        f"r7:{recent.name}:audio.wav": "path_not_allowed",
    }
    with session_lock.acquire_session_lock(project, busy.name, dog="shepherd"):
        code, report = _groom(project, *reasons, f"r3:{recent.name}:audio.wav")
    assert code == 1 and [item["id"] for item in report["deleted"]] == [f"r3:{recent.name}:audio.wav"]
    assert {item["id"]: item["reason"] for item in report["kept"] + report["failed"]} == reasons
    assert all((folder / "audio.wav").is_file() for folder in (busy, outside))
    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project)])
    for ident, reason in reasons.items():
        assert ident in doctor.output and reason in doctor.output


def test_automatic_rechecks_lock_links_and_retention_under_the_lock(tmp_path, monkeypatch):
    """Issue #567 AC-6: 自動の適用は、走査後に使用中・リンク・設定 OFF になった対象を消さない。"""
    from doggies.commands import project_settings

    now = datetime.now()
    project = tmp_path / "project"
    busy, linked, old = (_session(project, _ts(now, days), minutes=False) for days in (40, 41, 42))
    outside = tmp_path / "outside"
    outside.mkdir()
    real_apply = groom.apply

    def change_then_apply(*args, **kwargs):
        (linked / "audio.wav").unlink()
        make_dir_link(linked / "audio.wav", outside)
        with session_lock.acquire_session_lock(project, busy.name, dog="shepherd"):
            return real_apply(*args, **kwargs)

    monkeypatch.setattr(groom, "apply", change_then_apply)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)
    kept = {e["payload"]["id"]: e["payload"]["reason"] for e in _run_log_events(project) if e["event"] == "groom_kept"}
    assert kept == {f"r3:{busy.name}:audio.wav": "session_busy", f"r3:{linked.name}:audio.wav": "linked_entry"}
    assert (busy / "audio.wav").is_file() and os.path.lexists(linked / "audio.wav") and outside.is_dir()
    assert not (old / "audio.wav").exists()
    # 走査の後に設定が OFF になった・会議の日時が読めない・欠番の規則（旧目次、#572）の id は、自動の適用で消さない
    off = _session(project, _ts(now, 43), minutes=False)
    project_settings.set_value(project, "doberman.auto_delete_recordings", "false")
    ids = (f"r3:{off.name}:audio.wav", "r3:20261399-999999:audio.wav", f"r6:minutes:{'0' * 64}")
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        report = real_apply(project, ids, log=log, automatic=True)
    assert {item["id"]: item["reason"] for item in report["kept"]} == {
        ids[0]: "permission_required",
        ids[1]: "path_not_allowed",
        ids[2]: "path_not_allowed",
    }
    assert (off / "audio.wav").is_file()


def _run_log_events(project: Path) -> list[dict]:
    path = sorted(project_logs(project).glob("doberman/*-patrol-all/events.jsonl"))[-1]
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_imported_audio_without_minutes_is_a_candidate(tmp_path):
    """Issue #532 AC-12"""
    from doggies.domain.shepherd.types import SOURCE_AUDIO_IMPORT
    from doggies.services import shepherd_session_manifest

    project = tmp_path / "project"
    folder = project / ".doggies/sessions" / _ts(datetime.now(), 40)
    folder.mkdir(parents=True)
    shepherd_session_manifest.record_source_type(folder, SOURCE_AUDIO_IMPORT)
    _wav(folder / "audio.wav")
    _, payload = _groom(project)
    assert _ids(payload, 3) == {f"r3:{folder.name}:audio.wav"}


def test_logs_offer_every_finished_run_per_dog(tmp_path):
    """Issue #571: 直近 20 件の保護は無く、終了済みの端末内ログはすべて手動の候補になる。"""
    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    _, payload = _groom(project)
    for dog in DOGS:
        expected = {f"r4:{dog}:{_ts(now, days)}-status" for days in range(31, 56)}
        assert {i for i in _ids(payload, 4) if i.startswith(f"r4:{dog}:")} == expected


def _retired_targets(project: Path, now: datetime) -> list[Path]:
    """#572 で容量の整理から外した旧4目次と、案件内の期限切れの旧実行ログ。"""
    from doggies.domain.doberman import index_page

    targets = []
    for kind in ("minutes", "work", "data", "routine"):
        page = project / index_page.page_path(kind)
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_bytes(b"---\ngenerated_by: doggies doberman\n---\n# old index\n")
        targets.append(page)
    for days in (31, 400):
        run = project / LOGS_DIR / "husky" / f"{_ts(now, days)}-status"
        run.mkdir(parents=True)
        (run / "events.jsonl").write_bytes(b"{}\n")
        targets.append(run)
    return targets


def _snapshot(paths: list[Path]) -> dict[str, tuple[int, bytes]]:
    found = {}
    for root in paths:
        for path in [root, *(root.rglob("*") if root.is_dir() else ())]:
            found[path.as_posix()] = (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"")
    return found


def test_retired_indexes_and_legacy_runs_are_not_scanned_or_groomed(tmp_path, monkeypatch):
    """#572 AC-1: 旧4目次と期限切れの旧ログだけの案件では、たどらず、候補・保留・容量はゼロで、自動整備も起きない。"""
    from doggies.commands.index import files

    project = _project(tmp_path)
    now = datetime.now()
    targets = _retired_targets(project, now)
    before = _snapshot(targets)
    touched: list[str] = []
    real_iterdir, real_listdir = Path.iterdir, os.listdir

    def iterdir(self):
        touched.append(Path(self).as_posix())
        return real_iterdir(self)

    def listdir(path="."):
        touched.append(Path(path).as_posix() if isinstance(path, (str, os.PathLike)) else "<fd>")
        return real_listdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(os, "listdir", listdir)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        candidates, excluded, failed = groom.scan(project, log=log, now=now)
        assert (candidates, excluded, failed) == ([], [], [])
        assert not groom.automatic(project, log, clock=datetime.now)
        assert not groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)
    retired = ((project / LOGS_DIR).as_posix(), (project / files.ROOT).as_posix())
    assert not [path for path in touched if path.startswith(retired)]
    events = _run_log_events(project)
    assert not [e for e in events if e["event"] in ("groom_deleted", "groom_kept", "groom_excluded")]
    assert {e["payload"].get("rule") for e in events if e["event"] == "groom_logs_scanned"} <= {4}
    assert _snapshot(targets) == before
    code, payload = _groom(project)
    # 上の自動整備自身の RunLog（終了済みの端末内ログ）だけが候補になる（#571）。旧目次・旧ログは出ない。
    assert code == 0 and payload["excluded"] == []
    assert [item["rule"] for item in payload["candidates"]] == [4]
    assert payload["candidates"][0]["id"].endswith("-patrol-all")
    assert _snapshot(targets) == before


def test_retired_rule_ids_and_confirm_option_are_refused(tmp_path):
    """#572 AC-2: --confirm-migrated は無く、旧規則 6・8 の id は --only・--only-stdin とも何も消さない。"""
    project = _project(tmp_path)
    now = datetime.now()
    targets = _retired_targets(project, now)
    old = targets[-2].name
    same = project_logs(project) / "husky" / old  # 旧ログと同名の、端末内の期限切れログ
    same.mkdir(parents=True)
    before = _snapshot([*targets, same])
    runner = CliRunner()
    help_text = runner.invoke(cli, ["doberman", "groom", "--help"]).output
    assert "--confirm-migrated" not in help_text
    refused = runner.invoke(cli, ["doberman", "groom", str(project), "--confirm-migrated"])
    assert refused.exit_code == 2 and "No such option" in refused.output
    ids = [f"r6:{kind}:{'0' * 64}" for kind in ("minutes", "work", "data", "routine")] + [f"r8:husky:{old}"]
    code, report = _groom(project, *ids)
    assert code == 1 and report["deleted"] == []
    assert {(item["id"], item["reason"]) for item in report["kept"]} == {(i, "path_not_allowed") for i in ids}
    stdin = runner.invoke(
        cli, ["doberman", "groom", str(project), "--json", "--only-stdin"], input=json.dumps(ids) + "\n"
    )
    payload = json.loads(stdin.stdout.strip().splitlines()[-1])["payload"]
    assert stdin.exit_code == 1 and payload["deleted"] == []
    assert {item["reason"] for item in payload["kept"]} == {"path_not_allowed"}
    assert _snapshot([*targets, same]) == before


@pytest.mark.parametrize("automatic", [False, True])
def test_only_device_local_runs_are_deleted(tmp_path, automatic):
    """#572 AC-3: 端末内と案件内に同名の期限切れログがあっても、消えるのは端末内だけ。実行中は残す。"""
    project = _project(tmp_path)
    now = datetime.now()
    local = project_logs(project) / "husky"
    legacy = project / LOGS_DIR / "husky"
    expired, active = f"{_ts(now, 31)}-status", f"{_ts(now, 32)}-status"
    for root in (local, legacy):
        for name in (expired, active):
            (root / name).mkdir(parents=True, exist_ok=True)
            (root / name / "events.jsonl").write_bytes(b"{}\n")
        (root / active / "summary.json").write_text('{"status":"running"}')
    before = _snapshot([legacy])
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all" if automatic else "groom") as log:
        if automatic:
            assert groom.automatic(project, log, clock=datetime.now, execute_if=lambda _: True)
        else:
            candidates = [item["id"] for item in groom.scan(project, log=log, now=now)[0]]
            assert candidates == [f"r4:husky:{expired}"]
            report = groom.apply(project, (f"r4:husky:{expired}", f"r4:husky:{active}"), log=log, now=now)
            assert [item["id"] for item in report["deleted"]] == [f"r4:husky:{expired}"]
            assert report["kept"] == [{"id": f"r4:husky:{active}", "rule": 4, "reason": "run_active"}]
    assert not (local / expired).exists() and (local / active).is_dir()
    assert _snapshot([legacy]) == before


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
    """AC-8。#3256 AC-4: プランの後に条件が変わって消さなかったら、終了コードは 1。議事録を消しても判定は変わらない。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _groom(project)
    (project / f"1_Communication/Minutes/{ts['a']}_会議.md").unlink()
    audio = project / f".doggies/sessions/{ts['b']}/audio.wav"
    audio.unlink()
    audio.mkdir()
    code, report = _groom(project, f"r3:{ts['a']}:audio.wav", f"r3:{ts['b']}:audio.wav")
    assert code == 1
    assert [item["id"] for item in report["deleted"]] == [f"r3:{ts['a']}:audio.wav"]
    kept = {"id": f"r3:{ts['b']}:audio.wav", "rule": 3, "reason": "unexpected_entry_type"}
    assert kept in report["kept"] and audio.is_dir()
    assert kept in [e["payload"] for e in _events(project) if e["event"] == "groom_kept"]


def test_busy_meeting_is_not_a_candidate(tmp_path):
    """AC-9"""
    project, ts = _fixture(tmp_path, datetime.now())
    with session_lock.acquire_session_lock(project, ts["a"], dog="shepherd"):
        _, payload = _groom(project)
    # 実行ログ（規則 4）の名前にも同じ日時が入るので、会議の規則だけを見る。
    assert not [item for item in payload["candidates"] if ts["a"] in item["id"] and item["rule"] in (1, 2, 3)]
    excluded = [e["payload"] for e in _events(project) if e["event"] == "groom_excluded"]
    assert {(item["id"], item["reason"]) for item in excluded if f":{ts['a']}:" in item.get("id", "")} == {
        (f"r2:{ts['a']}:transcription", "session_busy"),
        (f"r3:{ts['a']}:audio.wav", "session_busy"),
    }


def test_ids_outside_the_rule_paths_are_refused(tmp_path):
    """AC-10。Issue #350 AC-3: 規則の形に合わない id は、先に調べていなくても何も消さず path_not_allowed。"""
    project, ts = _fixture(tmp_path, datetime.now())
    outside = tmp_path / "x"
    outside.mkdir()
    _wav(outside / "onsite.wav")
    # 形は会議だが日時として読めない名前（調査は unrecognized_name で外す）。中身は規則 1 を満たす。
    odd = _session(project, "20261399-999999", minutes=False)
    _wav(odd / "onsite.wav")
    ids = (
        "r1:../../x:onsite.wav",
        f"r3:{ts['a']}:../../../outside.txt",
        f"r2:{ts['a']}:transcript.txt",
        "r9:20260101-000000:audio.wav",
        f"r07:{ts['c']}:audio.wav",  # 番号の綴り違い
        f"r6:{ts['c']}:audio.wav",  # パスの形を持たない規則
        "r4:../husky:20260101-000000-status",
        "r1:20261399-999999:onsite.wav",
        "r5:husky:not-a-key:plain",
        "garbage",
    )
    before = _files(project)
    code, report = _groom(project, *ids)
    assert code == 1
    assert report["deleted"] == [] and report["failed"] == []
    assert {(item["id"], item["reason"]) for item in report["kept"]} == {(i, "path_not_allowed") for i in ids}
    assert _files(project) == before and (outside / "onsite.wav").is_file()
    kept = [e["payload"] for e in _events(project) if e["event"] == "groom_kept"]
    assert sum(item["reason"] == "path_not_allowed" for item in kept) == len(ids)


def test_ids_delete_without_a_prior_scan(tmp_path):
    """Issue #350 AC-2: 一覧を作る実行をせずに、条件を満たす id は消え、満たさない id は今と同じ理由で残る。"""
    now = datetime.now()
    project, ts = _fixture(tmp_path, now)
    busy = _session(project, _ts(now, 43), minutes=True)
    deletable = (
        f"r1:{ts['e']}:onsite.wav",
        f"r2:{ts['a']}:transcription",
        f"r3:{ts['a']}:audio.wav",
        f"r3:{ts['b']}:audio.wav",
        f"r4:husky:{_ts(now, 55)}-status",
        f"r4:husky:{_ts(now, 31)}-status",  # 直近 20 件でも消せる（#571）
    )
    refused = {
        f"r3:{busy.name}:audio.wav": "session_busy",
        "r3:20000101-000000:audio.wav": "missing",
    }
    with session_lock.acquire_session_lock(project, busy.name, dog="shepherd"):
        code, report = _groom(project, *deletable, *refused)
    assert code == 1
    assert [item["id"] for item in report["deleted"]] == list(deletable)
    assert {item["id"]: item["reason"] for item in report["kept"]} == refused
    assert not (project / f".doggies/sessions/{ts['a']}/audio.wav").exists()
    assert not (project_logs(project) / f"husky/{_ts(now, 55)}-status").exists()
    assert not (project / f".doggies/sessions/{ts['b']}/audio.wav").exists()
    assert (busy / "audio.wav").is_file()
    # 無い会議の id ではロックを取らない（ロックファイルを残さない）。
    assert not any("20000101-000000" in path.name for path in project.rglob("*"))
    assert not (project / ".doggies/doberman/groom").exists()


def test_every_scanned_id_is_one_that_apply_accepts(tmp_path, monkeypatch):
    """Issue #350: 調査が出す id と削除が受け取る id は同じ ``_target`` で決まる。規則 1〜5 のどの候補も読める。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    project = project.resolve()
    key = husky_conversation(project, now, 31)
    make_folder("husky", project, key)
    code, payload = _groom(project)
    assert code == 0
    assert {item["rule"] for item in payload["candidates"]} == {1, 2, 3, 4, 5}
    for item in payload["candidates"]:
        assert groom._target(project, item["id"]) == (item["rule"], tuple(item["id"].split(":")[1:]))


def test_a_scanned_id_that_apply_would_refuse_is_not_offered(tmp_path, monkeypatch):
    """Issue #350: 削除が受け取れない id は候補に出さず unrecognized_name で外す（進捗の行にも出さない）。"""
    project = _project(tmp_path)
    bad = {"id": "r4:husky:not-a-run", "rule": 4, "path": "husky/not-a-run", "size_bytes": 1}
    monkeypatch.setattr(groom, "_scan_logs", lambda *_args: ([bad], []))
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--progress"])
    assert result.exit_code == 0
    lines = _lines(result)
    assert all(bad["id"] not in json.dumps(line["payload"].get("candidates", [])) for line in lines)
    assert {"id": bad["id"], "rule": 4, "path": bad["path"], "reason": "unrecognized_name"} in lines[-1]["payload"][
        "excluded"
    ]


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


def test_meeting_and_dog_names_stay_out_of_envelope(tmp_path):
    """名前の項目は RunLog にだけ足す。標準出力の envelope の形は変えない。"""
    project, ts = _fixture(tmp_path, datetime.now())
    _, planned = _groom(project)
    _, applied = _groom(project, f"r3:{ts['a']}:audio.wav", f"r4:husky:{_ts(datetime.now(), 55)}-status")
    items = planned["candidates"] + applied["deleted"] + applied["kept"] + applied["failed"]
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
    assert not (project_logs(project) / f"husky/{_ts(now, 55)}-status").exists()
    assert (project_logs(project) / f"husky/{_ts(now, 54)}-status").is_dir()


def test_linked_folder_is_never_followed(tmp_path):
    """リンクになった文字起こしの途中経過は候補にならず、id を直に渡しても外は消えない。"""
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
    _, report = _groom(project, ident)
    assert {"id": ident, "rule": 2, "reason": "linked_entry"} in report["kept"]
    assert (outside / "keep.txt").is_file()


@pytest.mark.parametrize(
    ("line", "with_only"),
    [(b"", False), (b"[]\n", False), (b"[\n", False), (b'["", 1]\n', False), (b'["x"]', False), (b'["x"]\n', True)],
)
def test_invalid_stdin_selection_never_scans_or_deletes(tmp_path, line, with_only):
    project, _ = _fixture(tmp_path, datetime.now())
    _, plan = _groom(project)
    before = _files(project)
    args = ["doberman", "groom", str(project), "--json", "--only-stdin"]
    if with_only:
        args += ["--only", plan["candidates"][0]["id"]]

    result = CliRunner().invoke(cli, args, input=line)

    assert result.exit_code == 2
    assert json.loads(result.stdout)["event"] == "error"
    assert _files(project) == before


def test_stdin_selection_applies_once_per_id_and_keeps_unknown(tmp_path):
    project, _ = _fixture(tmp_path, datetime.now())
    _, plan = _groom(project)
    ident = plan["candidates"][0]["id"]
    unknown = "r4:husky:未登録"
    line = json.dumps([ident, ident, unknown], ensure_ascii=False).encode("utf-8") + b"\n"

    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--only-stdin"], input=line)

    assert result.exit_code == 1
    report = json.loads(result.stdout)["payload"]
    assert [item["id"] for item in report["deleted"]] == [ident]
    assert {"id": unknown, "rule": 4, "reason": "path_not_allowed"} in report["kept"]
    assert report["failed"] == []


def test_unknown_id_deletes_nothing_and_exits_one(tmp_path):
    """#3256 AC-2: 無い会議の id だけを選ぶと、何も消さず、理由を出し、終了コードは 1。"""
    project, _ = _fixture(tmp_path, datetime.now())
    _groom(project)
    before = _files(project)
    unknown = "r3:20000101-000000:audio.wav"
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--only", unknown])
    assert result.exit_code == 1
    envelope = json.loads(result.stdout.strip().splitlines()[-1])
    assert envelope["level"] == "error"
    assert envelope["payload"]["deleted"] == []
    assert {"id": unknown, "rule": 3, "reason": "missing"} in envelope["payload"]["kept"]
    summary = _summary(project)
    assert summary["status"] == "failed"
    assert summary["failed_reasons"] == [{"reason": "groom_not_deleted", "count": 1}]
    # --json なしでも、消さなかったものを理由つきで出す。
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--only", unknown])
    assert result.exit_code == 1
    assert f"消しませんでした: {unknown}（missing）" in result.output
    assert _files(project) == before


def test_deletable_and_unknown_ids_together_exit_one(tmp_path):
    """#3256 AC-3: 消せる id と無い会議の id を一緒に選ぶと、消せる方は消え、終了コードは 1。"""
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
    audio = project / f".doggies/sessions/{ts['a']}/audio.wav"
    audio.unlink()
    audio.mkdir()
    _groom(project, f"r3:{ts['a']}:audio.wav", "r3:20000101-000000:audio.wav")
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(result.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_applied" in str(r["events"]))
    assert run["failures"] == ["groom_not_deleted"]
    kept = {(e["id"], e["reason"]) for e in run["events"] if e["event"] == "groom_kept"}
    assert {(f"r3:{ts['a']}:audio.wav", "unexpected_entry_type"), ("r3:20000101-000000:audio.wav", "missing")} <= kept
    applied = next(e for e in run["events"] if e["event"] == "groom_applied")
    assert applied["kept"] == 2 and applied["deleted"] == 0 and "not_deleted" not in applied


def test_manual_scan_does_not_count_days_or_read_minutes_and_transcripts(tmp_path, monkeypatch):
    """Issue #567 AC-3: 調査は日数を数えず、議事録の記録・文字起こし本文・合成録音の中身を開かない。"""
    now = datetime(2026, 6, 1, 12, 0, 0)
    project, ts = _fixture(tmp_path, now)
    opened: list[str] = []
    real_read = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name in (".post-meeting-result.json", "transcript.txt"):
            opened.append(self.name)
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(wave, "open", lambda *a, **kw: opened.append("wave") or pytest.fail("wave.open"))
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        early, _, _ = groom.scan(project, log=log, now=now)
        later, _, _ = groom.scan(project, log=log, now=now + timedelta(days=25))
    assert f"r3:{ts['b']}:audio.wav" in {item["id"] for item in early}
    sessions = {item["id"] for item in early if item["rule"] in (1, 2, 3)}
    assert sessions == {item["id"] for item in later if item["rule"] in (1, 2, 3)}
    assert opened == []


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
    first = husky_conversation(project, now, 30.01)
    second = husky_conversation(project, now, 30.01)
    recent = husky_conversation(project, now, 29)
    doberman = doberman_conversation(project, now, 31)
    folders = {
        ("husky", first): make_folder("husky", project, first, size=1000),
        ("husky", second): make_folder("husky", project, second, size=2000),
        ("husky", recent): make_folder("husky", project, recent),
        ("doberman", doberman): make_folder("doberman", project, doberman, size=3000),
    }
    code, payload = _groom(project)
    assert code == 0
    found = _rule5(payload)
    # 消しても次に開くと発言履歴から作り直すので、失うものは無い（Issue #371）。
    rebuilt = "接続先が覚えている会話の続き（続けるには、この会話から新しく始めます）"
    assert {ident: (item["size_bytes"], item["loses"], item["path"]) for ident, item in found.items()} == {
        _cid("husky", first): (1000, rebuilt, folders[("husky", first)].name),
        _cid("husky", second): (2000, rebuilt, folders[("husky", second)].name),
        _cid("doberman", doberman): (3000, rebuilt, folders[("doberman", doberman)].name),
    }
    assert all("continuation" not in item for item in found.values())
    # 何も消さず、引くために作ったフォルダ（もう一方のパスの形・置き場の確かめ用）は残さない。
    assert set(temp.iterdir()) == set(folders.values())
    scanned = {
        e["payload"]["dog"]: e["payload"] for e in _events(project) if e["event"] == "groom_conversations_scanned"
    }
    husky = scanned["husky"]
    assert (husky["conversations"], husky["kept_recent"], husky["candidates"]) == (3, 1, 2)


def test_rule5_reads_last_use_from_the_same_row_as_the_chat_list(tmp_path):
    """Issue #412: 規則 5 の最後に使った日時は、会話一覧の 1 行（最後の発言）と同じ。タイムゾーンは現地時刻に直す。"""
    now = datetime.now().replace(microsecond=0)
    project = _project(tmp_path)
    for dog, make in (("husky", husky_conversation), ("doberman", doberman_conversation)):
        key = make(project, now, 40)
        chat = saved_conversations.summary(project, dog, key)
        assert chat is not None and chat["error"] is None
        assert groom._last_used(chat) == now - timedelta(days=40)
        assert groom._conversation_state(chat, now) is None
    assert groom._conversation_state(saved_conversations.summary(project, "husky", f"sk1-{'e' * 32}"), now) == (
        "conversation_missing"
    )


def test_rule5_leaves_unreadable_conversations_with_the_list_reason(tmp_path, monkeypatch):
    """Issue #412: 履歴や記録が読めない会話は、一覧と同じ理由名で外し、その会話の ``chat_unreadable`` を残す。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    broken_record = husky_conversation(project, now, 60)
    (project / ".doggies/chat/husky/sessions" / f"{broken_record}.json").write_text("{", encoding="utf-8")
    broken_history = doberman_conversation(project, now, 60)
    (project / ".doggies/chat/doberman/history" / f"{broken_history}.jsonl").write_text("{\n", encoding="utf-8")
    code, payload = _groom(project)
    assert code == 0
    assert _rule5(payload) == {}
    events = _events(project)
    excluded = {e["payload"]["conversation"]: e["payload"]["reason"] for e in events if e["event"] == "groom_excluded"}
    assert excluded == {broken_record: "chat_record_unreadable", broken_history: "history_unreadable"}
    unreadable = {
        (e["payload"]["dog"], e["payload"]["chat_key"], e["payload"]["reason"])
        for e in events
        if e["event"] == "chat_unreadable"
    }
    assert unreadable == {
        ("husky", broken_record, "chat_record_unreadable"),
        ("doberman", broken_history, "history_unreadable"),
    }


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
    with session_lock.acquire_session_lock(project, running_key, dog="doberman"):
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
    """Issue #350 AC-4: 調べた後に使った会話・使用中の会話は消さない。id に無いパスの形も消さない。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    used = husky_conversation(project, now, 45)
    running = doberman_conversation(project, now, 45)
    used_folder = make_folder("husky", project, used)
    running_folder = make_folder("doberman", project, running)
    victim = make_folder("husky", project, f"sk1-{'e' * 32}")
    _groom(project)
    save_turn(project, "husky", used)
    unknown_form = f"r5:husky:sk1-{'e' * 32}:other"
    with session_lock.acquire_session_lock(project, running, dog="doberman"):
        code, report = _groom(project, _cid("husky", used), _cid("doberman", running), unknown_form)
    assert code == 1
    assert report["deleted"] == []
    assert {(item["id"], item["reason"]) for item in report["kept"]} == {
        (_cid("husky", used), "too_recent"),
        (_cid("doberman", running), "conversation_busy"),
        (unknown_form, "path_not_allowed"),
    }
    assert exists(used_folder) and exists(running_folder) and exists(victim)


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


# 記録の置き換え（``pinned_files.publish_document``、#3455）。groom は使わなくなったが、ほかの記録が使う。
_RELDIR = Path(".doggies") / "doberman" / "records-test"
_NAME = "document.json"


def _publish_fixture(tmp_path: Path) -> tuple[Path, Path, bytes]:
    project = tmp_path / "project"
    folder = project / _RELDIR
    folder.mkdir(parents=True)
    original = b'{"version": 1}\n'
    (folder / _NAME).write_bytes(original)
    return project, folder, original


def test_failed_replacement_removes_only_its_temporary_and_keeps_the_original(tmp_path, monkeypatch):
    """#3455: 置き換えに失敗したら、作った一時ファイルだけを消し、元のファイルと元の例外を残す。"""
    project, folder, original = _publish_fixture(tmp_path)
    foreign = folder / ".0badc0de.tmp"
    foreign.write_bytes(b"other")
    failure = PermissionError(13, "in use")

    def refuse(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(records.os, "replace", refuse)
    with pytest.raises(PermissionError) as raised:
        pinned_files.publish_document(project, _RELDIR, _NAME, {"version": 2})
    assert raised.value is failure
    assert (folder / _NAME).read_bytes() == original
    assert list(folder.glob("*.tmp")) == [foreign]


def test_temporary_that_could_not_be_created_is_not_removed(tmp_path, monkeypatch):
    """#3455: 一時ファイルを作れなかった（同じ名前が既にある）ときは、その名前のファイルを消さない。"""
    project, folder, original = _publish_fixture(tmp_path)
    foreign = folder / ".0badc0de.tmp"
    foreign.write_bytes(b"other")
    monkeypatch.setattr(pinned_files, "temporary_name", lambda: foreign.name)
    with pytest.raises(FileExistsError):
        pinned_files.publish_document(project, _RELDIR, _NAME, {"version": 2})
    assert foreign.read_bytes() == b"other"
    assert (folder / _NAME).read_bytes() == original


def test_exclusive_publication_keeps_an_existing_reservation(tmp_path):
    """#3455: 初回の排他作成は、既にある名前を消さずに失敗する（予約を守る）。"""
    project, folder, original = _publish_fixture(tmp_path)
    with pytest.raises(FileExistsError):
        pinned_files.publish_document(project, _RELDIR, _NAME, {"version": 2}, exclusive=True)
    assert (folder / _NAME).read_bytes() == original
    assert list(folder.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 走査の単位ごとの途中経過（#3607）
# ---------------------------------------------------------------------------


def _lines(result) -> list[dict]:
    return [json.loads(line) for line in result.stdout.strip().splitlines()]


def test_progress_streams_each_unit_then_the_final_result(tmp_path):
    """#3607: --progress は単位ごとの groom_scanned を出してから、同じ候補の groom_planned を出す。"""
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
    assert set(final["payload"]) == {"candidates", "excluded", "total_bytes", "failed_units", "notice"}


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


def test_slow_unit_does_not_hold_back_the_others_and_order_stays_fixed(tmp_path, monkeypatch):
    """#3607: 会議フォルダの走査が終わらなくても、ほかの単位の結果は先に届く。結果と RunLog の順は単位の順。"""
    import threading

    now = datetime.now()
    project, _ = _fixture(tmp_path, now)
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        expected, expected_excluded, _ = groom.scan(project, log=log, now=now)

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
        candidates, excluded, failed = groom.scan(project, log=log, now=now, on_scanned=on_scanned)
        events_path = log.events_path
    assert arrived[-1] == "sessions" and sorted(arrived) == ["conversations", "logs", "sessions"]
    assert failed == []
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


def test_a_failed_unit_keeps_the_other_units_candidates(tmp_path, monkeypatch):
    """Issue #350 AC-5: 1 単位が失敗しても、ほかの単位の候補は最後の envelope に出る。失敗した単位は
    groom_scan_failed と failed_units に出て、終了コードは 1。doctor は単位を読める。"""
    project, _ = _fixture(tmp_path, datetime.now())

    def broken(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(groom, "_scan_conversations", broken)
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--progress"])
    assert result.exit_code == 1
    lines = _lines(result)
    assert [line["payload"]["unit"] for line in lines[:-1]] != [] and lines[-1]["event"] == "groom_planned"
    final = lines[-1]
    assert final["level"] == "error"
    assert final["payload"]["failed_units"] == [{"unit": "conversations", "rules": [5], "reason": "RuntimeError"}]
    assert {item["rule"] for item in final["payload"]["candidates"]} == {1, 2, 3, 4}
    summary = _summary(project)
    assert summary["status"] == "failed"
    assert summary["failed_reasons"] == [{"reason": "groom_scan_failed", "count": 1}]
    events = _events(project)
    failed = [e for e in events if e["event"] == "groom_scan_failed"]
    assert [(e["level"], e["payload"]["unit"], e["payload"]["reason"]) for e in failed] == [
        ("error", "conversations", "RuntimeError")
    ]
    assert sorted(e["payload"]["unit"] for e in events if e["event"] == "groom_scanned") == ["logs", "sessions"]
    planned = next(e for e in events if e["event"] == "groom_planned")
    assert planned["payload"]["failed_units"] == ["conversations"]
    assert any(e["event"] == "groom_candidate" for e in events)

    doctor = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(doctor.output)["runs"]
    run = next(r for r in runs if r["run_kind"] == "groom" and "groom_scan_failed" in str(r["events"]))
    event = next(e for e in run["events"] if e["event"] == "groom_scan_failed")
    assert (event["unit"], event["reason"]) == ("conversations", "RuntimeError")
    planned = next(e for e in run["events"] if e["event"] == "groom_planned")
    assert planned["failed_units"] == ["conversations"]
    assert "groom_scan_failed" in run["failures"]

    # --json なしでも、調べられなかった種類と理由を出す。
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project)])
    assert result.exit_code == 1
    assert "調べられなかった種類: conversations（RuntimeError）" in result.output


def test_all_units_failing_still_ends_with_the_final_result(tmp_path, monkeypatch):
    """Issue #350 AC-5: 全部の単位が失敗しても error ではなく、候補 0 件の groom_planned を出し、終了コードは 1。"""
    project, _ = _fixture(tmp_path, datetime.now())

    def broken(*_args):
        raise RuntimeError("boom")

    for unit in ("sessions", "logs", "conversations"):
        monkeypatch.setattr(groom, f"_scan_{unit}", broken)
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json", "--progress"])
    assert result.exit_code == 1
    lines = _lines(result)
    assert [line["event"] for line in lines] == ["groom_planned"]
    payload = lines[0]["payload"]
    assert payload["candidates"] == []
    assert [item["unit"] for item in payload["failed_units"]] == ["sessions", "logs", "conversations"]


def _read_only(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


@pytest.mark.skipif(os.name != "nt", reason="フォルダの読み取り専用属性は Windows のもの（#39）")
def test_read_only_run_folder_and_subfolder_are_removed(tmp_path):
    """#39 AC-1: 読み取り専用の属性が付いた規則 4 の run フォルダとその下のフォルダも消え、サイズは中身の論理サイズ。"""
    project = _project(tmp_path)
    now = datetime.now()
    logs = project_logs(project) / "doberman"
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
# Issue #353: 実行ログの一括削除で、犬ごとの全件列挙を対象の数だけ繰り返さない
# ---------------------------------------------------------------------------

# 実機の記録（犬, 選んだ件数, 選ばなかった件数）。選ばなかったものは選んだものより新しい。
_BULK = (("doberman", 58, 554), ("husky", 1, 236), ("memory", 359, 487), ("yorkie", 162, 20))
_NOW = datetime(2026, 12, 19, 20, 0, 0)


def _run(project: Path, dog: str, name: str, size: int = 0) -> Path:
    project.mkdir(exist_ok=True)
    folder = project_logs(project) / dog / name
    folder.mkdir(parents=True)
    if size:
        (folder / "events.jsonl").write_bytes(b"x" * size)
    return folder


def _bulk_project(tmp_path: Path, factor: int = 1) -> tuple[Path, list[str]]:
    """4 犬分のログ。580 件（factor 倍）を選ぶ。75 件は空、504 件は 1,310 バイト、1 件は 1,410 バイト。"""
    project = tmp_path / "project"
    selected: list[str] = []
    for dog, chosen, others in _BULK:
        for i in range(others):
            _run(project, dog, f"{_ts(_NOW, 31, i)}-status")
        for i in range(chosen * factor):
            index = len(selected)
            size = 0 if index < 75 else 1410 if index == 579 else 1310
            name = f"{_ts(_NOW, 40, i)}-status"
            _run(project, dog, name, size)
            selected.append(f"r4:{dog}:{name}")
    return project, selected


def _count_listings(monkeypatch, project: Path) -> dict[str, int]:
    """犬のフォルダ（端末の実行ログ内）を全件列挙した回数。関数名に依らず列挙の入口で数える。"""
    logs = (project_logs(project)).resolve()
    counts: dict[str, int] = {}
    real_listdir, real_scandir = os.listdir, os.scandir

    def note(path) -> None:
        if isinstance(path, (str, os.PathLike)) and Path(path).resolve().parent == logs:
            counts[Path(path).name] = counts.get(Path(path).name, 0) + 1

    def listdir(path="."):
        note(path)
        return real_listdir(path)

    def scandir(path="."):
        note(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(os, "scandir", scandir)
    return counts


def _run_events(project: Path, log: RunLog) -> list[dict]:
    text = (project_logs(project) / "doberman" / log.run_id / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _done(folder: Path, status: str = "completed") -> Path:
    (folder / "summary.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return folder


def _apply(project: Path, ids: list[str]) -> dict:
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        return groom.apply(project, tuple(ids), log=log, now=_NOW)


@pytest.mark.parametrize("factor", [1, 2])
def test_bulk_log_delete_lists_each_dog_once(tmp_path, monkeypatch, factor):
    """Issue #353 AC-1: 外部の変更が無ければ、選んだ件数によらず犬ごとの全件列挙は 1 回。"""
    project, ids = _bulk_project(tmp_path, factor)
    counts = _count_listings(monkeypatch, project)
    report = _apply(project, ids)
    assert [item["id"] for item in report["deleted"]] == ids
    assert report["kept"] == [] and report["failed"] == []
    if factor == 1:
        assert len(ids) == 580 and report["freed_bytes"] == 661_650
    assert counts == {dog: 1 for dog, _, _ in _BULK}
    assert report["logs_listed"] == len(_BULK)
    for dog, _, others in _BULK:
        assert len(list((project_logs(project) / dog).iterdir())) == others + (1 if dog == "doberman" else 0)


def test_bulk_log_delete_keeps_protected_and_unselected(tmp_path):
    """Issue #353 AC-2・#571 AC-4: 実行中・作成直後・今回の実行・リンク・重複・未選択が混ざっても、
    終了済みの id だけ 1 回消す。
    """
    project = tmp_path / "project"
    newest = [_done(_run(project, "husky", f"{_ts(_NOW, 1, i)}-status")).name for i in range(20)]
    young = _done(_run(project, "husky", f"{_ts(_NOW, 0, 30)}-status", 99)).name  # 実行直後でも終了済みなら消せる
    starting = _run(project, "husky", f"{_ts(_NOW, 0, 10)}-status").name  # summary.json を書く前
    active = _done(_run(project, "husky", f"{_ts(_NOW, 45)}-status"), "running").name
    old = [_run(project, "husky", f"{_ts(_NOW, 40, i)}-status", 100 + i).name for i in range(6)]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("外", encoding="utf-8")
    link = f"{_ts(_NOW, 40, 3)}-link"
    make_dir_link(project_logs(project) / "husky" / link, outside)
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        current = f"r4:doberman:{log.run_id}"
        ids = (
            f"r4:husky:{old[0]}",
            f"r4:husky:{newest[0]}",
            f"r4:husky:{young}",
            f"r4:husky:{starting}",
            f"r4:husky:{active}",
            f"r4:husky:{old[1]}",
            f"r4:husky:{link}",
            f"r4:husky:{old[0]}",
            current,
            f"r4:husky:{old[2]}",
        )
        report = groom.apply(project, ids, log=log, now=_NOW)
    events = _run_events(project, log)
    deleted = [f"r4:husky:{name}" for name in (old[0], newest[0], young, old[1], old[2])]
    assert [item["id"] for item in report["deleted"]] == deleted
    assert report["freed_bytes"] == 100 + 99 + 101 + 102 + 2 * len(json.dumps({"status": "completed"}))
    assert {item["id"]: item["reason"] for item in report["kept"]} == {
        f"r4:husky:{starting}": "run_state_unknown",
        f"r4:husky:{active}": "run_active",
        f"r4:husky:{link}": "missing",
        current: "missing",
    }
    assert [e["payload"]["id"] for e in events if e["event"] == "groom_deleted"] == deleted
    assert len([e for e in events if e["event"] == "groom_kept"]) == 4
    husky = project_logs(project) / "husky"
    assert all((husky / name).is_dir() for name in (*newest[1:], starting, active, *old[3:]))
    assert (outside / "keep.txt").is_file()


def _change_after_first_delete(monkeypatch, change) -> None:
    real = groom._delete
    calls = []

    def delete(*args, **kwargs):
        size = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            change()
        return size

    monkeypatch.setattr(groom, "_delete", delete)


def test_other_run_removed_elsewhere_between_deletes_does_not_relist(tmp_path, monkeypatch):
    """Issue #571 AC-2: 連続削除の途中で外で別のログが消えても、次の対象は消え、一覧は取り直さない。"""
    project = tmp_path / "project"
    other = _run(project, "husky", f"{_ts(_NOW, 31)}-status").name
    first, second = (_run(project, "husky", f"{_ts(_NOW, 40, i)}-status").name for i in range(2))
    _change_after_first_delete(monkeypatch, lambda: (project_logs(project) / "husky" / other).rmdir())
    report = _apply(project, [f"r4:husky:{second}", f"r4:husky:{first}"])
    assert [item["id"] for item in report["deleted"]] == [f"r4:husky:{second}", f"r4:husky:{first}"]
    assert report["logs_listed"] == 1


def test_target_turned_running_between_scan_and_delete_is_kept(tmp_path):
    """Issue #571 AC-4: 走査の後に実行中へ変わった対象は、id を直接指定しても消さない。"""
    project = tmp_path / "project"
    run = _done(_run(project, "husky", f"{_ts(_NOW, 0, 60)}-status"))
    ident = f"r4:husky:{run.name}"
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        assert ident in [item["id"] for item in groom.scan(project, log=log, now=_NOW)[0]]
        _done(run, "running")
        report = groom.apply(project, (ident,), log=log, now=_NOW)
    assert report["kept"] == [{"id": ident, "rule": 4, "reason": "run_active"}] and run.is_dir()


def test_target_turned_into_a_link_between_deletes_is_not_followed(tmp_path, monkeypatch):
    """Issue #353 AC-3: 連続削除の途中で次の対象がリンクに変わったら、消さずリンク先も変えない。"""
    project = tmp_path / "project"
    for i in range(20):
        _run(project, "husky", f"{_ts(_NOW, 31, i)}-status")
    first, second = (_run(project, "husky", f"{_ts(_NOW, 40, i)}-status").name for i in range(2))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("外", encoding="utf-8")
    target = project_logs(project) / "husky" / second

    def relink() -> None:
        target.rmdir()
        make_dir_link(target, outside)

    _change_after_first_delete(monkeypatch, relink)
    report = _apply(project, [f"r4:husky:{first}", f"r4:husky:{second}"])
    assert [item["id"] for item in report["deleted"]] == [f"r4:husky:{first}"]
    assert report["kept"] == [{"id": f"r4:husky:{second}", "rule": 4, "reason": "missing"}]
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "外"


def test_case_variant_id_is_never_deleted(tmp_path):
    """Issue #353 AC-5: 実名と大文字小文字だけ違う id は消さない（一覧を使い回しても実名の一致を求める）。"""
    project = tmp_path / "project"
    twentieth = _run(project, "husky", f"{_ts(_NOW, 32)}-ok").name
    older = _run(project, "husky", f"{_ts(_NOW, 40)}-status").name
    variant = twentieth.replace("-ok", "-OK")
    report = _apply(project, [f"r4:husky:{older}", f"r4:husky:{variant}"])
    assert [item["id"] for item in report["deleted"]] == [f"r4:husky:{older}"]
    assert report["kept"] == [{"id": f"r4:husky:{variant}", "rule": 4, "reason": "missing"}]
    assert (project_logs(project) / "husky" / twentieth).is_dir()


def test_doctor_reads_how_many_times_logs_were_listed(tmp_path):
    """Issue #353: 全件を数えた回数は RunLog の groom_applied にだけ残し、標準出力の形は変えない。"""
    project = tmp_path / "project"
    for i in range(20):
        _run(project, "husky", f"{_ts(_NOW, 31, i)}-status")
    old = [_run(project, "husky", f"{_ts(_NOW, 40, i)}-status").name for i in range(3)]
    code, report = _groom(project, *(f"r4:husky:{name}" for name in old))
    assert code == 0 and len(report["deleted"]) == 3 and "logs_listed" not in report
    applied = [e["payload"] for e in _events(project) if e["event"] == "groom_applied"]
    assert applied[-1]["logs_listed"] == 1


# Issue #571: 端末内のログ（規則 4）は実行から 30 日で自動整備が消し、終了済みなら手動ではいつでも消せる。


def _patrol(project: Path, now: datetime, *, execute: bool = True) -> tuple[bool, list[dict]]:
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        due = groom.automatic(project, log, clock=lambda: now, execute_if=(lambda _: True) if execute else None)
    return due, _run_events(project, log)


@pytest.mark.parametrize(
    ("offset", "deleted"), [(timedelta(seconds=-1), False), (timedelta(0), True), (timedelta(days=3), True)]
)
def test_automatic_deletes_local_runs_from_30_days_even_the_only_one(tmp_path, offset, deleted):
    """AC-1: 30 日の 1 秒前は残り、ちょうど 30 日とそれ以降は消える。犬ごとに 1 件しかなくても同じ。"""
    project = tmp_path / "project"
    name = (_NOW - timedelta(days=30) - offset).strftime("%Y%m%d-%H%M%S") + "-status"
    run = _done(_run(project, "husky", name))
    _, events = _patrol(project, _NOW)
    assert run.exists() is not deleted
    kept = {e["payload"]["id"]: e["payload"]["reason"] for e in events if e["event"] == "groom_kept"}
    assert kept.get(f"r4:husky:{name}") == (None if deleted else "too_recent")


def test_automatic_deletes_every_expired_run_listing_each_dog_once(tmp_path):
    """AC-2: 同じ犬の期限切れログが 21 件以上でも直近 20 件を含めて全件消え、削除では一覧を 1 回だけ取る。"""
    project = tmp_path / "project"
    for i in range(25):
        _done(_run(project, "husky", f"{_ts(_NOW, 31, i)}-status"))
    _, events = _patrol(project, _NOW)
    assert not list((project_logs(project) / "husky").iterdir())
    applied = next(e["payload"] for e in events if e["event"] == "groom_applied")
    assert applied["deleted"] == 25 and applied["logs_listed"] == 1  # 削除では対象ごとに取り直さない


def test_cli_deletes_only_selected_fresh_runs_and_patrol_is_not_due(tmp_path):
    """AC-3: 実行直後の終了済みログも候補に出て、選んだ id だけ消える。30 日未満だけなら自動整備は起動しない。"""
    project = tmp_path / "project"
    now = datetime.now()
    first, second = (_done(_run(project, "husky", f"{_ts(now, 0, 60 + i)}-status")) for i in range(2))
    _, payload = _groom(project)
    assert {f"r4:husky:{first.name}", f"r4:husky:{second.name}"} <= _ids(payload, 4)
    code, report = _groom(project, f"r4:husky:{first.name}")
    assert code == 0 and [item["id"] for item in report["deleted"]] == [f"r4:husky:{first.name}"]
    assert not first.exists() and second.is_dir()
    due, _ = _patrol(project, datetime.now(), execute=False)
    assert due is False and second.is_dir()


def test_running_and_starting_runs_are_kept_by_scan_and_patrol(tmp_path):
    """AC-4: 実行中は 30 日以上でも手動・自動で残る。summary.json を書く前のログは候補に出さない。"""
    project = tmp_path / "project"
    active = _done(_run(project, "husky", f"{_ts(_NOW, 45)}-status"), "running")
    starting = _run(project, "husky", f"{_ts(_NOW, 0, 5)}-status")
    unreadable = _run(project, "husky", f"{_ts(_NOW, 50)}-status")
    (unreadable / "summary.json").write_text("{", encoding="utf-8")
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        candidates, excluded, _ = groom.scan(project, log=log, now=_NOW)
    assert not [item for item in candidates if item["rule"] == 4 and item["path"].startswith("husky/")]
    assert {item["id"]: item["reason"] for item in excluded if item["id"].startswith("r4:husky:")} == {
        f"r4:husky:{active.name}": "run_active",
        f"r4:husky:{starting.name}": "run_state_unknown",
        f"r4:husky:{unreadable.name}": "summary_unreadable",
    }
    _patrol(project, _NOW)
    assert active.is_dir() and starting.is_dir() and unreadable.is_dir()


# Issue #588: 自動整備は容量を測らない。手動は候補別・合計・削除結果の容量を今までどおり出す。


def _every_kind(project: Path, now: datetime) -> tuple[dict[str, int], dict[str, Path]]:
    """録音・途中経過・端末ログ・会話用フォルダの、30 日以上前の対象。（id → 容量, id → 場所）を返す。"""
    session = _session(project, _ts(now, 40), minutes=True, audio=False)
    (session / "onsite.wav").write_bytes(b"x" * 1000)
    (session / "audio.m4a").write_bytes(b"x" * 300)
    (session / "transcription/abc").mkdir(parents=True)
    (session / "transcription/abc/part-0.json").write_bytes(b"x" * 70)
    (session / "transcription/part-1.json").write_bytes(b"x" * 7)
    run = _run(project, "husky", f"{_ts(now, 40)}-status", 200)
    chat = husky_conversation(project, now, 45)
    folder = make_folder("husky", project, chat, size=1500)
    sizes = {
        f"r1:{session.name}:onsite.wav": 1000,
        f"r2:{session.name}:transcription": 77,
        f"r3:{session.name}:audio.m4a": 300,
        f"r4:husky:{run.name}": 200,
        _cid("husky", chat): 1500,
    }
    places = (session / "onsite.wav", session / "transcription", session / "audio.m4a", run, folder)
    return sizes, dict(zip(sizes, places, strict=True))


def _refuse_measuring(monkeypatch) -> None:
    def refuse(path):
        # OSError などは走査・削除の失敗として吸収されるので、どこでも捕まらない例外にする。
        pytest.fail(f"自動整備が容量を測った: {path}")

    monkeypatch.setattr(groom, "_size", refuse)


def test_automatic_never_measures_sizes(tmp_path, monkeypatch):
    """AC: 要否判定・自動削除・保持・一部失敗のどれも容量を測らず、件数と理由だけを残す。doctor はそのまま読む。"""
    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    sizes, places = _every_kind(project, now)
    young = _session(project, _ts(now, 5), minutes=False)
    refused = _session(project, _ts(now, 41), minutes=False)
    _fail_delete_in(monkeypatch, refused.name)
    _refuse_measuring(monkeypatch)

    due, events = _patrol(project, now, execute=False)
    assert due and all(exists(place) for place in places.values())
    assert set(sizes) <= {e["payload"]["id"] for e in events if e["event"] == "groom_candidate"}
    assert not [e for e in events if e["event"] == "groom_scan_failed"]

    due, events = _patrol(project, now)
    assert due and not any(exists(place) for place in places.values())
    by_event = {
        name: {e["payload"]["id"]: e["payload"] for e in events if e["event"] == name}
        for name in ("groom_deleted", "groom_kept", "groom_delete_failed")
    }
    assert set(by_event["groom_deleted"]) == set(sizes)
    assert by_event["groom_kept"][f"r3:{young.name}:audio.wav"]["reason"] == "too_recent"
    assert by_event["groom_delete_failed"][f"r3:{refused.name}:audio.wav"]["reason"] == "PermissionError"
    assert (young / "audio.wav").is_file() and (refused / "audio.wav").is_file()
    applied = next(e["payload"] for e in events if e["event"] == "groom_applied")
    assert (applied["deleted"], applied["kept"], applied["failed"]) == (len(sizes), 0, 1)
    assert not [e for e in events if {"size_bytes", "freed_bytes", "total_bytes"} & set(e["payload"])]

    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(result.output)["runs"]
    read = next(e for run in runs for e in run.get("events", ()) if e["event"] == "groom_applied")
    assert (read["deleted"], read["failed"]) == (len(sizes), 1) and "freed_bytes" not in read


def test_automatic_keeps_the_same_targets_without_measuring_when_the_setting_is_off(tmp_path, monkeypatch):
    """AC: 設定 OFF の保持も容量を測らず、理由（permission_required）を残す。"""
    from doggies.commands import project_settings

    isolate_temp(monkeypatch, tmp_path)
    now = datetime.now()
    project = _project(tmp_path)
    sizes, places = _every_kind(project, now)
    project_settings.set_value(project, "doberman.auto_delete_recordings", "false")
    _refuse_measuring(monkeypatch)
    _, events = _patrol(project, now)
    recordings = {ident for ident in sizes if ident.startswith(("r1:", "r2:", "r3:"))}
    kept = {e["payload"]["id"]: e["payload"]["reason"] for e in events if e["event"] == "groom_kept"}
    assert kept == dict.fromkeys(recordings, "permission_required")
    assert {ident for ident, place in places.items() if exists(place)} == recordings


def test_manual_reports_known_sizes_for_every_kind(tmp_path, monkeypatch):
    """AC: 手動は候補別容量・合計・削除結果が実際の容量と一致し、RunLog と人向けの表示も同じ数になる。"""
    isolate_temp(monkeypatch, tmp_path)
    project = _project(tmp_path)
    sizes, places = _every_kind(project, datetime.now())
    total = sum(sizes.values())
    code, plan = _groom(project)
    assert code == 0
    assert {item["id"]: item["size_bytes"] for item in plan["candidates"]} == sizes
    assert plan["total_bytes"] == total
    code, report = _groom(project, *sizes)
    assert code == 0
    assert {item["id"]: item["size_bytes"] for item in report["deleted"]} == sizes
    assert report["freed_bytes"] == total and not any(exists(place) for place in places.values())
    applied = next(e["payload"] for e in _events(project) if e["event"] == "groom_applied")
    assert applied["freed_bytes"] == _summary(project)["freed_bytes"] == total
