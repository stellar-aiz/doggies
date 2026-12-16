"""``doberman groom`` — 膨らんだプロジェクトの容量を、決まった規則で選んだ候補だけ消して減らす（#3203）。

LLM は使わない。host の Python だけで動き、1 回の実行で 1 つの RunLog（``groom``）を開く。

## 二相（プラン → 選択 → 適用）

``project import --restructure`` と同じ形を採る。

- ``groom DIR`` — 候補を調べて ``.doggies/doberman/groom/plan.json`` に保存するだけ。何も消さない
- ``groom DIR --only <id>...`` — 保存済みプランから、選ばれた候補だけを消す。``--only`` が無ければ消さない。
  全件を消す近道は持たない
- ``groom DIR --only-stdin`` — ``--only`` と同じ適用を、標準入力の 1 行（id の JSON 配列、UTF-8）で選ぶ。件数が引数の
  長さの上限（Windows は 1 回の起動で 32,767 文字）に縛られない（Issue #281）。改行まで読み、EOF は待たない
- ``groom DIR --json --progress`` — 同じくプランを作る。走査は 3 つの単位（会議フォルダ・実行ログ・会話用フォルダ）を
  並行に進め、終わった単位から ``groom_scanned`` を 1 行ずつ出す（#3607）。どれかが失敗すればプランを作らない

## 規則（候補になるのはこの 5 つだけ）

1. ``sessions/{ts}/onsite.wav``・``remote.wav`` — 同じ会議フォルダの ``audio.wav`` が WAV として読めて
   フレーム数が 0 より大きい（合成の途中で落ちた ``audio.wav`` はヘッダのフレーム数が 0 のまま残る）
2. ``sessions/{ts}/transcription/`` — 議事録ができている
3. ``sessions/{ts}/audio.*`` — 議事録ができていて、会議の日時から 30 日以上経ち、``transcript.txt`` が空でない
4. ``logs/{dog}/{run}/`` — 実行から 30 日以上経ち、その犬の新しい 20 件に入らない（今回の実行自身は数えない）
5. 会話用フォルダ — そのプロジェクトに記録が残っている会話のうち、最後に使ってから 30 日以上経ったものの
   会話用フォルダ（#3364）。id は ``r5:{種別}:{会話の鍵}:{パスの形}``、``path`` はフォルダの名前だけ。
   識別子に入るプロジェクトのパスは起動した経路で形が違う（desktop は拡張長の形）ので、1 つの会話に形ごとの
   フォルダがありうる。候補はフォルダごと（``conversation_folders.project_forms``）

対象はプロジェクトの中だけで、プロジェクトの外（一時フォルダを含む）は扱わない。例外は規則 5 の会話用フォルダで、
プロジェクトの会話の記録から識別子を組み立てて引いたもの（``commands/conversation_folders``）に限る。フォルダ名から
プロジェクトを逆算しないので、記録の無いフォルダ・ほかのプロジェクトの会話のフォルダは候補にならない。
「最後に使った日時」は会話の記録とターンの日時で数え、日時が取れない会話は候補にしない。「消すと失うもの」は
候補ごとに ``continuation`` で持つ（``restored``: 次に開くと書き戻す、``lost``: その会話の続きができなくなる）。
走査で会話用フォルダを引くと無ければ作られるので、引く前に無かったフォルダは空のまま消し、候補にしない。

「議事録ができている」は会議フォルダの ``.post-meeting-result.json`` の ``minutes_rel`` が、プロジェクト内の
実在するファイルを指すこと。指す先に無ければ、``patrol`` が月・年のフォルダへ移した（#3205）とみなし、
``Minutes/`` 以下に同じ名前がちょうど 1 件あるときだけ議事録ありとする（Shepherd の #3223 と同じ規則）。
Shepherd のコードは import せず、このファイルを自分で読む（犬同士はファイルで結合する）。
経過日数はフォルダ名の日時で数え、更新日時は使わない（同期後はあてにならない）。日数と件数は設定項目にしない。

## 安全則

- 処理中の会議（Shepherd のセッションロックを別の処理が持っている）は候補にしない。確かめるロックは犬に依らない
  ``commands/session_lock`` のもので、適用中はそのロックを持ったまま消す。動いている会話（会話のロックを別の処理が
  持っている）も同じく候補にせず、適用中はその会話のロックを持ったまま消す
- 適用はプランの ``path`` を規則 1〜4 の形にだけ照合し、id と規則が一致し、条件を調べ直して通ったものだけを消す。
  規則 5 はプランのパスを使わない。id から会話を読み直して条件を調べ直し、識別子から引き直したフォルダの名前が
  プランの ``path`` と一致するときだけ、引き直したフォルダを消す
- 消すときは親のフォルダを ``pinned_directory`` で固定し、その中の名前で消す。リンク・reparse point はたどらない。
  会話用フォルダは Windows で 260 文字を超えるパスと読み取り専用のファイルを含むので、
  拡張長の綴り（``paths.long_path``）の根から固定し、読み取り専用の属性を外してから消す
- 消したもの・消さなかったもの（理由つき）・合計サイズを RunLog に残す。サイズは論理サイズ（``st_size``）

## 終了コード

選んだものが 1 件でも消えなかったとき（プランに無い id・プランの後の変化・削除の失敗）は、終了コードは 1 で、
RunLog の summary も failed にする。消せた分は消したまま（#3256）。

``--only-stdin`` の入力が、空でない文字列だけの空でない JSON 配列でないときは、何も消さず、候補も調べ直さず、
保存済みプランも変えずに終了コード 1 にする（``groom_refused``、理由 ``selection_*``）。届いた入力は RunLog に写さない。

## 診断（画面からの削除、Issue #281）

選択を受け取れば ``groom_selection_received``（件数 ``selected``・重複を除いた ``unique``・引数の長さ ``args_chars``・
入力のバイト数 ``stdin_bytes``）を残す。起動の前後は Desktop の applog の ``[doberman-groom]``（doctor は読まない。
末尾に ``project=``）に ``apply_started``・``apply_failed stage=… os_error=…`` が、選択の件数と大きさつきで残る。
``stage`` は ``start``（起動か選択の送信。この groom の run が無ければ起動）・``process``（起動後の異常）・
``cli``（CLI が断った。``reason=`` が付く）・``closed``（結果を出さずに終了）。``os_error=206`` は Windows で引数か
パスが長すぎる失敗で、``args_chars`` が 32,767 より十分小さければパスの長さを疑う。

## プランの保存の失敗

プランの保存が Windows の共有違反（winerror 32、ほかのプロセスが ``plan.json`` を開いている）で失敗したときは、
``groom_plan_save_failed``（理由 ``plan_in_use``）を RunLog に残し、``error`` の envelope で「待ってから
もう一度」を伝えて終了コード 1 にする。前のプランは残り、一時ファイルは残さない（#3455）。ほかの失敗は上げる。
"""

