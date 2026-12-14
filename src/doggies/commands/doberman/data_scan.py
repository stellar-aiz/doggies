"""``patrol --target data`` の走査と、直置きのファイルの中身の印（#3501、#3503 で ``data_tags.py`` から分けた）。

``2_Data/`` の、ファイルを直接持つフォルダ 1 つごとに ``TAG.md`` のバイト列を集める（``scan``。タグの状態は
``tags.py``・``data_tags.py`` が決める）。``TAG.md`` 自身、直下の ``MAINTENANCE.md``、ドットで始まるもの、Office の
ロックファイル（``~$``）、``Thumbs.db``・``desktop.ini`` はデータにしない。先頭の frontmatter（``generated_by`` を含む）
では外さず、消し忘れた以前の目次 ``2_Data/INDEX.md`` もデータとして扱う（#35）。データにしない理由は
``data_exclusion`` が 1 か所で決め、直置きの移動（``data_bury``）も同じ理由を使う。リンク・ジャンクションは辿らず
名前を残す。

``scan`` は中身を 1 バイトも読まない（名前・バイト数・更新日時だけ）。直置きのファイルをしまう段（``data_bury``）が
中身を読むときは、``.doggies/doberman/data-hashes.json`` に ``相対パス → (バイト数と更新日時の印, sha256)`` を持ち、
印が一致すればその sha256 を使う。1 回に中身を読む量には件数と合計バイト数の上限を置く
（``MAX_EXAMINE_FILES``・``MAX_EXAMINE_BYTES``、``Examiner``）。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import excerpt, records, tagging
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.domain.doberman import data_tag
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.tag import TAG_NAME
from doggies.paths import warn_link_check_failed
from doggies.services.runlog import RunLog, current_runlog

DATA_RELDIR = Path("2_Data")
DOBERMAN_RELDIR = Path(".doggies") / "doberman"
CACHE_NAME = "data-hashes.json"
MAX_EXAMINE_FILES = 500  # 1 回の実行で中身を読むファイルの数
MAX_EXAMINE_BYTES = 2 * 1024**3  # 1 回の実行で中身を読む合計バイト数
HYDRATE_GLOBS = (f"{DATA_RELDIR.as_posix()}/**/*",)
#: 整備の要るフォルダの状態。
_SKIP_NAMES = frozenset(("thumbs.db", "desktop.ini"))
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CHUNK = 1 << 20


@dataclass(frozen=True)
class File:
    path: str  # 2_Data/ からの相対パス
    size: int
    mtime: int  # 更新日時 ns
    digest: str | None = None  # 内容の sha256。まだ調べていなければ None
    problem: str | None = None  # 開けなかった理由の名前（#3502）。あれば中身を読まない

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def stamp(self) -> str:
        """バイト数と更新日時の印（中身を読まずに、前に調べたときと同じかを決める）。"""
        encoded = json.dumps([[self.name, self.size, self.mtime]], ensure_ascii=False)
        return sha256(encoded.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class Folder:
    path: str  # 2_Data/ からの相対パス（末尾が /）
    files: tuple[File, ...]
    data: bytes | None  # TAG.md のバイト列。無ければ None
    problem: str | None = None  # TAG.md を読めない・書けない理由（リンク・パスが長すぎる ``path_too_long`` など）


@dataclass(frozen=True)
class Scan:
    folders: list[Folder]  # パス順
    loose: list[File]  # 2_Data/ 直下のファイル
    unsupported: list[dict]  # {"path", "reason"}
    gone: list[str]  # 前に調べたが今は無いパス
    cache: dict[str, dict]  # 相対パス → {"stamp", "sha256"}（読んだときのまま）
    complete: bool = True  # 2_Data/ の下を読み切れたか（読めないフォルダが無い）


def data_exclusion(name: str, *, top: bool) -> str | None:
    """データにしない理由の名前（``2_Data/`` を歩く側と直置きの移動の側が共有する、#29）。データなら ``None``。

    名前だけで決め、中身は見ない（#35）。直下の ``MAINTENANCE.md`` は ``maintenance_file``、ドット・``~$`` で始まる
    もの・``Thumbs.db`` など・置き換えの一時ファイル・``TAG.md`` は ``hidden``。リンク・フォルダ・開けないものは
    呼び出し側が扱う。
    """
    if top and rules.is_file_name(name):
        return "maintenance_file"
    hidden = name.startswith((".", "~$")) or name.lower() in _SKIP_NAMES or records.is_temporary(name)
    return "hidden" if hidden or name == TAG_NAME else None


def _skipped(name: str, top: bool) -> bool:
    """データにしない名前か（中身を開かない入力の印 ``patrol_sources`` も使う）。"""
    return data_exclusion(name, top=top) is not None


def _linked(entry: os.DirEntry[str]) -> bool:
    """エントリの情報だけで、リンク（symlink・ジャンクション）か。1 件ずつ問い合わせ直さない（Issue #210）。

    調べられなければ ``link_check_failed`` を残し、リンクとして扱う（#3302。``paths.is_link`` と同じ）。
    """
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError as error:
        if (log := current_runlog()) is not None:
            log.record_link_check_failed(entry.path, error)
        else:
            warn_link_check_failed(entry.path, error)
        return True


def _refused(entry: os.DirEntry[str]) -> str | None:
    """辿らない理由（名前に制御文字・リンク）。"""
    if _CONTROL.search(entry.name):
        return "invalid_name"
    return "link" if _linked(entry) else None


def _stat(entry: os.DirEntry[str]) -> os.stat_result | str:
    """``stat`` の結果か、開けなかった理由の名前（名前に制御文字・リンク・``stat`` の失敗）。

    リンクでないと確かめた後なので、辿らずに調べた結果は辿った結果と同じ。Windows では列挙のときの情報を使い、
    問い合わせ直さない。
    """
    try:
        return _refused(entry) or entry.stat(follow_symlinks=False)
    except OSError:
        return "unreadable"


def _file(entry: os.DirEntry[str], relative: str, unsupported: list[dict]) -> File | None:
    """直下のファイル 1 件（``data_exclusion`` で外すものは None）。開けなかったものは ``unsupported`` に足し、
    フォルダの中なら理由を持つ ``File`` にする（直下なら None）。"""
    if data_exclusion(entry.name, top=not relative):
        return None
    path = relative + entry.name
    if isinstance(info := _stat(entry), str):
        unsupported.append({"path": path, "reason": info})
        return File(path, 0, 0, problem=info) if relative else None
    return File(path, info.st_size, info.st_mtime_ns)


def _is_dir(entry: os.DirEntry[str]) -> bool:
    """辿らずに見てフォルダか（``Path.walk`` と同じ分け方。調べられなければファイルとして扱う）。"""
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _walk(root: Path) -> tuple[list[tuple[str, list[File]]], list[File], list[dict]]:
    """``(フォルダと直下のファイル, 直置きのファイル, 扱えないもの)``。中身は読まない（バイト数と更新日時だけ）。
    開けなかったファイルは、フォルダの中なら理由を持つ ``File`` として入れ、直下なら扱えないものにだけ入れる。

    ``os.scandir`` のエントリの情報でリンクを判定し、バイト数と更新日時を取る。1 件ずつ名前から問い合わせ直すと、
    同期フォルダ（Box Drive など）では件数に比例して遅くなるため（Issue #210）。深さ優先・名前順に辿る。
    """
    folders: list[tuple[str, list[File]]] = []
    loose: list[File] = []
    unsupported: list[dict] = []
    pending = [""]
    while pending:
        relative = pending.pop()
        try:
            with os.scandir(root / relative) as stream:
                entries = sorted(stream, key=lambda entry: entry.name)
        except OSError:
            unsupported.append({"path": relative or "./", "reason": "unreadable"})
            continue
        subfolders, names = [], []
        for entry in entries:
            (subfolders if _is_dir(entry) else names).append(entry)
        kept = []
        for entry in subfolders:  # 降りないフォルダを先に、次にファイル（変更前の ``Path.walk`` の順）
            if entry.name.startswith("."):
                continue
            if reason := _refused(entry):
                unsupported.append({"path": f"{relative}{entry.name}/", "reason": reason})
            else:
                kept.append(f"{relative}{entry.name}/")
        files = [file for entry in names if (file := _file(entry, relative, unsupported)) is not None]
        pending += reversed(kept)
        if not relative:
            loose = files
        elif files:
            folders.append((relative, files))
    return folders, loose, unsupported


def read_cache(project: Path, log: RunLog | None) -> dict[str, dict]:
    try:
        document = records.read_document(project, DOBERMAN_RELDIR, CACHE_NAME)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        if log is not None:
            log.event_sync("data_hash_cache_unreadable", stage="patrol", level="warning", reason=type(exc).__name__)
        return {}
    if document is None or document.get("format") != 1 or not isinstance(document.get("units"), dict):
        return {}
    return {
        path: entry
        for path, entry in document["units"].items()
        if isinstance(entry, dict)
        and isinstance(entry.get("stamp"), str)
        and isinstance(entry.get("sha256"), str)
        and data_tag.is_sha(entry["sha256"])
    }


def write_cache(project: Path, cache: dict, before: dict, log: RunLog) -> None:
    if cache == before:
        return
    try:
        records.publish_document(project, DOBERMAN_RELDIR, CACHE_NAME, {"format": 1, "units": cache})
    except (OSError, SessionLockError, records.JournalError) as exc:
        log.event_sync("data_hash_cache_write_failed", stage="patrol", level="warning", reason=type(exc).__name__)


def _cached(file: File, cache: dict[str, dict]) -> File:
    entry = cache.get(file.path)
    return replace(file, digest=entry["sha256"]) if entry and entry["stamp"] == file.stamp else file


def scan(project: Path, log: RunLog | None = None) -> Scan:
    """フォルダと ``TAG.md`` のバイト列を集める。**データの中身を読まない**（LLM も使わない）。``sniff`` からも呼べる。

    ``log`` があれば扱えないもの・消えたものを残す。
    """
    from doggies.commands.doberman.tags import read_file

    root = project / DATA_RELDIR
    walked, loose, unsupported = _walk(root) if root.is_dir() else ([], [], [])
    complete = not any(item["path"].endswith("/") for item in unsupported)
    cache = read_cache(project, log)
    folders = []
    for path, files in walked:
        data, problem = read_file(root / path / TAG_NAME)
        cached = tuple(_cached(file, cache) for file in files)
        folders.append(Folder(path, cached, data, problem))
    loose = [_cached(file, cache) for file in loose]
    unsupported += [{"path": folder.path, "reason": folder.problem} for folder in folders if folder.problem]
    present = {file.path for folder in folders for file in folder.files} | {file.path for file in loose}
    gone = sorted(path for path in cache if path not in present)
    if log is not None:
        for item in unsupported:
            log.event_sync(
                "data_tag_unsupported", stage="patrol", level="warning", file=item["path"], reason=item["reason"]
            )
        if gone:
            log.event_sync("data_tag_gone", stage="patrol", files=gone)
    return Scan(sorted(folders, key=lambda f: f.path), loose, unsupported, gone, cache, complete)


def hash_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def restamp(project: Path, file: File) -> str | None:
    """今のバイト数と更新日時の印。読めなければ None。"""
    try:
        info = (project / DATA_RELDIR / file.path).stat()
    except OSError:
        return None
    return replace(file, size=info.st_size, mtime=info.st_mtime_ns).stamp


#: 読めなかった物の印（``tagging.mark_tried`` の kind）。LLM に聞いた印 ``data_tag`` と分け、聞いた後に印だけが
#: 変わったファイルも読み直す（#3609）。
EXAMINE = "data_examine"
#: 1 回の実行で同じファイルの中身を読む回数の上限（``tagging.read_count``、#3609）。
READ_LIMIT = 2


@dataclass
class Examiner:
    """中身を読んで内容の sha256 を決める。1 回の実行で読む量の上限と、調べた結果を持つ（#3212）。"""

    project: Path
    log: RunLog
    cache: dict[str, dict]
    examined: int = 0
    examined_bytes: int = 0
    budget: str | None = None
    unreadable: list[dict] = field(default_factory=list)

    def over(self, size: int) -> bool:
        """1 回に中身を読む量の上限に当たったか。当たったら理由を RunLog に残す。"""
        if self.budget is None:
            if self.examined >= MAX_EXAMINE_FILES:
                self.budget = "files"
            elif self.examined and self.examined_bytes + size > MAX_EXAMINE_BYTES:
                self.budget = "bytes"
            if self.budget:
                self.log.event_sync(
                    "data_tag_budget_reached",
                    stage="patrol",
                    level="warning",
                    reason=self.budget,
                    examined=self.examined,
                    examined_bytes=self.examined_bytes,
                    max_files=MAX_EXAMINE_FILES,
                    max_bytes=MAX_EXAMINE_BYTES,
                )
        return self.budget is not None

    def digest(self, file: File) -> File | None:
        """sha256 を載せたファイル。読めなければ理由（``problem`` が ``unreadable``）を載せたファイル。

        上限に当たった・同じ実行で読めなかった・``READ_LIMIT`` 回読んだ（#3609）・読む間に変わった（``data_changed``、
        次の実行に回す）なら None。
        読めなかったものは ``unreadable`` にも残す（扱えないものの一覧）。
        """
        if file.digest is not None or file.problem is not None:
            return file
        if not tagging.untried([file], EXAMINE, lambda f: f.path):
            return None  # 同じ実行で読めなかったものは読み直さない（#3489）
        if tagging.read_count(file.path) >= READ_LIMIT:
            self.log.event_sync("data_tag_examine_capped", stage="patrol", level="warning", file=file.path)
            return None
        if self.over(file.size):
            return None
        started = time.monotonic()
        try:
            digest = hash_file(self.project / DATA_RELDIR / file.path)
            problem = None if restamp(self.project, file) == file.stamp else "data_changed"
        except OSError:
            digest, problem = None, "unreadable"
        self.examined += 1
        self.examined_bytes += file.size
        self.log.event_sync(
            "data_tag_examined",
            stage="patrol",
            level="warning" if problem else "info",
            file=file.path,
            outcome=problem or "ok",
            bytes=file.size,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
        if problem:
            self.unreadable.append({"path": file.path, "reason": problem})
            tagging.mark_tried(EXAMINE, file.path)
            return replace(file, problem=problem) if problem == "unreadable" else None
        tagging.mark_read(file.path)
        self.cache[file.path] = {"stamp": file.stamp, "sha256": digest}
        return replace(file, digest=digest)

    def basis_excerpt(self, file: File) -> excerpt.Excerpt | None:
        """LLM に聞かず、根拠を決めるためだけの抜粋（以前の値から作る行、#3502）。上限に当たったら None。"""
        if self.over(file.size):
            return None
        found, fields = _excerpt(self.project, file.path, "basis")
        self.examined += 1
        self.examined_bytes += file.size
        self.log.event_sync("data_tag_excerpted", stage="patrol", **fields)
        return found


def _excerpt(project: Path, path: str, purpose: str) -> tuple[excerpt.Excerpt, dict]:
    """抜粋と、``data_tag_excerpted`` の項目。``purpose`` が ``ask``（LLM に渡す）なら画像を作り（#3560）、切れた抜粋の
    後半を全体から取る（#3597）。``basis``（根拠を決めるだけ）は先頭だけを読む。"""
    started = time.monotonic()
    ask = purpose == "ask"
    found = excerpt.excerpt(project / DATA_RELDIR / path, images=ask, whole=ask)
    return found, {
        "purpose": purpose,
        "level": "warning" if found.problem else "info",
        "file": path,
        "format": found.format,
        "outcome": found.problem or "ok",
        "basis": data_tag.basis_of(found.problem, found.truncated),
        "chars": len(found.text),
        "truncated": found.truncated,
        **{key: found.details[key] for key in excerpt.LOGGED_DETAILS if key in found.details},
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }
