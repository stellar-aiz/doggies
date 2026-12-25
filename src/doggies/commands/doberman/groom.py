"""``doberman groom`` — 膨らんだプロジェクトの容量を、決まった規則で選んだ候補だけ消して減らす（#3203）。

LLM は使わない。host の Python だけで動き、1 回の実行で 1 つの RunLog（``groom``）を開く。

## 二相（調べる → 選んで消す）

調べた結果は保存しない（Issue #350）。消すときは id から場所を組み立て直し、規則の形と条件を調べ直す。

- ``groom DIR`` — 候補を調べて出すだけ。何も消さず、何も保存しない
- ``groom DIR --only <id>...`` — 指定した id の候補だけを、条件を調べ直してから消す。先に調べた実行は要らない
- ``groom DIR --only-stdin`` — 選択 ID を UTF-8 の JSON 配列 1 行で受け取り、同じ適用処理を使う（#281）。
  空・不正入力・``--only`` との併用は終了コード 2 で拒否する
- ``groom DIR --json --progress`` — 同じく候補を調べる。走査は 3 つの単位（会議フォルダ・実行ログ・会話用フォルダ）を
  並行に進め、終わった単位から ``groom_scanned`` を 1 行ずつ出す（#3607）。調べ終えた単位の候補は、ほかの単位を
  待たずに ``--only`` で消せる。失敗した単位は ``groom_scan_failed`` と最後の ``groom_planned`` の ``failed_units`` に
  出し、ほかの単位の候補は出す

## 規則

規則の一覧（対象・条件・文言）は ``groom_rules`` が正本。

規則 6 の旧4目次は全員の移行確認を明示し、生成内容・原本・全公開版が一致した場合だけ。選択後も再照合する。

対象はプロジェクトの中だけで、プロジェクトの外（一時フォルダを含む）は扱わない。例外は規則 5 の会話用フォルダで、
プロジェクトの会話の履歴から識別子を組み立てて引いたもの（``commands/conversation_folders``）に限る。フォルダ名から
プロジェクトを逆算しないので、履歴の無いフォルダ・ほかのプロジェクトの会話のフォルダは候補にならない。
会話は会話一覧と同じ 1 行（``saved_conversations.summary``）で読み、「最後に使った日時」は最後の発言の日時で数える。
履歴や記録が読めない会話は、その理由名で候補から外す（Issue #412）。消しても会話は続けられる
（次に開くと発言履歴から作り直す。Issue #371）。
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
- 適用は規則 1〜4・7 の id（``r{規則}:{会議 or 犬}:{名前}``）からパスを組み立て、規則ごとの形（``Rule.shape``）に
  合い、組み立て直した id が一致し、会議の名前が日時として読め、条件を調べ直して通ったものだけを消す。形に合わない
  id は ``path_not_allowed`` で消さない。一度一覧に出た id かは確かめない（一覧に出ていなくても、形と条件を満たす
  ものはもともと消してよいもの）。規則 5 は id から会話を読み直して条件を調べ直し、識別子から引き直したフォルダが
  会話用フォルダの置き場の直下にあるときだけ消す
- 消すときは親のフォルダを ``pinned_directory`` で固定し、その中の名前で消す。リンク・reparse point はたどらない。
  会話用フォルダは Windows で 260 文字を超えるパスと読み取り専用のファイルを含むので、
  拡張長の綴り（``paths.long_path``）の根から固定し、読み取り専用の属性を外してから消す
- 消したもの・消さなかったもの（理由つき）・合計サイズを RunLog に残す。サイズは論理サイズ（``st_size``）

## 終了コード

選んだものが 1 件でも消えなかったとき（形に合わない id・調べた後の変化・削除の失敗）は、終了コードは 1 で、
RunLog の summary も failed にする。消せた分は消したまま（#3256）。

調査で 1 つでも単位が失敗したときは、終了コードは 1 で、summary も failed（``groom_scan_failed``）にする。
全部の単位が失敗しても ``error`` ではなく、候補 0 件の ``groom_planned`` を出す（Issue #350）。

一括削除の入力は ``groom_selection_read`` または ``groom_refused``（``selection_input_invalid``）で診断する。
``selected_count`` は配列の項目数（配列を読めなければ ``--only`` の個数）、``argv_chars`` は引数を空白で結んだ長さ。
Desktop の起動・送信失敗は ``doggies doctor env`` の ``desktop_lifecycle`` で
``operation=doberman_groom`` の ``child_error`` を確認する。
``failure_stage`` が ``spawn`` なら起動、``stdin_write`` なら送信の失敗。``os_error`` は取得できた OS エラー番号。
Desktop 側の件数は送信前の選択数で、引数長は開発時の uv の引数も含む。選択の JSON は記録しない。
"""

from __future__ import annotations

import contextvars
import errno as errno_module
import functools
import json
import os
import re
import shutil
import stat
import sys
import time
import wave
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import click
from rich.console import Console

from doggies.commands import conversation_folders, project_settings, saved_conversations, session_lock
from doggies.commands.conversation_history import history_keys, history_name, history_reldir
from doggies.commands.doberman import event_handlers, retired_pages
from doggies.commands.doberman.groom_rules import CONVERSATION, OLD_RECORDING, RULES, SAFE, TS
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files
from doggies.commands.session_lock import pinned_directory
from doggies.paths import LOGS_DIR, SESSIONS_DIR, is_reparse_point, is_reparse_stat, long_path
from doggies.services.runlog import RunLog

MIN_AGE = timedelta(days=30)
KEEP_NEWEST_RUNS = 20

NOTICE = (
    "削除は元に戻せません。OneDrive などの同期フォルダでは、共有している全員から消えます。"
    "サイズは論理サイズで、手元に実体が無いファイルは消しても手元の空きは増えません。"
)

_STAGE = "groom"
_SESSION_NAME = re.compile(rf"{TS}\Z")
_DOG_NAME = re.compile(rf"{SAFE}\Z")
_RUN_NAME = re.compile(rf"({TS})-{SAFE}\Z")
# パスを組み立てる規則の id。会議・犬・名前は ``:`` を含まない。番号と形は ``RULES`` で確かめる。
_PATH_ID = re.compile(r"r([1-9]):([^:]+):([^:]+)\Z")
# 規則 5 の id。候補は ``r5:{種別}:{会話の鍵}:{パスの形}``、会話ごとに外したものはパスの形を持たない。
_CONVERSATION_ID = re.compile(r"r5:([a-z]+):(sk1-[0-9a-f]{32})(?::([a-z]+))?\Z")
# 規則 5 で外したもののうち、数が多いので種別ごとの件数で残すもの（理由名 → 件数の項目）。
_COUNTED = {"too_recent": "kept_recent"}
_REASON_NAME = re.compile(r"[a-z]+(?:_[a-z]+)*\Z")
#: 走査の単位と、その単位が調べる規則（#3607）。会議フォルダは 1 回たどって全部の規則を調べる。並びが結果の順になる。
_UNITS: tuple[tuple[str, tuple[int, ...]], ...] = tuple(
    (unit, tuple(number for number, rule in RULES.items() if rule.unit == unit))
    for unit in ("sessions", "logs", "conversations")
)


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


def _ident(rule: int, key: str, name: str) -> str:
    return f"r{rule}:{key}:{name}"


def _parse(path: str) -> tuple[int, str, str] | None:
    """``path`` が形のどれかなら ``(最初に合った規則, 会議 or 犬, 名前)``。どれでもなければ ``None``。"""
    for number, rule in RULES.items():
        if rule.shape is not None and (match := rule.shape.fullmatch(path)):
            return number, match[1], match[2]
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


def _target(project: Path, ident: str) -> tuple[int | None, tuple[str, ...] | None]:
    """id を（規則, 場所を組み立てる部分）に読む。調査が出す id と削除が受け取る id はここだけで決める（Issue #350）。

    部分は、規則 1〜4・7 が（会議 or 犬, 名前）、規則 5 が（種別, 会話の鍵, パスの形）。規則が読めなければ
    ``(None, None)``、規則は読めても形に合わなければ部分は ``None``。規則 1〜4・7 は、組み立てたパスが ``Rule.shape`` に
    合い、組み立て直すと同じ id になるものだけで、会議は日時として読める名前だけ。規則 5 は、いまある種別と
    このプロジェクトのパスの形だけ。
    """
    if match := retired_pages.ID.fullmatch(ident):
        return retired_pages.RULE, match.groups()
    if ident.startswith(f"r{CONVERSATION}:"):
        match = _CONVERSATION_ID.fullmatch(ident)
        if (
            match is None
            or match[1] not in conversation_folders.kinds()
            or match[3] not in conversation_folders.project_forms(project)
        ):
            return CONVERSATION, None
        return CONVERSATION, (match[1], match[2], match[3])
    match = _PATH_ID.fullmatch(ident)
    defined = RULES.get(int(match[1])) if match is not None else None
    if match is None or defined is None or defined.shape is None:
        return None, None
    rule, key, name = int(match[1]), match[2], match[3]
    formed = defined.shape.fullmatch(f"{_parent(rule, key).as_posix()}/{name}")
    if formed is None or formed.groups() != (key, name) or (rule != 4 and _stamp(key) is None):
        return rule, None
    return rule, (key, name)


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