from __future__ import annotations

import contextvars
import errno as errno_module
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import wave
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import click
from rich.console import Console

from doggies.commands import conversation_folders, session_lock
from doggies.commands.doberman import event_handlers, records
from doggies.commands.doberman.minutes_files import MINUTES_RELDIR, find_minutes
from doggies.commands.doberman.chat_lock import pinned_directory
from doggies.paths import LOGS_DIR, SESSIONS_DIR, is_reparse_point, is_reparse_stat, long_path
from doggies.services.runlog import RunLog

PLAN_RELDIR = Path(".doggies") / "doberman" / "groom"
PLAN_NAME = "plan.json"
MIN_AGE = timedelta(days=30)
KEEP_NEWEST_RUNS = 20

NOTICE = (
    "削除は元に戻せません。OneDrive などの同期フォルダでは、共有している全員から消えます。"
    "サイズは論理サイズで、手元に実体が無いファイルは消しても手元の空きは増えません。"
)

_STAGE = "groom"
#: Windows の共有違反（ERROR_SHARING_VIOLATION）。プランの保存でこれだけを「使用中」として扱う（#3455）。
_SHARING_VIOLATION = 32
_TS = r"\d{8}-\d{6}"
_SAFE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_SESSION_NAME = re.compile(rf"{_TS}\Z")
_DOG_NAME = re.compile(rf"{_SAFE}\Z")
_RUN_NAME = re.compile(rf"({_TS})-{_SAFE}\Z")
_SESSIONS = re.escape(SESSIONS_DIR.as_posix())
_LOGS = re.escape(LOGS_DIR.as_posix())
# 規則ごとの「消してよいパスの形」。適用はこの形に合うパスしか消さない（唯一の関門）。
_GRAMMAR = (
    (1, re.compile(rf"{_SESSIONS}/({_TS})/((?:onsite|remote)\.wav)\Z")),
    (2, re.compile(rf"{_SESSIONS}/({_TS})/(transcription)\Z")),
    (3, re.compile(rf"{_SESSIONS}/({_TS})/(audio\.[A-Za-z0-9]{{1,10}})\Z")),
    (4, re.compile(rf"{_LOGS}/({_SAFE})/({_TS}-{_SAFE})\Z")),
)
_DIRECTORY_RULES = frozenset({2, 4})
_CONVERSATION_RULE = 5
# 規則 5 の id。候補は ``r5:{種別}:{会話の鍵}:{パスの形}``、会話ごとに外したものはパスの形を持たない。
_CONVERSATION_ID = re.compile(r"r5:([a-z]+):(sk1-[0-9a-f]{32})(?::([a-z]+))?\Z")
_REASONS = {
    1: "mixed_audio_present",
    2: "minutes_done",
    3: "minutes_done_over_30_days",
    4: "old_beyond_newest_20",
    5: "conversation_unused_30_days",
}
# 規則ごとの（理由, 消すと失うもの）。一覧の表示用で、プランと RunLog には規則の番号と理由名だけを残す。
# 規則 5 の「消すと失うもの」は候補ごとの ``continuation`` で引く（``_LOSES``）。
_TEXT = {
    1: ("合成済みの録音（audio.wav）があります", "なし"),
    2: ("議事録ができています", "文字起こしをやり直すとき、最初からになります"),
    3: ("議事録ができて30日以上経っています", "録音からの議事録の作り直し（文字起こしからの作り直しは残ります）"),
    4: ("30日以上前の実行で、新しい20件に入りません", "doctor が遡れる履歴"),
    5: ("30日以上使っていない会話の会話用フォルダです", ""),
}
# 規則 5 で外したもののうち、数が多いので種別ごとの件数で残すもの（理由名 → 件数の項目）。
_COUNTED = {"too_recent": "kept_recent", "last_used_unknown": "last_used_unknown"}
_LOSES = {
    conversation_folders.RESTORED: "なし（次に開くと会話の記録から書き戻します）",
    conversation_folders.LOST: "この会話の続きができなくなります",
}
_REASON_NAME = re.compile(r"[a-z]+(?:_[a-z]+)*\Z")
#: 走査の単位と、その単位が調べる規則（#3607）。会議フォルダは 1 回たどって規則 1〜3 を調べる。並びが結果の順になる。
_UNITS: tuple[tuple[str, tuple[int, ...]], ...] = (("sessions", (1, 2, 3)), ("logs", (4,)), ("conversations", (5,)))


class GroomError(RuntimeError):
    """削除の途中で安全則に触れた（理由名を持つ）。"""


#: OS の番号 → 理由名。winerror 5 はアクセス拒否、32・33 はほかのプロセスが開いている・ロックしている。
_ACCESS_DENIED = ({5}, {errno_module.EACCES, errno_module.EPERM})
_IN_USE = {32, 33}


