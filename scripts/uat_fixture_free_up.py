"""Projects with and without free-up candidates for desktop UAT (#3209).

``doggies doberman groom`` の規則 1〜4 の候補が並ぶプロジェクトと、候補が 1 件も無いプロジェクト、規則 4 の候補だけが
1,063 件並ぶプロジェクト（Issue #281）を作る。
日時は「今」からの相対で、UAT が実際にファイルを消すので、provision のたびにこの 3 つのフォルダだけを作り直す。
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
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from uat_fixture_paths import fixture_home, fresh_project
from doggies.paths import user_config_dir

PROJECT = "20260101_free-up"
EMPTY = "20260101_free-up-empty"
MANY = "20260101_free-up-many"
MANY_CANDIDATES = 1_063  # 1,062 件を選ぶと、id を引数に並べる渡し方では Windows の上限を超える（Issue #281）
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


def _runs(project: Path, dog: str, now: datetime, days: range) -> list[str]:
    names = []
    for day in days:
        name = f"{_ts(now, day)}-status"
        _write(project / ".doggies/logs" / dog / name / "summary.json", '{"status": "completed"}\n')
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
    from doggies.commands import conversation_folders
    from doggies.commands.doberman import journal as doberman_journal
    from doggies.commands.doberman import records as doberman_records
    from doggies.commands.husky import journal as husky_journal

    def husky(days: float, *, resume: bool) -> str:
        key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
        at = now - timedelta(days=days)
        husky_journal.write_chat_record(
            project, chat_key=key, session_id=str(uuid4()), title="UAT の会話", backend="claude", now=at
        )
        husky_journal.write_turn(
            project, run_id=turn, prompt="予算案を", reply="承知しました", session_id=None,
            resume_session_id=None, now=at, chat_key=key,
        )  # fmt: skip
        if resume:
            _write(project / ".doggies/chat/husky/resume" / f"{key}-{turn}.json", "{}\n")
        return key

    def doberman(days: float) -> str:
        key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
        at = now - timedelta(days=days)
        record = {
            "version": 1, "session_key": key, "backend": "claude", "session_id": str(uuid4()), "title": "UAT の会話",
            "sent": True, "run_id": at.strftime("%Y%m%d-%H%M%S") + "-chat",
        }  # fmt: skip
        doberman_records.write(project, record, exclusive=True)
        fields = {
            "at": at.astimezone().isoformat(timespec="seconds"), "author": None, "prompt": "議事録を整理して",
            "session_key": key, "session_id": record["session_id"], "resume_session_id": None, "outcome": "completed",
        }  # fmt: skip
        doberman_journal.write_turn(project, turn, fields, "整理しました")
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
    """この fixture のフォルダだけを作り直す。"""
    project = fresh_project(home, name)
    for relative, body in ((".doggies/settings.json", "{}\n"), ("0_KeyContext/charter.md", "# Free-up UAT\n")):
        _write(project / relative, body)
    return project


def seed(home: Path) -> Path:
    home = fixture_home(home)
    now = datetime.now()

    project = _fresh(home, PROJECT)
    a, b, e = _ts(now, 40), _ts(now, 41), _ts(now, 5)
    _session(project, a, minutes=True, audio_seconds=60, transcription=True)  # 規則 2・3（録音は約 1.9 MB）
    folder_b = _session(project, b, minutes=True, audio_seconds=10, transcription=True)  # AC-5 で議事録を消す
    folder_e = _session(project, e, minutes=False, audio_seconds=2, transcription=False)  # 規則 1
    _wav(folder_e / "onsite.wav", 5)
    _wav(folder_e / "remote.wav", 5)
    runs = _runs(project, "husky", now, range(31, 53))  # 22 件。新しい 20 件を超える 2 件が規則 4
    conversation_temp, conversations = _conversations(home, project.resolve(), now)  # 規則 5

    empty = _fresh(home, EMPTY)
    _session(empty, _ts(now, 5), minutes=False, audio_seconds=2, transcription=False)
    _runs(empty, "husky", now, range(1, 4))

    many = _fresh(home, MANY)
    many_runs = _runs(many, "husky", now, range(31, 31 + 20 + MANY_CANDIDATES))

    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    for path, label in ((project, "free-up"), (empty, "free-up-empty"), (many, "free-up-many")):
        if not any(Path(row["path"]).resolve() == path.resolve() for row in data["projects"]):
            data["projects"].append({"path": str(path), "name": label})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")

    minutes_b = json.loads((folder_b / ".post-meeting-result.json").read_text(encoding="utf-8"))["minutes_rel"]
    payload = {
        "project": str(project),
        "empty_project": str(empty),
        "many": {"project": str(many), "candidates": MANY_CANDIDATES, "newest_runs": many_runs[:20]},
        "expected_candidates": sorted(
            [
                f"r1:{e}:onsite.wav",
                f"r1:{e}:remote.wav",
                f"r2:{a}:transcription",
                f"r2:{b}:transcription",
                f"r3:{a}:audio.wav",
                f"r3:{b}:audio.wav",
                *(f"r4:husky:{name}" for name in runs[20:]),
                *(ident for name, ident in conversations.items() if name != "husky_29_days"),
            ]
        ),
        # 規則 5 は desktop を TEMP・TMP をここへ向けて起動したときだけ候補に出る（実 %TEMP% には作らない）。
        "conversation_temp": str(conversation_temp),
        "conversations": conversations,
        "break_condition": {"candidate": f"r3:{b}:audio.wav", "delete_minutes": minutes_b},
    }
    target = home / "free-up.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "free_up", "path": str(seed(parser.parse_args().home))}))