def _archived_minutes(project: Path) -> Counter[str]:
    """``Minutes/`` 以下の議事録の名前ごとの件数（patrol が移した議事録を名前で引くため）。"""
    return Counter(path.name for path in _minutes_files(project / MINUTES_RELDIR, project))


class _SessionChecks:
    """1 つの会議の合成録音・議事録・文字起こしを、要ったときに各 1 回だけ確かめる（Issue #365）。

    同期フォルダでは読むたびに取得を待ちうるので、同じ会議の対象どうしで答えを共有する。調査の間だけ持ち、
    保存しない。適用は対象ごとに新しく作り、会議のロックの下で調べ直す。``archived`` は移した議事録の件数を返す
    （調査は全体で 1 回だけ数えたものを渡す）。
    """

    def __init__(self, project: Path, session: Path, archived: Callable[[], Counter[str]] | None = None) -> None:
        self._project, self._session = project, session
        self._archived = archived or functools.partial(_archived_minutes, project)

    @functools.cached_property
    def mixed_audio(self) -> str | None:
        path = self._session / "audio.wav"
        if is_reparse_point(path) or not path.is_file():
            return "mixed_audio_missing"
        try:
            with wave.open(str(path), "rb") as source:
                frames = source.getnframes()
        except (OSError, wave.Error, EOFError):
            return "mixed_audio_incomplete"
        return None if frames > 0 else "mixed_audio_incomplete"

    @functools.cached_property
    def minutes_done(self) -> bool:
        """``minutes_rel`` を実体解決して、プロジェクト内の通常ファイルを指すか。"""
        sidecar = self._session / ".post-meeting-result.json"
        if is_reparse_point(sidecar) or not sidecar.is_file():
            return False
        try:
            payload = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        rel = payload.get("minutes_rel") if isinstance(payload, dict) else None
        if not isinstance(rel, str) or not rel:
            return False
        root = self._project.resolve()
        target = (root / rel).resolve()
        try:
            if target.is_relative_to(root) and stat.S_ISREG(target.stat().st_mode):
                return True
        except OSError:
            pass
        # patrol が月・年のフォルダへ移した（#3205）。同じ名前がちょうど 1 件なら使う（Shepherd の #3223 と同じ）。
        return self._archived()[Path(rel).name] == 1

    @functools.cached_property
    def transcript_present(self) -> bool:
        """空白以外の文字があるか。全体を読む（後ろの文字コード異常を見落として候補を広げない）。"""
        path = self._session / "transcript.txt"
        if is_reparse_point(path):
            return False
        try:
            return bool(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return False

    def state(self, rule: int, name: str, now: datetime) -> str | None:
        """会議フォルダの 1 エントリが規則 ``rule`` の候補になれるか。なれなければ理由名。規則 3・7 は日数が先。"""
        session = self._session
        target = session / name
        if is_reparse_point(session) or is_reparse_point(target):
            return "linked_entry"
        if not target.exists():
            return "missing"
        if target.is_dir() != RULES[rule].directory:
            return "unexpected_entry_type"
        if rule == 1:
            return self.mixed_audio
        if rule in (3, OLD_RECORDING):
            stamp = _stamp(session.name)
            if stamp is None or now - stamp < MIN_AGE:
                return "too_recent"
        if rule == OLD_RECORDING:
            return None
        if not self.minutes_done:
            return "minutes_missing"
        if rule == 3 and not self.transcript_present:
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
        and _live_run(entry)
        and _stamp(entry.name) is not None
    ]
    return sorted(names, reverse=True)


def _live_run(path: Path) -> bool:
    """辿らずに見て、リンクではないフォルダか（数える実行ログの形）。"""
    return not is_reparse_point(path) and path.is_dir()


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