class GroomDeleteFailed(GroomError):
    """OS が削除を拒んだ。理由名（``access_denied`` / ``in_use`` / ``os_error``）と、落ちた段階・パス・番号を持つ。"""

    def __init__(self, stage: str, path: Path, cause: OSError) -> None:
        winerror = getattr(cause, "winerror", None)
        if winerror in _IN_USE:
            reason = "in_use"
        elif winerror in _ACCESS_DENIED[0] or cause.errno in _ACCESS_DENIED[1]:
            reason = "access_denied"
        else:
            reason = "os_error"
        super().__init__(reason)
        self.stage, self.path, self.cause = stage, path, cause

    def fields(self, root: Path) -> dict:
        """失敗の記録に足す欄。パスは ``root`` からの相対（外なら名前だけ）。"""
        try:
            entry = self.path.relative_to(root).as_posix()
        except ValueError:
            entry = self.path.name
        found = {"stage": self.stage, "entry": entry, "error": type(self.cause).__name__}
        for name in ("errno", "winerror"):
            if getattr(self.cause, name, None) is not None:
                found[name] = getattr(self.cause, name)
        return found


class _SessionTmpUnavailable(GroomError):
    """有効な enforcement が会話用フォルダを持たない（規則 5 は調べられない。消さずに残す）。"""

    def __init__(self) -> None:
        super().__init__("session_tmp_unavailable")


# ---------------------------------------------------------------------------
# パスと id
# ---------------------------------------------------------------------------


def _ident(rule: int, key: str, name: str) -> str:
    return f"r{rule}:{key}:{name}"


def _parse(path: str) -> tuple[int, str, str] | None:
    """``path`` が 4 つの形のどれかなら ``(規則, 会議 or 犬, 名前)``。どれでもなければ ``None``。"""
    for rule, pattern in _GRAMMAR:
        if match := pattern.fullmatch(path):
            return rule, match[1], match[2]
    return None


def _where(item: dict) -> dict:
    """RunLog 用の「どの会議・どの犬の実行か（規則 5 はどの会話か）」。機械が決めた名前だけを返す。"""
    if match := _CONVERSATION_ID.fullmatch(str(item.get("id", ""))):
        return {"dog": match[1], "conversation": match[2]}
    parsed = _parse(item["path"]) if isinstance(item.get("path"), str) else None
    if parsed is None:
        return {}
    rule, key, name = parsed
    return {"dog": key, "run": name} if rule == 4 else {"session": key}


def _parent(rule: int, key: str) -> Path:
    return (LOGS_DIR if rule == 4 else SESSIONS_DIR) / key


def _stamp(name: str) -> datetime | None:
    try:
        return datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def _size(path: Path) -> int:
    """論理サイズ。フォルダは中身の合計で、リンクはたどらない。"""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or is_reparse_stat(info):
        return info.st_size
    return sum(_size(child) for child in path.iterdir())


# ---------------------------------------------------------------------------
# 条件（プラン作成と適用の両方がここを通る）
# ---------------------------------------------------------------------------


def _minutes_done(project: Path, session: Path) -> bool:
    """``minutes_rel`` を実体解決して、プロジェクト内の通常ファイルを指すか。"""
    sidecar = session / ".post-meeting-result.json"
    if is_reparse_point(sidecar) or not sidecar.is_file():
        return False
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    rel = payload.get("minutes_rel") if isinstance(payload, dict) else None
    if not isinstance(rel, str) or not rel:
        return False
    root = project.resolve()
    target = (root / rel).resolve()
    try:
        if target.is_relative_to(root) and stat.S_ISREG(target.stat().st_mode):
            return True
    except OSError:
        pass
    # patrol が議事録を月・年のフォルダへ移した（#3205）。Shepherd と同じく、同じ名前がちょうど 1 件なら使う（#3223）。
    name = Path(rel).name
    return sum(path.name == name for path in find_minutes(project / MINUTES_RELDIR, project)) == 1


def _transcript_present(session: Path) -> bool:
    path = session / "transcript.txt"
    if is_reparse_point(path):
        return False
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False


def _mixed_audio_state(session: Path) -> str | None:
    path = session / "audio.wav"
    if is_reparse_point(path) or not path.is_file():
        return "mixed_audio_missing"
    try:
        with wave.open(str(path), "rb") as source:
            frames = source.getnframes()
    except (OSError, wave.Error, EOFError):
        return "mixed_audio_incomplete"
    return None if frames > 0 else "mixed_audio_incomplete"


def _session_entry_state(project: Path, rule: int, session: Path, name: str, now: datetime) -> str | None:
    """会議フォルダの 1 エントリが規則 ``rule`` の候補になれるか。なれなければ理由名。"""
    target = session / name
    if is_reparse_point(session) or is_reparse_point(target):
        return "linked_entry"
    if not target.exists():
        return "missing"
    if target.is_dir() != (rule in _DIRECTORY_RULES):
        return "unexpected_entry_type"
    if rule == 1:
        return _mixed_audio_state(session)
    if not _minutes_done(project, session):
        return "minutes_missing"
    if rule == 3:
        stamp = _stamp(session.name)
        if stamp is None or now - stamp < MIN_AGE:
            return "too_recent"
        if not _transcript_present(session):
            return "transcript_empty"
    return None


def _dog_runs(project: Path, dog: str, current: tuple[str, str]) -> list[str]:
    """その犬の RunLog の名前を新しい順に。今回の実行自身・リンク・形の違うものは数えない。"""
    root = project / LOGS_DIR / dog
    names = [
        entry.name
        for entry in root.iterdir()
        if _RUN_NAME.fullmatch(entry.name)
        and (dog, entry.name) != current
        and not is_reparse_point(entry)
        and entry.is_dir()
        and _stamp(entry.name) is not None
    ]
    return sorted(names, reverse=True)


def _run_state(index: int, name: str, now: datetime) -> str | None:
    if index < KEEP_NEWEST_RUNS:
        return "within_newest"
    stamp = _stamp(name)
    if stamp is None or now - stamp < MIN_AGE:
        return "too_recent"
    return None


def _session_busy(project: Path, ts: str) -> str | None:
    """別の処理がこの会議を持っているか。取れたらすぐ返す（理由名 or ``None``）。"""
    try:
        with session_lock.acquire_meeting_lock(project, ts):
            return None
    except session_lock.SessionBusy:
        return "session_busy"
    except session_lock.SessionLockError:
        return "session_lock_unavailable"


