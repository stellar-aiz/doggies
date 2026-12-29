"""Projects with and without free-up candidates for desktop UAT (#3209).

``doggies doberman groom`` の規則 1〜5 の候補が並ぶプロジェクトと、候補が 1 件も無いプロジェクトを作る。
旧4目次と案件内の期限切れの旧実行ログ（Issue #572 で対象から外した）も置き、候補に出ず消えないことを確かめる
（``free-up.json`` の ``retired_paths``）。
会議フォルダの規則 1〜3 は議事録・日数によらず手動の候補になるので、30 日未満と以上の録音・文字起こしの途中経過を
両方置く（Issue #567）。端末内の実行ログ（規則 4）も、終了済みなら日数・件数によらず手動の候補になるので、
30 日未満・30 日以上の終了済みと、実行中（候補にならない）を置く（Issue #571）。
日時は「今」からの相対で、UAT が実際にファイルを消すので、provision のたびにこの fixture のフォルダだけを作り直す。
LLM は使わない。

規則 5（#3364）の会話用フォルダは、fixture HOME の中の専用の一時領域（``free-up-temp``）にだけ作る。利用者の
実 ``%TEMP%`` には作らない。desktop が引く置き場は desktop を起動したときの ``TEMP``・``TMP`` で決まるので、
規則 5 を画面で確かめる UAT は、desktop を ``TEMP`` と ``TMP`` をこの一時領域に向けて起動する（``free-up.json`` の
``conversation_temp``）。向けずに起動すると、fixture の会話のフォルダは見つからず候補に出ない。
"""

import argparse
import json
import os
import shutil
import tempfile
import wave
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from uat_fixture_paths import fixture_home, fresh_project
from doggies.paths import user_config_dir
from doggies.services.runlog_paths import project_logs

PROJECT = "20260101_free-up"
EMPTY = "20260101_free-up-empty"
BULK = "20260101_free-up-bulk"
BULK_DOG = "uat-groom"
RATE = 16000
CONVERSATION_TEMP = "free-up-temp"


def _ts(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).strftime("%Y%m%d-%H%M%S")


def _wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        out.writeframes(b"\0\0" * int(RATE * seconds))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _session(project: Path, ts: str, *, minutes: bool, audio_seconds: float, transcription: bool) -> Path:
    """Shepherd が会議後に残す形の会議フォルダ。議事録は ``.post-meeting-result.json`` の ``minutes_rel`` で結ぶ。"""
    folder = project / ".doggies/sessions" / ts
    folder.mkdir(parents=True)
    _write(folder / "transcript.txt", "[00:00] 山田: 予算の見直しについて\n")
    _write(folder / "manifest.json", "{}\n")
    _wav(folder / "audio.wav", audio_seconds)
    if transcription:
        _write(folder / "transcription/chunk-0/part-0.json", '{"segments": []}\n')
    if minutes:
        md = project / "1_Communication/Minutes" / f"{ts[:8]}_{ts[9:13]}_定例.md"
        _write(md, "# 定例\n\n- 予算案を承認した\n")
        sidecar = {"minutes_rel": md.relative_to(project).as_posix(), "summary_text": ""}
        _write(folder / ".post-meeting-result.json", json.dumps(sidecar, ensure_ascii=False) + "\n")
    return folder


def _runs(root: Path, dates: Iterable[datetime], *, dog: str = "husky", status: str = "completed") -> list[str]:
    names = []
    for at in dates:
        name = at.strftime("%Y%m%d-%H%M%S") + "-status"
        _write(root / dog / name / "summary.json", json.dumps({"status": status}) + "\n")
        names.append(name)
    return names


def _conversation_temp(home: Path) -> Path:
    """規則 5 の会話用フォルダの置き場（fixture HOME の中だけ）。provision のたびに空から作り直す。"""
    temp = home / CONVERSATION_TEMP
    if temp.is_symlink() or not temp.resolve().is_relative_to(home):
        raise ValueError("fixture_temp_outside_home")
    if temp.exists():
        from doggies.paths import long_path  # 会話用フォルダは 260 文字を超えうる

        shutil.rmtree(long_path(temp))
    temp.mkdir()
    return temp