def _candidate(project: Path, rule: int, key: str, name: str) -> dict:
    path = f"{_parent(rule, key).as_posix()}/{name}"
    return {
        "id": _ident(rule, key, name),
        "rule": rule,
        "path": path,
        "kind": "directory" if RULES[rule].directory else "file",
        "size_bytes": _size(project / path),
        "reason": RULES[rule].reason,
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
    archived = functools.cache(functools.partial(_archived_minutes, project))  # 要ったときに全体で 1 回（Issue #365）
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
        found, skipped = _scan_session(project, session, now, archived)
        excluded += skipped
        # ロックは候補を持つ会議だけ確かめる（確かめるとロックファイルができ、ロックファイルは消さない仕様のため）。
        busy = _session_busy(project, session.name) if found else None
        if busy is not None:
            excluded += [{"id": c["id"], "rule": c["rule"], "path": c["path"], "reason": busy} for c in found]
            found = []
        candidates += found
    return candidates, excluded


def _scan_session(
    project: Path, session: Path, now: datetime, archived: Callable[[], Counter[str]]
) -> tuple[list[dict], list[dict]]:
    """1 つの会議フォルダの候補と、外したもの。"""
    found: list[dict] = []
    excluded: list[dict] = []
    checks = _SessionChecks(project, session, archived)
    for rule, name in _session_targets(session):
        path = f"{SESSIONS_DIR.as_posix()}/{session.name}/{name}"
        # ロックを取る前に外す（ロックを取るとロックファイルが残るため）。判断は削除と同じ ``_target``。
        if _target(project, _ident(rule, session.name, name))[1] is None:
            excluded.append({"rule": rule, "path": path, "reason": "unrecognized_name"})
            continue
        state = checks.state(rule, name, now)
        # 規則 1・3 から外れた録音も、30 日以上経っていれば規則 7 の候補にする（Issue #532）。
        if state is not None and rule in (1, 3) and checks.state(OLD_RECORDING, name, now) is None:
            rule, state = OLD_RECORDING, None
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


def _last_used(chat: dict) -> datetime:
    """最後に使った日時。会話一覧と同じ最後の発言の日時を、``now`` と比べられる現地時刻（タイムゾーンなし）にする。"""
    at = datetime.fromisoformat(chat["updated_at"])
    return at.astimezone().replace(tzinfo=None) if at.tzinfo is not None else at


def _conversation_state(chat: dict | None, now: datetime) -> str | None:
    """会話一覧と同じ 1 行の会話が規則 5 の候補になれるか。なれなければ理由名（読めなければ一覧と同じ理由名）。"""
    if chat is None:
        return "conversation_missing"
    if chat["error"] is not None:
        return chat["error"]
    return "too_recent" if now - _last_used(chat) < MIN_AGE else None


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
    return f"r{CONVERSATION}:{kind}:{key}:{form}"


def _conversation_candidate(kind: str, chat: dict, form: str, folder: Path) -> dict:
    return {
        "id": _conversation_ident(kind, chat["chat_key"], form),
        "rule": CONVERSATION,
        "path": folder.name,
        "kind": "directory",
        "size_bytes": _size(Path(long_path(folder))),
        "reason": RULES[CONVERSATION].reason,
        "last_used": _last_used(chat).isoformat(timespec="seconds"),
    }


def _inspect_conversation(project: Path, kind: str, chat: dict, existing: set[str]) -> list[dict] | str:
    """30 日以上使っていない会話のフォルダをロックを持って調べる。パスの形ごとの候補（無ければ空）か、外した理由名。"""
    key = chat["chat_key"]
    try:
        with session_lock.acquire_session_lock(project, key, dog=kind):
            found = []
            for form in conversation_folders.project_forms(project):
                folder = _locate(kind, project, key, form, existing)
                if folder is not None:
                    found.append(_conversation_candidate(kind, chat, form, folder))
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

    1 つの会話に複数のフォルダがありうるので、候補はフォルダごと。
    """
    candidates: list[dict] = []
    excluded: list[dict] = []
    folders: tuple[Path, set[str]] | str | None = None
    zero = {"conversations": 0, "kept_recent": 0, "no_folder": 0, "candidates": 0}
    counts = {kind: dict(zero) for kind in conversation_folders.kinds()}
    for kind, count in counts.items():
        for key in history_keys(project, kind):
            chat = saved_conversations.summary(project, kind, key)
            if chat is None:
                continue
            count["conversations"] += 1
            state = _conversation_state(chat, now)
            if state in _COUNTED:
                count[_COUNTED[state]] += 1
                continue
            found: list[dict] | str
            if state is not None:
                found = state
            else:
                # 置き場は 30 日以上使っていない会話があるときだけ引く（引くと使い捨てのフォルダを作って消すため）
                folders = folders if folders is not None else _folders_before()
                found = folders if isinstance(folders, str) else _inspect_conversation(project, kind, chat, folders[1])
            if isinstance(found, str):
                path = (history_reldir(kind) / history_name(key)).as_posix()
                ident = f"r{CONVERSATION}:{kind}:{key}"
                excluded.append({"id": ident, "rule": CONVERSATION, "path": path, "reason": found})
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


def _offer(project: Path, scanned: _Scanned) -> _Scanned:
    """候補は ``_target`` が読める id だけにし、読めないものは外したもの（``unrecognized_name``）へ回す。

    削除は ``_target`` が読めない id を消さないので、調査もその id を候補に出さない（Issue #350）。
    """
    found, excluded = scanned
    offered = [item for item in found if _target(project, item["id"])[1] is not None]
    dropped = [
        {"id": item["id"], "rule": item["rule"], "path": item["path"], "reason": "unrecognized_name"}
        for item in found
        if item not in offered
    ]
    return offered, excluded + dropped


def _run_unit(project: Path, scanner: Callable[[], _Scanned]) -> tuple[_Scanned | Exception, int]:
    """1 単位を走査し、（結果か例外, かかった時間 ms）を返す。例外は呼び手が単位の順に扱うので、ここでは上げない。"""
    started = time.monotonic()
    try:
        outcome: _Scanned | Exception = _offer(project, scanner())
    except Exception as exc:  # noqa: BLE001 — 呼び手がその単位だけを失敗として RunLog と結果に残す（Issue #350）
        outcome = exc
    return outcome, round((time.monotonic() - started) * 1000)


def scan(
    project: Path,
    *,
    log: RunLog,
    now: datetime | None = None,
    confirmed: bool = False,
    on_scanned: Callable[[str, tuple[int, ...], list[dict]], None] | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """候補と、外したもの（名前と理由）と、調べられなかった単位を返し、RunLog に残す。何も消さない。

    走査は 3 つの単位（``_UNITS``。会議フォルダは規則 1〜3・7 で 1 回だけたどる）を並行に進める（#3607）。
    ``on_scanned`` は単位が終わった順に、呼び手のスレッドで（単位の名前, 規則, その単位の候補）で呼ぶ。
    失敗した単位は ``groom_scan_failed`` に残して ``{unit, rules, reason}`` で返し、ほかの単位の候補は返す
    （Issue #350）。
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
        futures = {
            pool.submit(contextvars.copy_context().run, _run_unit, project, scanners[unit]): unit for unit, _ in _UNITS
        }
        for future in as_completed(futures):
            unit = futures[future]
            outcomes[unit] = future.result()
            result = outcomes[unit][0]
            if on_scanned is not None and not isinstance(result, Exception):
                on_scanned(unit, rules[unit], sorted(result[0], key=lambda c: (c["rule"], c["path"])))
    candidates: list[dict] = []
    excluded: list[dict] = []
    failed: list[dict] = []
    for unit, _ in _UNITS:
        for event, fields in recorders[unit].events:
            log.event_sync(event, **fields)
        result, elapsed_ms = outcomes[unit]
        if isinstance(result, Exception):
            reason = type(result).__name__
            log.event_sync(
                "groom_scan_failed",
                stage=_STAGE,
                level="error",
                unit=unit,
                reason=reason,
                elapsed_ms=elapsed_ms,
            )
            failed.append({"unit": unit, "rules": list(rules[unit]), "reason": reason})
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
    pages, held = retired_pages.scan(project, confirmed)
    candidates.extend(pages)
    excluded.extend(held)
    if pages and on_scanned:
        on_scanned("indexes", (retired_pages.RULE,), pages)
    candidates.sort(key=lambda c: (c["rule"], c["path"]))
    for item in candidates:
        log.event_sync("groom_candidate", stage=_STAGE, **item, **_where(item))
    for item in excluded:
        log.event_sync("groom_excluded", stage=_STAGE, **item, **_where(item))
    return candidates, excluded, failed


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


def _apply_conversation(project: Path, entry: dict, target: tuple[str, ...], now: datetime) -> tuple[str, dict]:
    """規則 5 の 1 候補（``_target`` が読んだ種別・鍵・パスの形）。会話を読み直し、引き直したフォルダを消す。"""
    kind, key, form = target
    folders = _folders_before()
    if isinstance(folders, str):
        return "kept", {**entry, "reason": folders}
    parent, existing = folders
    path = ""
    try:
        with session_lock.acquire_session_lock(project, key, dog=kind):
            state = _conversation_state(saved_conversations.summary(project, kind, key), now)
            if state is not None:
                return "kept", {**entry, "reason": state}
            folder = _locate(kind, project, key, form, existing)
            if folder is None:  # 無かった（いま引いて作られた空のフォルダは消した）
                return "kept", {**entry, "reason": "missing"}
            path = folder.name
            if folder.parent != parent:
                return "kept", {**entry, "reason": "path_not_allowed"}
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


class _RunRanks:
    """規則 4 の適用の間だけ、犬ごとの RunLog の一覧を使い回す（Issue #353）。

    一覧を対象ごとに取り直すと、同じ犬の古いログをまとめて消したときに確認の量が件数の 2 乗で増える。
    保持した一覧は「消してよい」と言えるときだけ使う。保持した新しい 20 件が今も有効で、対象がその
    20 件より後ろの実名なら、外で新しいログが増えても対象の順位は下がるだけなので、取り直さずに消せる。
    言えなければ一覧を取り直して従来どおり判定する（残す理由は取り直した一覧で決める）。``listed`` は全件を
    数えた回数で、``groom_applied`` に残す（犬の数より多ければ、外で上位が変わったか残す判定が続いた）。
    """

    def __init__(self, project: Path, current: tuple[str, str]) -> None:
        self._project = project
        self._current = current
        self._runs: dict[str, list[str]] = {}
        self.listed = 0

    def state(self, dog: str, name: str, now: datetime) -> str | None:
        """``_run_state`` と同じ答え（消してよければ ``None``、残すなら理由名）。"""
        runs = self._runs.get(dog)
        if runs is not None and self._beyond_newest(dog, runs, name, now):
            return None
        runs = _dog_runs(self._project, dog, self._current) if (self._project / LOGS_DIR / dog).is_dir() else []
        self.listed += 1
        self._runs[dog] = runs
        return _run_state(runs.index(name), name, now) if name in runs else "missing"

    def _beyond_newest(self, dog: str, runs: list[str], name: str, now: datetime) -> bool:
        # 実名に完全一致で含まれることを見る（大文字小文字を区別しない FS で、実名と違う id を通さない）。
        # 残すかどうかは調査と同じ _run_state だけが決める。ここで足すのは、保持した一覧がまだ正しいかの確認だけ。
        if name not in runs or _run_state(runs.index(name), name, now) is not None:
            return False
        root = self._project / LOGS_DIR / dog
        return all(_live_run(root / run) for run in (*runs[:KEEP_NEWEST_RUNS], name))


def _apply_one(project: Path, ident: str, now: datetime, ranks: _RunRanks, confirmed: bool) -> tuple[str, dict]:
    """1 つの id を確かめて消す。``("deleted" | "kept" | "failed", 記録)`` を返す。"""
    rule, target = _target(project, ident)
    entry: dict = {"id": ident} if rule is None else {"id": ident, "rule": rule}
    if rule is None or target is None:
        return "kept", {**entry, "reason": "path_not_allowed"}
    if rule == retired_pages.RULE:
        return retired_pages.inspect_page(project, target[0], confirmed, ident)
    if rule == CONVERSATION:
        return _apply_conversation(project, entry, target, now)
    return _apply_local(project, entry, rule, target, now, ranks)


def _apply_local(project: Path, entry: dict, rule: int, target: tuple[str, ...], now: datetime, ranks: _RunRanks):
    key, name = target
    path = f"{_parent(rule, key).as_posix()}/{name}"
    try:
        if rule == 4:
            if is_reparse_point(project / LOGS_DIR / key):
                return "kept", {**entry, "reason": "linked_entry"}
            state = ranks.state(key, name, now)
            if state is not None:
                return "kept", {**entry, "reason": state}
            size = _delete(project, _parent(rule, key), name, directory=True)
        else:
            # 無い会議のロックは取らない（取るとロックファイルが残る。ロックファイルは消さない仕様）。
            if not os.path.lexists(project / _parent(rule, key)):
                return "kept", {**entry, "reason": "missing"}
            with session_lock.acquire_meeting_lock(project, key):
                state = _SessionChecks(project, project / _parent(rule, key)).state(rule, name, now)
                if state is not None:
                    return "kept", {**entry, "reason": state}
                size = _delete(project, _parent(rule, key), name, directory=RULES[rule].directory)
    except session_lock.SessionBusy:
        return "kept", {**entry, "reason": "session_busy"}
    except (OSError, ValueError, RuntimeError) as exc:
        return _failed(entry, path, exc, project)
    return "deleted", {**entry, "path": path, "size_bytes": size}


def apply(
    project: Path, only: tuple[str, ...], *, confirmed: bool = False, log: RunLog, now: datetime | None = None
) -> dict:
    """選ばれた id だけを、形と条件を調べ直してから消す。同じ id は入力の順で 1 回。``only`` が空なら何も消さない。"""
    now = now or datetime.now()
    report: dict[str, list[dict]] = {"deleted": [], "kept": [], "failed": []}
    events = {"deleted": "groom_deleted", "kept": "groom_kept", "failed": "groom_delete_failed"}
    ranks = _RunRanks(project, (log.dog, log.run_id))
    for ident in dict.fromkeys(only):
        outcome, record = _apply_one(project, ident, now, ranks, confirmed)
        report[outcome].append(record)
        # 会議・犬・実行の名前は RunLog にだけ足す（標準出力の envelope と同じ dict は変えない）。
        log.event_sync(
            events[outcome], stage=_STAGE, level="error" if outcome == "failed" else "info", **record, **_where(record)
        )
    freed_bytes = sum(item["size_bytes"] for item in report["deleted"])
    return {**report, "freed_bytes": freed_bytes, "logs_listed": ranks.listed}


def _emit(event: str, payload: dict, *, level: str = "info") -> None:
    event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope(event, payload, level=level))