# ---------------------------------------------------------------------------
# プラン作成
# ---------------------------------------------------------------------------


def _candidate(project: Path, rule: int, key: str, name: str) -> dict:
    path = f"{_parent(rule, key).as_posix()}/{name}"
    return {
        "id": _ident(rule, key, name),
        "rule": rule,
        "path": path,
        "kind": "directory" if rule in _DIRECTORY_RULES else "file",
        "size_bytes": _size(project / path),
        "reason": _REASONS[rule],
    }


def _session_targets(session: Path) -> list[tuple[int, str]]:
    targets = [(1, name) for name in ("onsite.wav", "remote.wav") if os.path.lexists(session / name)]
    if os.path.lexists(session / "transcription"):
        targets.append((2, "transcription"))
    targets += [(3, path.name) for path in sorted(session.glob("audio.*"))]
    return targets


def _scan_sessions(project: Path, now: datetime) -> tuple[list[dict], list[dict]]:
    root = project / SESSIONS_DIR
    candidates: list[dict] = []
    excluded: list[dict] = []
    if is_reparse_point(root):
        return [], [{"path": SESSIONS_DIR.as_posix(), "reason": "linked_entry"}]
    if not root.is_dir():
        return [], []
    for session in sorted(root.iterdir()):
        rel = f"{SESSIONS_DIR.as_posix()}/{session.name}"
        if is_reparse_point(session):
            excluded.append({"path": rel, "reason": "linked_entry"})
            continue
        if not session.is_dir():
            continue
        if not _SESSION_NAME.fullmatch(session.name) or _stamp(session.name) is None:
            excluded.append({"path": rel, "reason": "unrecognized_name"})
            continue
        found, skipped = _scan_session(project, session, now)
        excluded += skipped
        # ロックは候補を持つ会議だけ確かめる（確かめるとロックファイルができ、ロックファイルは消さない仕様のため）。
        busy = _session_busy(project, session.name) if found else None
        if busy is not None:
            excluded += [{"id": c["id"], "rule": c["rule"], "path": c["path"], "reason": busy} for c in found]
            found = []
        candidates += found
    return candidates, excluded


def _scan_session(project: Path, session: Path, now: datetime) -> tuple[list[dict], list[dict]]:
    """1 つの会議フォルダの候補と、外したもの。"""
    found: list[dict] = []
    excluded: list[dict] = []
    for rule, name in _session_targets(session):
        path = f"{SESSIONS_DIR.as_posix()}/{session.name}/{name}"
        if _parse(path) is None:
            excluded.append({"rule": rule, "path": path, "reason": "unrecognized_name"})
            continue
        state = _session_entry_state(project, rule, session, name, now)
        if state is None:
            found.append(_candidate(project, rule, session.name, name))
        else:
            excluded.append({"id": _ident(rule, session.name, name), "rule": rule, "path": path, "reason": state})
    return found, excluded


def _scan_logs(project: Path, now: datetime, log: _Recorder) -> tuple[list[dict], list[dict]]:
    root = project / LOGS_DIR
    candidates: list[dict] = []
    excluded: list[dict] = []
    if is_reparse_point(root) or not root.is_dir():
        return [], []
    for dog_dir in sorted(root.iterdir()):
        rel = f"{LOGS_DIR.as_posix()}/{dog_dir.name}"
        if is_reparse_point(dog_dir):
            excluded.append({"path": rel, "reason": "linked_entry"})
            continue
        if not dog_dir.is_dir():
            continue
        if not _DOG_NAME.fullmatch(dog_dir.name):
            excluded.append({"path": rel, "reason": "unrecognized_name"})
            continue
        runs = _dog_runs(project, dog_dir.name, (log.dog, log.run_id))
        counts = {"within_newest": 0, "too_recent": 0}
        found = 0
        for index, name in enumerate(runs):
            state = _run_state(index, name, now)
            if state is None:
                candidates.append(_candidate(project, 4, dog_dir.name, name))
                found += 1
            else:
                counts[state] += 1
        # 新しい 20 件・30 日未満で外したものは数が多いので、犬ごとの件数で残す。
        log.event_sync(
            "groom_logs_scanned",
            stage=_STAGE,
            dog=dog_dir.name,
            runs=len(runs),
            kept_newest=counts["within_newest"],
            kept_recent=counts["too_recent"],
            candidates=found,
        )
    return candidates, excluded


def _conversation_state(conversation: conversation_folders.Conversation | None, now: datetime) -> str | None:
    """会話が規則 5 の候補になれるか（記録・日時の条件だけ）。なれなければ理由名。"""
    if conversation is None:
        return "conversation_record_missing"
    if conversation.state is not None:
        return conversation.state
    if conversation.last_used is None:
        return "last_used_unknown"
    return "too_recent" if now - conversation.last_used < MIN_AGE else None


def _folders_before() -> tuple[Path, set[str]] | str:
    """会話用フォルダの置き場と、いまある名前。引けなければ理由名。"""
    try:
        parent = conversation_folders.folders_parent()
        if parent is None:
            return "session_tmp_unavailable"
        return parent, set(os.listdir(long_path(parent)))
    except (click.ClickException, OSError):
        return "session_tmp_unavailable"


def _locate(kind: str, project: Path, key: str, form: str, existing: set[str]) -> Path | None:
    """ロックを持った状態で会話用フォルダを引く。引く前に無かった（いま作られた）フォルダは空のまま消して ``None``。"""
    folder = conversation_folders.conversation_folder(kind, project, key, form)
    if folder is None:
        raise _SessionTmpUnavailable
    if folder.name not in existing:
        folder.rmdir()
        return None
    return folder


def _conversation_ident(kind: str, key: str, form: str) -> str:
    return f"r{_CONVERSATION_RULE}:{kind}:{key}:{form}"


def _conversation_candidate(conversation: conversation_folders.Conversation, form: str, folder: Path) -> dict:
    assert conversation.last_used is not None
    return {
        "id": _conversation_ident(conversation.kind, conversation.key, form),
        "rule": _CONVERSATION_RULE,
        "path": folder.name,
        "kind": "directory",
        "size_bytes": _size(Path(long_path(folder))),
        "reason": _REASONS[_CONVERSATION_RULE],
        "continuation": conversation.continuation,
        "last_used": conversation.last_used.isoformat(timespec="seconds"),
    }