def _conversations(home: Path, project: Path, now: datetime) -> tuple[Path, dict[str, str]]:
    """規則 5 の候補になる会話 3 件（Husky の restored と lost、Doberman の lost）と、ならない 29 日の会話。

    会話の記録は各犬の書き手で書き、会話用フォルダは会話を始める側と同じ識別子で引く。Husky の lost は desktop と
    同じ拡張長のパスの形（``\\\\?\\``）で作る（Windows 以外は形が 1 つなので普通の形）。
    """
    temp = _conversation_temp(home)
    # 置き場を fixture の中へ向ける（Windows・Linux は一時領域、macOS は HOME の下）。この処理の中だけで効く。
    tempfile.tempdir = str(temp)
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
    from doggies.commands import conversation_folders, conversation_history

    def husky(days: float, *, resume: bool) -> str:
        key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
        at = now - timedelta(days=days)
        record = {"title": "UAT の会話", "backend": "claude", "session_id": str(uuid4()), "client_id": None}
        conversation_history.write_record(project, "husky", key, record)
        row = {
            "run_id": turn,
            "at": at.astimezone().isoformat(timespec="seconds"),
            "outcome": "completed",
            "prompt": "予算案を",
            "reply": "承知しました",
        }
        conversation_history.append_turn(project, "husky", key, row)
        if resume:
            _write(project / ".doggies/chat/husky/resume" / f"{key}-{turn}.json", "{}\n")
        return key

    def doberman(days: float) -> str:
        key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
        at = now - timedelta(days=days)
        record = {"title": "UAT の会話", "backend": "claude", "session_id": str(uuid4()), "client_id": None}
        conversation_history.write_record(project, "doberman", key, record, exclusive=True)
        row = {
            "run_id": turn,
            "at": at.astimezone().isoformat(timespec="seconds"),
            "outcome": "completed",
            "prompt": "議事録を整理して",
            "reply": "整理しました",
        }
        conversation_history.append_turn(project, "doberman", key, row)
        return key

    plain, extended = conversation_folders.PLAIN, conversation_folders.EXTENDED
    desktop_form = extended if extended in conversation_folders.project_forms(project) else plain
    plan = {
        "husky_restored": ("husky", husky(40, resume=True), plain, 14_000_000),
        "husky_lost": ("husky", husky(35, resume=False), desktop_form, 3_000_000),
        "doberman_lost": ("doberman", doberman(45), plain, 22_000_000),
        "husky_29_days": ("husky", husky(29, resume=True), plain, 1_000_000),
    }
    ids = {}
    for name, (kind, key, form, size) in plan.items():
        folder = conversation_folders.conversation_folder(kind, project, key, form)
        assert folder is not None and folder.resolve().is_relative_to(home.resolve())
        home_dir = folder / "doggies-claude-home"
        home_dir.mkdir()
        (home_dir / "skills.bin").write_bytes(b"\0" * size)
        ids[name] = f"r5:{kind}:{key}:{form}"
    return temp, ids


def _fresh(home: Path, name: str) -> Path:
    """この fixture のフォルダと、その端末内の実行ログだけを作り直す。

    終了済みの実行ログは日数・件数によらず候補になる（#571）ので、前回の provision や UAT のログを残さない。
    """
    project = fresh_project(home, name)
    logs = project_logs(project, home=home)
    if logs.resolve().is_relative_to(home.resolve()):
        shutil.rmtree(logs, ignore_errors=True)
    for relative, body in ((".doggies/settings.json", "{}\n"), ("0_KeyContext/charter.md", "# Free-up UAT\n")):
        _write(project / relative, body)
    return project