def _with_text(item: dict) -> dict:
    rule = RULES[item["rule"]]
    return {**item, "reason_text": rule.text, "loses": rule.loses}


def _megabytes(size: int) -> str:
    return f"{size / 1_000_000:,.1f} MB"


def _emit_scanned(unit: str, rules: tuple[int, ...], candidates: list[dict]) -> None:
    """途中経過の 1 行（``--progress``、#3607）。この行の候補は、ほかの単位を待たずに ``--only`` で消せる。"""
    payload = {
        "unit": unit,
        "rules": list(rules),
        "candidates": [_with_text(item) for item in candidates],
        "total_bytes": sum(item["size_bytes"] for item in candidates),
    }
    _emit("groom_scanned", payload)


def _run_scan(project: Path, log: RunLog, *, confirmed: bool, json_output: bool, progress: bool = False) -> int:
    candidates, excluded, failed = scan(
        project, log=log, confirmed=confirmed, on_scanned=_emit_scanned if json_output and progress else None
    )
    total = sum(item["size_bytes"] for item in candidates)
    # 最後の行の名前は今までどおり ``groom_planned``（一覧は保存しないが、desktop と doctor が読む名前）。
    # RunLog には単位の名前だけを残す（理由は単位ごとの ``groom_scan_failed`` にある）。
    log.event_sync(
        "groom_planned",
        stage=_STAGE,
        candidates=len(candidates),
        total_bytes=total,
        failed_units=[item["unit"] for item in failed],
    )
    log.write_summary(
        check_type="groom", mode="plan", candidates=len(candidates), excluded=len(excluded), total_bytes=total
    )
    # 調べられなかった単位があれば、ほかの単位の候補は出したうえで失敗にする（Issue #350）。
    if failed:
        log.mark_failed("groom_scan_failed", count=len(failed))
    if json_output:
        _emit(
            "groom_planned",
            {
                "candidates": [_with_text(item) for item in candidates],
                "excluded": excluded,
                "total_bytes": total,
                "failed_units": failed,
                "notice": NOTICE,
            },
            level="error" if failed else "info",
        )
    else:
        _print_scanned(candidates, failed, total)
        retired_pages.print_held(excluded)
    return int(bool(failed))