def _inspect_conversation(
    project: Path, conversation: conversation_folders.Conversation, existing: set[str]
) -> list[dict] | str:
    """30 日以上使っていない会話のフォルダをロックを持って調べる。パスの形ごとの候補（無ければ空）か、外した理由名。"""
    kind, key = conversation.kind, conversation.key
    try:
        with conversation_folders.acquire_lock(kind, project, key):
            found = []
            for form in conversation_folders.project_forms(project):
                folder = _locate(kind, project, key, form, existing)
                if folder is not None:
                    found.append(_conversation_candidate(conversation, form, folder))
            return found
    except session_lock.SessionBusy:
        return "conversation_busy"
    except session_lock.SessionLockError:
        return "conversation_lock_unavailable"
    except (_SessionTmpUnavailable, click.ClickException):
        return "session_tmp_unavailable"
    except (OSError, GroomError):
        return "folder_unreadable"


def _scan_conversations(project: Path, now: datetime, log: _Recorder) -> tuple[list[dict], list[dict]]:
    """規則 5。日時の条件で外したもの・フォルダが無いものは数が多いので、種別ごとの件数で残す。

    1 つの会話にパスの形（``conversation_folders.project_forms``）ごとのフォルダがありうるので、候補はフォルダごと。
    """
    candidates: list[dict] = []
    excluded: list[dict] = []
    folders: tuple[Path, set[str]] | str | None = None
    counts = {
        kind: {"conversations": 0, "kept_recent": 0, "last_used_unknown": 0, "no_folder": 0, "candidates": 0}
        for kind in conversation_folders.kinds()
    }
    for conversation in conversation_folders.list_conversations(project):
        count = counts[conversation.kind]
        count["conversations"] += 1
        state = _conversation_state(conversation, now)
        if state in _COUNTED:
            count[_COUNTED[state]] += 1
            continue
        found: list[dict] | str
        if state is not None:
            found = state
        else:
            # 置き場は 30 日以上使っていない会話があるときだけ引く（引くと使い捨てのフォルダを 1 つ作って消すため）。
            folders = folders if folders is not None else _folders_before()
            found = folders if isinstance(folders, str) else _inspect_conversation(project, conversation, folders[1])
        if isinstance(found, str):
            ident = f"r{_CONVERSATION_RULE}:{conversation.kind}:{conversation.key}"
            excluded.append({"id": ident, "rule": _CONVERSATION_RULE, "path": conversation.record, "reason": found})
        elif not found:
            count["no_folder"] += 1
        else:
            count["candidates"] += len(found)
            candidates += found
    for kind, count in counts.items():
        log.event_sync(
            "groom_conversations_scanned",
            stage=_STAGE,
            dog=kind,
            conversations=count["conversations"],
            kept_recent=count["kept_recent"],
            last_used_unknown=count["last_used_unknown"],
            no_folder=count["no_folder"],
            candidates=count["candidates"],
        )
    return candidates, excluded