def seed(home: Path) -> Path:
    home = fixture_home(home)
    now = datetime.now()

    project = _fresh(home, PROJECT)
    a, b, e = _ts(now, 40), _ts(now, 41), _ts(now, 5)
    _session(project, a, minutes=True, audio_seconds=60, transcription=True)  # 規則 2・3（録音は約 1.9 MB）
    _session(project, b, minutes=True, audio_seconds=10, transcription=True)
    # 30 日未満の会議（Issue #567: 手動ではいつでも選べる。自動整備は 30 日経つまで残す）
    folder_e = _session(project, e, minutes=False, audio_seconds=2, transcription=True)
    _write(folder_e / "transcript.live.txt", "ライブ文字起こしの例")
    retained = _session(project, _ts(now, 2), minutes=True, audio_seconds=1, transcription=False)
    (retained / "audio.wav").unlink()
    text_only = _session(project, _ts(now, 30), minutes=False, audio_seconds=1, transcription=False)
    (text_only / "audio.wav").unlink()
    _wav(folder_e / "onsite.wav", 5)
    _wav(folder_e / "remote.wav", 5)
    # 議事録の無い会議、文字起こしも無い会議、合成前の録音だけの会議（どれも規則 1・3 で、議事録の有無を問わない）
    c, d, f = _ts(now, 42), _ts(now, 43), _ts(now, 44)
    _session(project, c, minutes=False, audio_seconds=20, transcription=False)
    (_session(project, d, minutes=False, audio_seconds=15, transcription=False) / "transcript.txt").unlink()
    folder_f = _session(project, f, minutes=False, audio_seconds=1, transcription=False)
    (folder_f / "audio.wav").unlink()
    _wav(folder_f / "onsite.wav", 5)
    _wav(folder_f / "remote.wav", 5)
    local = project_logs(project, home=home)
    runs = _runs(local, (now - timedelta(days=day) for day in range(31, 53)))  # 規則 4 の候補（直近 20 件も含む）
    (fresh_run,) = _runs(local, [now - timedelta(days=2)])  # 30 日未満でも終了済みなら手動で選べる（#571）
    (active_run,) = _runs(local, [now - timedelta(days=40, hours=1)], status="running")  # 実行中は候補にならない
    # Issue #572: 案件内の旧実行ログ（期限切れと 30 日未満）と旧4目次は、候補にも保留にも出ず、消えない
    legacy = project / ".doggies/logs"
    old, recent = _runs(legacy, [now - timedelta(days=31), now - timedelta(days=29)])
    _write(legacy / "husky" / old / "events.jsonl 2.jsonl", "{}\n")
    retired = [legacy / "husky" / old, legacy / "husky" / recent]
    for kind in ("minutes", "work", "data", "routine"):
        page = project / ".doggies/index" / kind / "ALL_INDEX.md"
        _write(page, "---\ngenerated_by: doggies doberman\n---\n# old index\n")
        retired.append(page)
    conversation_temp, conversations = _conversations(home, project.resolve(), now)  # 規則 5

    empty = _fresh(home, EMPTY)
    # 管理情報だけが残った会議
    metadata = _session(empty, _ts(now, 5), minutes=False, audio_seconds=2, transcription=False)
    for name in ("audio.wav", "transcript.txt"):
        (metadata / name).unlink()
    # 実行中のログだけ（終了済みのログは日数によらず候補になるので置かない。#571）
    _runs(project_logs(empty, home=home), (now - timedelta(days=day) for day in range(1, 4)), status="running")

    bulk = _fresh(home, BULK)
    # 検証専用の犬名で同じ犬の 1,083 件を揃える（直近 20 件も含めて全件が候補。#571）。
    bulk_runs = _runs(
        project_logs(bulk, home=home),
        (now - timedelta(days=31, seconds=offset) for offset in range(1083)),
        dog=BULK_DOG,
    )

    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    for path, label in ((project, "free-up"), (empty, "free-up-empty"), (bulk, "free-up-bulk")):
        if not any(Path(row["path"]).resolve() == path.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(path), "name": label})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    recent_ids = sorted(
        f"r{rule}:{e}:{name}"
        for rule, name in (
            (1, "onsite.wav"),
            (1, "remote.wav"),
            (2, "transcription"),
            (3, "audio.wav"),
            (9, "transcript.txt"),
            (9, "transcript.live.txt"),
        )
    )
    payload = {
        "project": str(project),
        "local_logs": str(project_logs(project, home=home)),
        "legacy_protected_run": recent,
        "retired_paths": [path.relative_to(project).as_posix() for path in retired],
        "empty_project": str(empty),
        "bulk_project": str(bulk),
        "bulk_candidates": [f"r4:{BULK_DOG}:{name}" for name in bulk_runs],
        # 端末内の 30 日未満の終了済みログ（手動では選べる）と、実行中のログ（候補にならない）。Issue #571
        "local_recent_run": f"r4:husky:{fresh_run}",
        "local_active_run": f"r4:husky:{active_run}",
        "expected_candidates": sorted(
            [
                *recent_ids,
                *(f"r9:{stamp}:transcript.txt" for stamp in (a, b, c, f, text_only.name, retained.name)),
                f"r2:{a}:transcription",
                f"r2:{b}:transcription",
                f"r3:{a}:audio.wav",
                f"r3:{b}:audio.wav",
                f"r3:{c}:audio.wav",
                f"r3:{d}:audio.wav",
                f"r1:{f}:onsite.wav",
                f"r1:{f}:remote.wav",
                *(f"r4:husky:{name}" for name in (*runs, fresh_run)),
                *(ident for name, ident in conversations.items() if name != "husky_29_days"),
            ]
        ),
        # 規則 5 は desktop を TEMP・TMP をここへ向けて起動したときだけ候補に出る（実 %TEMP% には作らない）。
        "conversation_temp": str(conversation_temp),
        "conversations": conversations,
        # 30 日未満の会議の録音と文字起こしの途中経過（手動では選べる。Issue #567 AC-4）
        "recent_candidates": recent_ids,
    }
    target = home / "free-up.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "free_up", "path": str(seed(parser.parse_args().home))}))