def _print_scanned(candidates: list[dict], failed: list[dict], total: int) -> None:
    """候補の調査の人向けの表示（``--json`` なし）。"""
    console = Console(highlight=False)
    console.print(f"消してよい候補: {len(candidates)} 件（合計 {_megabytes(total)}）")
    for item in candidates:
        rule = RULES[item["rule"]]
        size = f"{item['size_bytes']} バイト" if item["rule"] == retired_pages.RULE else _megabytes(item["size_bytes"])
        console.print(f"- {item['id']}  {size}  {item['path']}")
        console.print(f"    理由: {rule.text} / 消すと失うもの: {rule.loses}")
    for item in failed:
        console.print(f"[red]調べられなかった種類: {item['unit']}（{item['reason']}）[/]")
    console.print("消すには --only <id> で候補を選んでください（繰り返し可）。")
    console.print(NOTICE)


def automatic(
    project: Path, log: RunLog, *, clock: Callable[[], datetime], execute_if: Callable[[Path], bool] | None = None
) -> bool:
    """案件ロック下で自動整理の対象があるかを返す。execute_if 省略時は走査だけで終える。"""
    try:
        candidates, _, _ = scan(project, log=log, now=clock().replace(tzinfo=None))
        allowed = project_settings.get_value(project, "doberman.auto_delete_recordings") in (None, "true")
        selected = []
        for item in candidates:
            policy = RULES[item["rule"]].auto_policy
            if policy == "automatic" or (policy == "recording_permission" and allowed):
                selected.append(item["id"])
            else:
                reason = "permission_required" if policy == "recording_permission" else "manual_only"
                log.event_sync("groom_kept", stage=_STAGE, id=item["id"], rule=item["rule"], reason=reason)
        if selected and execute_if is not None and execute_if(project):
            report = apply(project, tuple(selected), log=log, now=clock().replace(tzinfo=None))
            _log_applied(log, report)
        return bool(selected)
    except (OSError, ValueError, session_lock.SessionLockError, GroomError) as exc:
        log.event_sync("patrol_groom_failed", stage=_STAGE, level="error", reason=type(exc).__name__)
        return False