class _Recorder:
    """1 つの走査単位が残す groom の行を溜める。単位は並行に走るので、書くのは呼び手のスレッドで単位の順に行う。

    共有の部品が ``current_runlog()`` へ直接書く診断（ロックの ``resource``・``link_check_failed`` など）は、
    溜めずにワーカーから起きた順に書く（Shepherd の ``asyncio.to_thread`` と同じ。値の順は結果に影響しない）。
    """

    def __init__(self, log: RunLog) -> None:
        self.dog, self.run_id = log.dog, log.run_id
        self.events: list[tuple[str, dict]] = []

    def event_sync(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


_Scanned = tuple[list[dict], list[dict]]


def _run_unit(scanner: Callable[[], _Scanned]) -> tuple[_Scanned | Exception, int]:
    """1 単位を走査し、（結果か例外, かかった時間 ms）を返す。例外は呼び手が単位の順に扱うので、ここでは上げない。"""
    started = time.monotonic()
    try:
        outcome: _Scanned | Exception = scanner()
    except Exception as exc:  # noqa: BLE001 — 呼び手が RunLog に残してから上げ直す（fail-closed）
        outcome = exc
    return outcome, round((time.monotonic() - started) * 1000)


def scan(
    project: Path,
    *,
    log: RunLog,
    now: datetime | None = None,
    on_scanned: Callable[[str, tuple[int, ...], list[dict]], None] | None = None,
) -> tuple[list[dict], list[dict]]:
    """候補と、外したもの（名前と理由）を返し、RunLog に残す。何も消さない。

    走査は 3 つの単位（``_UNITS``。会議フォルダは規則 1〜3 で 1 回だけたどる）を並行に進める（#3607）。
    ``on_scanned`` は単位が終わった順に、呼び手のスレッドで（単位の名前, 規則, その単位の候補）で呼ぶ。
    どれかの単位が失敗したら、ほかの単位の結果も返さずに上げる（プランを作らない。失敗は ``groom_scan_failed``）。
    戻り値と RunLog の行の順は、終わった順によらず単位の順に決まる。
    """
    now = now or datetime.now()
    recorders = {unit: _Recorder(log) for unit, _ in _UNITS}
    scanners: dict[str, Callable[[], _Scanned]] = {
        "sessions": lambda: _scan_sessions(project, now),
        "logs": lambda: _scan_logs(project, now, recorders["logs"]),
        "conversations": lambda: _scan_conversations(project, now, recorders["conversations"]),
    }
    rules = dict(_UNITS)
    outcomes: dict[str, tuple[_Scanned | Exception, int]] = {}
    with ThreadPoolExecutor(max_workers=len(_UNITS), thread_name_prefix="groom-scan") as pool:
        # ContextVar（RunLog 等）はワーカーへ自動では渡らない。1 つの Context は同時に 2 スレッドで
        # 入れないので、単位ごとに呼び手の文脈のコピーを作って走らせる。
        # stellar:debt(scope) 診断はワーカーから RunLog へ直に追記し直列化しない。upgrade: RunLog の追記に lock
        futures = {pool.submit(contextvars.copy_context().run, _run_unit, scanners[unit]): unit for unit, _ in _UNITS}
        for future in as_completed(futures):
            unit = futures[future]
            outcomes[unit] = future.result()
            result = outcomes[unit][0]
            if on_scanned is not None and not isinstance(result, Exception):
                on_scanned(unit, rules[unit], sorted(result[0], key=lambda c: (c["rule"], c["path"])))
    candidates: list[dict] = []
    excluded: list[dict] = []
    failures: list[Exception] = []
    for unit, _ in _UNITS:
        for event, fields in recorders[unit].events:
            log.event_sync(event, **fields)
        result, elapsed_ms = outcomes[unit]
        if isinstance(result, Exception):
            log.event_sync(
                "groom_scan_failed",
                stage=_STAGE,
                level="error",
                unit=unit,
                reason=type(result).__name__,
                elapsed_ms=elapsed_ms,
            )
            failures.append(result)
            continue
        found, skipped = result
        log.event_sync(
            "groom_scanned",
            stage=_STAGE,
            unit=unit,
            candidates=len(found),
            excluded=len(skipped),
            elapsed_ms=elapsed_ms,
        )
        candidates += found
        excluded += skipped
    if failures:
        raise failures[0]
    candidates.sort(key=lambda c: (c["rule"], c["path"]))
    for item in candidates:
        log.event_sync("groom_candidate", stage=_STAGE, **item, **_where(item))
    for item in excluded:
        log.event_sync("groom_excluded", stage=_STAGE, **item, **_where(item))
    return candidates, excluded


# ---------------------------------------------------------------------------
# 適用
# ---------------------------------------------------------------------------


def _delete(project: Path, parent: Path, name: str, *, directory: bool) -> int:
    """固定した親フォルダの中の ``name`` を消し、消した論理サイズを返す。"""
    with pinned_directory(project, parent) as (folder, fd):
        target = folder / name
        info = target.lstat() if os.name == "nt" else os.stat(name, dir_fd=fd, follow_symlinks=False)
        if is_reparse_stat(info):
            raise GroomError("linked_entry")
        if directory != stat.S_ISDIR(info.st_mode):
            raise GroomError("unexpected_entry_type")
        size = _size(target)
        if not directory:
            if os.name == "nt":
                os.unlink(target)
            else:
                os.unlink(name, dir_fd=fd)
        elif os.name == "nt":
            try:
                session_lock.remove_pinned_tree(project, parent / name)
            except session_lock.PinnedTreeLinked as exc:
                raise GroomError("linked_entry") from exc
            except session_lock.PinnedTreeRemoveFailed as exc:
                raise GroomDeleteFailed(exc.stage, exc.path, exc.cause) from exc.cause
        else:
            shutil.rmtree(name, dir_fd=fd)
    return size


def _apply_conversation(project: Path, item: dict, now: datetime) -> tuple[str, dict]:
    """規則 5 の 1 候補。プランのパスでは消さず、id から会話を読み直し、引き直したフォルダを消す。"""
    entry = {"id": item["id"], "rule": item["rule"]}
    match = _CONVERSATION_ID.fullmatch(item["id"])
    forms = conversation_folders.project_forms(project)
    if match is None or match[1] not in conversation_folders.kinds() or match[3] not in forms:
        return "kept", {**entry, "reason": "plan_entry_mismatch"}
    kind, key, form = match[1], match[2], match[3]
    folders = _folders_before()
    if isinstance(folders, str):
        return "kept", {**entry, "reason": folders}
    parent, existing = folders
    path = item["path"]
    try:
        with conversation_folders.acquire_lock(kind, project, key):
            state = _conversation_state(conversation_folders.read_conversation(project, kind, key), now)
            if state is not None:
                return "kept", {**entry, "reason": state}
            folder = _locate(kind, project, key, form, existing)
            if folder is None:  # プランの後に無くなっていた（いま引いて作られた空のフォルダは消した）
                return "kept", {**entry, "reason": "missing"}
            path = folder.name
            if folder.name != item["path"] or folder.parent != parent:
                return "kept", {**entry, "reason": "plan_entry_mismatch"}
            size = _delete(Path(long_path(parent)), Path(), folder.name, directory=True)
    except session_lock.SessionBusy:
        return "kept", {**entry, "reason": "conversation_busy"}
    except (_SessionTmpUnavailable, click.ClickException):
        return "kept", {**entry, "reason": "session_tmp_unavailable"}
    except (OSError, ValueError, RuntimeError) as exc:
        return _failed(entry, path, exc, Path(long_path(parent)))
    return "deleted", {**entry, "path": path, "size_bytes": size}


def _failure_reason(exc: BaseException) -> str:
    text = str(exc)
    if isinstance(exc, (GroomError, session_lock.SessionLockError)) and _REASON_NAME.fullmatch(text):
        return text
    return type(exc).__name__


def _failed(entry: dict, path: str, exc: BaseException, root: Path) -> tuple[str, dict]:
    """失敗の記録。OS が拒んだときは、段階・パス・OS の番号・元の型名を足す。"""
    extra = exc.fields(root) if isinstance(exc, GroomDeleteFailed) else {}
    return "failed", {**entry, "path": path, "reason": _failure_reason(exc), **extra}


def _apply_one(project: Path, item: dict, now: datetime, current: tuple[str, str]) -> tuple[str, dict]:
    """1 候補を確かめて消す。``("deleted" | "kept" | "failed", 記録)`` を返す。"""
    if item["rule"] == _CONVERSATION_RULE:
        return _apply_conversation(project, item, now)
    entry = {"id": item["id"], "rule": item["rule"]}
    parsed = _parse(item["path"])
    if parsed is None:
        return "kept", {**entry, "reason": "path_not_allowed"}
    rule, key, name = parsed
    if _ident(rule, key, name) != item["id"] or rule != item["rule"]:
        return "kept", {**entry, "reason": "plan_entry_mismatch"}
    path = f"{_parent(rule, key).as_posix()}/{name}"
    try:
        if rule == 4:
            if is_reparse_point(project / LOGS_DIR / key):
                return "kept", {**entry, "reason": "linked_entry"}
            runs = _dog_runs(project, key, current) if (project / LOGS_DIR / key).is_dir() else []
            state = _run_state(runs.index(name), name, now) if name in runs else "missing"
            if state is not None:
                return "kept", {**entry, "reason": state}
            size = _delete(project, _parent(rule, key), name, directory=True)
        else:
            with session_lock.acquire_meeting_lock(project, key):
                state = _session_entry_state(project, rule, project / SESSIONS_DIR / key, name, now)
                if state is not None:
                    return "kept", {**entry, "reason": state}
                size = _delete(project, _parent(rule, key), name, directory=rule in _DIRECTORY_RULES)
    except session_lock.SessionBusy:
        return "kept", {**entry, "reason": "session_busy"}
    except (OSError, ValueError, RuntimeError) as exc:
        return _failed(entry, path, exc, project)
    return "deleted", {**entry, "path": path, "size_bytes": size}


def apply(project: Path, plan: dict, only: tuple[str, ...], *, log: RunLog, now: datetime | None = None) -> dict:
    """選ばれた候補だけを、条件を調べ直してから消す。``only`` が空なら何も消さない。"""
    now = now or datetime.now()
    wanted = set(only)
    report: dict[str, list[dict]] = {"deleted": [], "kept": [], "failed": []}
    events = {"deleted": "groom_deleted", "kept": "groom_kept", "failed": "groom_delete_failed"}
    known: set[str] = set()
    for item in plan["candidates"]:
        known.add(item["id"])
        if item["id"] in wanted:
            outcome, record = _apply_one(project, item, now, (log.dog, log.run_id))
        else:
            outcome, record = "kept", {"id": item["id"], "rule": item["rule"], "reason": "not_selected"}
        report[outcome].append(record)
        # 会議・犬・実行の名前は RunLog にだけ足す（標準出力の envelope と同じ dict は変えない）。
        log.event_sync(
            events[outcome], stage=_STAGE, level="error" if outcome == "failed" else "info", **record, **_where(record)
        )
    for ident in sorted(wanted - known):
        record = {"id": ident, "reason": "not_in_plan"}
        report["kept"].append(record)
        log.event_sync("groom_kept", stage=_STAGE, **record)
    return {**report, "freed_bytes": sum(item["size_bytes"] for item in report["deleted"])}


def _load_plan(project: Path) -> dict | None:
    """保存済みプラン。無ければ ``None``、形が違えば ``ValueError``。"""
    plan = records.read_document(project, PLAN_RELDIR, PLAN_NAME)
    if plan is None:
        return None
    candidates = plan.get("candidates")
    if plan.get("version") != 1 or not isinstance(candidates, list):
        raise ValueError("plan_invalid")
    for item in candidates:
        if not (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and isinstance(item.get("path"), str)
            and type(item.get("rule")) is int
        ):
            raise ValueError("plan_invalid")
    return plan


# ---------------------------------------------------------------------------
# CLI の入口
# ---------------------------------------------------------------------------


def _emit(event: str, payload: dict, *, level: str = "info") -> None:
    event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope(event, payload, level=level))


def _texts(item: dict) -> tuple[str, str]:
    """候補の（理由, 消すと失うもの）。規則 5 の「消すと失うもの」は候補ごとの ``continuation`` で決まる。"""
    reason, loses = _TEXT[item["rule"]]
    if item["rule"] == _CONVERSATION_RULE:
        loses = _LOSES[item["continuation"]]
    return reason, loses


def _with_text(item: dict) -> dict:
    reason, loses = _texts(item)
    return {**item, "reason_text": reason, "loses": loses}


def _megabytes(size: int) -> str:
    return f"{size / 1_000_000:,.1f} MB"


def _emit_scanned(unit: str, rules: tuple[int, ...], candidates: list[dict]) -> None:
    """途中経過の 1 行（``--progress``、#3607）。画面の表示のためで、選べても消せるのは ``groom_planned`` の後だけ。"""
    payload = {
        "unit": unit,
        "rules": list(rules),
        "candidates": [_with_text(item) for item in candidates],
        "total_bytes": sum(item["size_bytes"] for item in candidates),
    }
    _emit("groom_scanned", payload)


def _run_plan(project: Path, log: RunLog, *, json_output: bool, progress: bool = False) -> int:
    candidates, excluded = scan(project, log=log, on_scanned=_emit_scanned if json_output and progress else None)
    plan = {
        "version": 1,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "run_id": log.run_id,
        "candidates": candidates,
    }
    try:
        records.publish_document(project, PLAN_RELDIR, PLAN_NAME, plan)
    except OSError as exc:
        if getattr(exc, "winerror", None) != _SHARING_VIOLATION:
            raise
        # 前のプランはそのまま残る（publish_document が一時ファイルを片付ける）。待って実行し直せば通る。
        reason = "plan_in_use"
        log.event_sync(
            "groom_plan_save_failed",
            stage=_STAGE,
            level="error",
            reason=reason,
            errno=exc.errno,
            winerror=_SHARING_VIOLATION,
            file=PLAN_NAME,
            candidates=len(candidates),
        )
        log.mark_failed(reason, winerror=_SHARING_VIOLATION)
        message = (
            "候補の一覧（plan.json）を保存できませんでした。ほかの処理がこのファイルを開いています。"
            "少し待ってから、もう一度お試しください。"
        )
        if json_output:
            _emit("error", {"message": message, "reason": reason}, level="error")
        else:
            Console(stderr=True, highlight=False).print(message)
        return 1
    total = sum(item["size_bytes"] for item in candidates)
    log.event_sync("groom_planned", stage=_STAGE, candidates=len(candidates), total_bytes=total)
    log.write_summary(
        check_type="groom", mode="plan", candidates=len(candidates), excluded=len(excluded), total_bytes=total
    )
    plan_path = (PLAN_RELDIR / PLAN_NAME).as_posix()
    if json_output:
        _emit(
            "groom_planned",
            {
                "candidates": [_with_text(item) for item in candidates],
                "excluded": excluded,
                "total_bytes": total,
                "plan_path": plan_path,
                "notice": NOTICE,
            },
        )
        return 0
    console = Console(highlight=False)
    console.print(f"消してよい候補: {len(candidates)} 件（合計 {_megabytes(total)}）")
    for item in candidates:
        reason, loses = _texts(item)
        console.print(f"- {item['id']}  {_megabytes(item['size_bytes'])}  {item['path']}")
        console.print(f"    理由: {reason} / 消すと失うもの: {loses}")
    console.print(f"プラン: {plan_path}")
    console.print("消すには --only <id> で候補を選んでください（繰り返し可）。")
    console.print(NOTICE)
    return 0