def _log_applied(log: RunLog, report: dict) -> dict[str, int]:
    """手動・自動ともに同じ指標でローカルの削除結果を残す。"""
    counts = {key: len(report[key]) for key in ("deleted", "kept", "failed")}
    log.event_sync(
        "groom_applied",
        stage=_STAGE,
        deleted=counts["deleted"],
        kept=counts["kept"],
        failed=counts["failed"],
        freed_bytes=report["freed_bytes"],
        logs_listed=report["logs_listed"],
    )
    return counts


def _run_apply(project: Path, only: tuple[str, ...], log: RunLog, *, confirmed: bool, json_output: bool) -> int:
    report = apply(project, only, log=log, confirmed=confirmed)
    counts = _log_applied(log, report)
    report.pop("logs_listed")  # RunLog にだけ残す
    log.write_summary(check_type="groom", mode="apply", freed_bytes=report["freed_bytes"], **counts)
    # 選んだものが 1 件でも消えなければ、終了コードと summary を失敗にする（#3256）。
    if report["failed"]:
        log.mark_failed("groom_delete_failed", count=counts["failed"])
    if report["kept"]:
        log.mark_failed("groom_not_deleted", count=counts["kept"])
    failed = bool(report["failed"] or report["kept"])
    if json_output:
        _emit("groom_applied", report, level="error" if failed else "info")
    else:
        _print_applied(report)
    return int(failed)