def _refuse(log: RunLog, reason: str, message: str, *, json_output: bool, **fields: Any) -> int:
    """何も消さずに断る。理由は RunLog と利用者の両方へ出す。"""
    log.event_sync("groom_refused", stage=_STAGE, level="error", reason=reason, **fields)
    log.mark_failed(reason)
    if json_output:
        _emit("error", {"message": message, "reason": reason}, level="error")
    else:
        Console(stderr=True, highlight=False).print(message)
    return 1


def _parse_selection(line: bytes) -> tuple[str, ...]:
    """標準入力の 1 行を選択の id にする。形が違えば理由の名前を持つ ``GroomError``。"""
    if not line.strip():
        raise GroomError("selection_missing")
    try:
        ids = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise GroomError("selection_not_json") from exc
    if not isinstance(ids, list):
        raise GroomError("selection_not_list")
    if not ids:
        raise GroomError("selection_empty")
    if not all(isinstance(item, str) and item for item in ids):
        raise GroomError("selection_invalid_id")
    return tuple(ids)


def _run_apply_stdin(project: Path, log: RunLog, *, json_output: bool) -> int:
    """標準入力の 1 行で選ばれた候補を消す（Issue #281）。入力が不正なら、プランを読む前に断る。"""
    # 引数の長さは Windows の上限と比べるための値。引数そのものは残さない。
    facts: dict[str, Any] = {"source": "stdin", "args_chars": len(subprocess.list2cmdline(sys.argv))}
    try:
        line = sys.stdin.buffer.readline()
        facts["stdin_bytes"] = len(line)
        only = _parse_selection(line)
    except (GroomError, OSError) as exc:
        reason = str(exc) if isinstance(exc, GroomError) else "selection_unreadable"
        numbers = {name: value for name in ("errno", "winerror") if (value := getattr(exc, name, None)) is not None}
        message = f"選択した候補を受け取れませんでした（{reason}）。何も削除していません。"
        return _refuse(log, reason, message, json_output=json_output, **facts, **numbers)
    log.event_sync("groom_selection_received", stage=_STAGE, selected=len(only), unique=len(set(only)), **facts)
    return _run_apply(project, only, log, json_output=json_output)


def _run_apply(project: Path, only: tuple[str, ...], log: RunLog, *, json_output: bool) -> int:
    try:
        plan = _load_plan(project)
        reason = "plan_missing"
    except (OSError, ValueError, RuntimeError):
        plan, reason = None, "plan_invalid"
    if plan is None:
        message = f"保存済みのプランを読めません（{reason}）。先に --only を付けずに実行してください。"
        return _refuse(log, reason, message, json_output=json_output)
    report = apply(project, plan, only, log=log)
    counts = {key: len(report[key]) for key in ("deleted", "kept", "failed")}
    not_deleted = [item for item in report["kept"] if item["reason"] != "not_selected"]
    log.event_sync(
        "groom_applied",
        stage=_STAGE,
        deleted=counts["deleted"],
        kept=counts["kept"],
        failed=counts["failed"],
        not_deleted=len(not_deleted),
        freed_bytes=report["freed_bytes"],
    )
    log.write_summary(check_type="groom", mode="apply", freed_bytes=report["freed_bytes"], **counts)
    # 選んだものが 1 件でも消えなければ、終了コードと summary を失敗にする（#3256）。
    if report["failed"]:
        log.mark_failed("groom_delete_failed", count=counts["failed"])
    if not_deleted:
        log.mark_failed("groom_not_deleted", count=len(not_deleted))
    failed = bool(report["failed"] or not_deleted)
    if json_output:
        _emit("groom_applied", report, level="error" if failed else "info")
    else:
        _print_applied(report, not_deleted)
    return int(failed)


def _print_applied(report: dict, not_deleted: list[dict]) -> None:
    """適用の結果の人向けの表示（``--json`` なし）。"""
    console = Console(highlight=False)
    console.print(f"削除しました: {len(report['deleted'])} 件（{_megabytes(report['freed_bytes'])}）")
    for item in report["deleted"]:
        console.print(f"- {item['id']}  {_megabytes(item['size_bytes'])}")
    for item in not_deleted:
        console.print(f"消しませんでした: {item['id']}（{item['reason']}）")
    for item in report["failed"]:
        console.print(f"[red]削除に失敗しました: {item['id']}（{item['reason']}）[/]")


def run_groom(
    dir: str, *, only: tuple[str, ...], json_output: bool, progress: bool = False, only_stdin: bool = False
) -> int:
    """``progress``（``--json`` と併せる、#3607）なら、プランの前に走査の単位が終わった順に ``groom_scanned``
    （``unit``・``rules``・その単位の候補・``total_bytes``）を 1 行ずつ出す。付けなければ出力は今までどおり。
    最後の ``groom_planned`` は ``plan.json`` を保存した後にだけ出て、中身は ``progress`` によらず同じ。
    """
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        if only_stdin:
            return _run_apply_stdin(project, log, json_output=json_output)
        if only:
            return _run_apply(project, only, log, json_output=json_output)
        return _run_plan(project, log, json_output=json_output, progress=progress)