def _print_applied(report: dict) -> None:
    """適用の結果の人向けの表示（``--json`` なし）。"""
    console = Console(highlight=False)
    console.print(f"削除しました: {len(report['deleted'])} 件（{_megabytes(report['freed_bytes'])}）")
    for item in report["deleted"]:
        console.print(f"- {item['id']}  {_megabytes(item['size_bytes'])}")
    for item in report["kept"]:
        console.print(f"消しませんでした: {item['id']}（{item['reason']}）")
    for item in report["failed"]:
        console.print(f"[red]削除に失敗しました: {item['id']}（{item['reason']}）[/]")


def _read_selection(only: tuple[str, ...], log: RunLog) -> tuple[str, ...]:
    """標準入力は改行で区切る。空選択を候補の調査へ渡さない。"""
    count = len(only)
    argv_chars = len(" ".join(sys.argv[1:]))
    try:
        if only:
            raise click.UsageError("--only と --only-stdin は併用できません。")
        line = sys.stdin.buffer.readline()
        if not line.endswith(b"\n"):
            raise click.UsageError("--only-stdin には改行で終わる JSON 1 行が必要です。")
        ids = json.loads(line.decode("utf-8"))
        if isinstance(ids, list):
            count = len(ids)
            if ids and all(isinstance(item, str) and item for item in ids):
                log.event_sync("groom_selection_read", stage=_STAGE, selected_count=count, argv_chars=argv_chars)
                return tuple(ids)
        raise click.UsageError("--only-stdin には空でない文字列だけを含む空でない配列が必要です。")
    except (ValueError, RecursionError):
        message = "--only-stdin の UTF-8 JSON を読めません。"
        err = None
    except (click.UsageError, OSError) as exc:
        message = exc.message if isinstance(exc, click.UsageError) else "--only-stdin を読み取れません。"
        err = exc
    log.event_sync(
        "groom_refused",
        stage=_STAGE,
        level="error",
        reason="selection_input_invalid",
        selected_count=count,
        argv_chars=argv_chars,
        failure_stage="input",
        errno=getattr(err, "errno", None),
        winerror=getattr(err, "winerror", None),
    )
    log.mark_failed("selection_input_invalid")
    raise click.UsageError(message)


def run_groom(
    dir: str,
    *,
    only: tuple[str, ...],
    json_output: bool,
    only_stdin: bool = False,
    progress: bool = False,
    confirmed: bool = False,
) -> int:
    """``progress``（``--json`` と併せる、#3607）なら、最後の結果の前に走査の単位が終わった順に ``groom_scanned``
    （``unit``・``rules``・その単位の候補・``total_bytes``）を 1 行ずつ出す。付けなければ出力は今までどおり。
    最後の ``groom_planned`` は全単位を調べ終えてから出て、中身は ``progress`` によらず同じ。
    """
    project = Path(dir).resolve()
    if not project.is_dir():
        raise ValueError("project_directory_missing")
    with RunLog(cwd=project, dog="doberman", run_kind="groom") as log:
        if only_stdin:
            only = _read_selection(only, log)
        if only:
            return _run_apply(project, only, log, confirmed=confirmed, json_output=json_output)
        return _run_scan(project, log, confirmed=confirmed, json_output=json_output, progress=progress)
