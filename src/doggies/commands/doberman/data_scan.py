"""``patrol --target data`` の走査と中身の印（#3501、#3503 で ``data_tags.py`` から分けた）。

``2_Data/`` の、ファイルを直接持つフォルダ 1 つごとに ``TAG.md`` の状態を決める（``scan``）。``TAG.md`` 自身、直下の
``MAINTENANCE.md``、ドットで始まるもの、Office のロックファイル（``~$``）、``Thumbs.db``・``desktop.ini``
はデータにしない。Doberman の生成の印（``generated_by``）を先頭に持つ ``.md`` も、場所と名前によらずデータにしない
（以前の Doberman が書いた目次 ``2_Data/INDEX.md`` を、消し忘れても資料と取り違えないため、#29。判定は
``records.is_generated_file``）。データにしない理由は ``data_exclusion`` が 1 か所で決め、直置きの移動
（``data_bury``）も同じ理由を使う。生成の印で外したものは ``data_tag_generated_skipped`` に名前で残す。
リンク・ジャンクションは辿らず名前を残す。

**概要の根拠**（#3502）は抜粋の結果から機械が決める（``data_tag.basis_of``）。開けなかったファイル（``stat`` の失敗・
リンク・制御文字の名前、中身を読めなかったもの）は ``File.problem`` に理由を持つ 1 件として ``Folder.files`` に入れ、
``TAG.md`` に「開けなかった」の行として載せ、指紋には名前だけで入れる（``2_Data/`` 直下のものは載せる先が無いので、
扱えないものとして出すだけ）。

**中身を読む量を 1 回の実行で抑える。** ``scan``（``sniff``・``--dry-run``・``--limit 0`` と、host が子を起こすかの
判定が使う）は中身を読まない（例外は ``.md`` の先頭 ``records.GENERATED_HEAD_BYTES`` だけで、生成の印を
調べる、#29）。``.doggies/doberman/data-hashes.json`` に ``相対パス → (バイト数と更新日時の
印, sha256)`` を持ち、印が一致すればその sha256 を使う。1 回に中身を読む量には件数と合計バイト数の上限を置く
（``MAX_EXAMINE_FILES``・``MAX_EXAMINE_BYTES``、``Examiner``）。
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from functools import cached_property
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import excerpt, records, tagging
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import data_tag, project_fields
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.data_tag import TAG_NAME, Meta, Tag
from doggies.domain.doberman.definition import Field
from doggies.paths import is_link
from doggies.services.runlog import RunLog

DATA_RELDIR = Path("2_Data")
DOBERMAN_RELDIR = Path(".doggies") / "doberman"
LEGACY_RELDIR = DOBERMAN_RELDIR / "data-tags"
CACHE_NAME = "data-hashes.json"
MAX_EXAMINE_FILES = 500  # 1 回の実行で中身を読むファイルの数
MAX_EXAMINE_BYTES = 2 * 1024**3  # 1 回の実行で中身を読む合計バイト数
HYDRATE_GLOBS = (f"{DATA_RELDIR.as_posix()}/**/*",)
#: 整備の要るフォルダの状態。
PENDING = ("incomplete", "unexamined", "fields_missing")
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


#: 画像として渡せるようになる前に「名前だけ」で書いた行の、形式ごとの理由（#3560）。1 回だけ聞き直す。聞き直した
#: 行は画像を渡せた根拠か、渡せなかった理由（``image_unsupported`` など）に変わるので、繰り返さない。
BEFORE_IMAGES = {"pdf": "no_text_layer", "image": "unsupported_format"}


def image_retry(name: str, line: str) -> bool:
    """画像を渡す前に「名前だけ」で書いた行か（``BEFORE_IMAGES``）。"""
    reason = BEFORE_IMAGES.get(excerpt.format_of(name))
    return reason is not None and data_tag.row_basis(line) == "name_only" and data_tag.row_reason(line) == reason


@dataclass(frozen=True)
class Folder:
    path: str  # 2_Data/ からの相対パス（末尾が /）
    files: tuple[File, ...]
    tag: Tag | None  # TAG.md が無ければ None
    problem: str | None = None  # タグを書けない理由（パスが長すぎる ``path_too_long``）
    missing_fields: tuple[str, ...] = ()  # TAG.md に欠けている案件の項目（定義の順）

    @property
    def listing(self) -> str:
        return "grouped" if len(self.files) > data_tag.MAX_LISTED_FILES else "lines"

    def names_mark(self) -> str:
        return data_tag.contents_mark([(file.name, "") for file in self.files])

    def lines_mark(self, settled: bool = False) -> str | None:
        """1 件 1 行の指紋。開けなかったファイルは名前だけで入れる。まだ印の無いファイルがあれば None。

        ``settled`` は、印の無いファイルを開けなかったものとして数えた指紋（前の実行で開けなかったまま落ち着いたか）。
        """
        if not settled and any(file.digest is None and file.problem is None for file in self.files):
            return None
        marks = [(file.name, "" if file.problem else (file.digest or "")[: data_tag.MARK_CHARS]) for file in self.files]
        return data_tag.contents_mark(marks)

    @cached_property  # files と tag は変わらない（変えるときは replace で作り直す）
    def state(self) -> str:
        """``complete`` / ``incomplete``（タグが無い・古い）/ ``fields_missing`` / ``unexamined``（中身をまだ調べて
        いないファイルがある）/ ``unsupported``。"""
        if self.problem:
            return "unsupported"
        tag = self.tag if self.tag is not None and not self.tag.problem else None
        if tag is not None and tag.bare:  # 根拠の列が無い版・行（#3502）
            return "incomplete"
        if tag is not None and data_tag.squeezed(tag, [file.name for file in self.files]):  # 名前を詰めた行（#3534）
            return "incomplete"
        if tag is not None and self.listing == "grouped" and not tag.values.get("groups"):  # 束を決める前（#3503）
            return "incomplete"
        if (
            tag is not None
            and self.listing == "lines"
            and any(image_retry(n, line) for (n, _), line in tag.rows.items())
        ):
            return "incomplete"  # 画像を渡す前に名前だけで書いた行（#3560）
        current = tag.values.get("contents") if tag is not None else None
        # 本文が大きすぎて grouped に落としたフォルダは、名前の指紋を持つ（data_tag_grouped）。
        if current and current == self.names_mark():
            return "fields_missing" if self.missing_fields else "complete"
        if self.listing == "lines" and self.lines_mark() is None:
            if current and current == self.lines_mark(settled=True):  # 開けないまま落ち着いた（_retry が読み直す）
                return "fields_missing" if self.missing_fields else "complete"
            return "unexamined"
        if not current or current != (self.names_mark() if self.listing == "grouped" else self.lines_mark()):
            return "incomplete"
        return "fields_missing" if self.missing_fields else "complete"


@dataclass(frozen=True)
class Scan:
    folders: list[Folder]  # 整備する順（名前の日付の新しい順、同じならパス順）
    loose: list[File]  # 2_Data/ 直下のファイル
    unsupported: list[dict]  # {"path", "reason"}
    gone: list[str]  # 前に調べたが今は無いパス
    cache: dict[str, dict]  # 相対パス → {"stamp", "sha256"}（読んだときのまま）

    def count(self, state: str) -> int:
        return sum(folder.state == state for folder in self.folders)

    @property
    def unexamined(self) -> int:
        """中身をまだ調べていないファイルの数（整備の要る 1 件 1 行のフォルダの中と、直置き）。"""
        inside = sum(
            1
            for folder in self.folders
            if folder.listing == "lines" and folder.state in PENDING
            for file in folder.files
            if file.digest is None and file.problem is None
        )
        return inside + len(self.loose)


def _skip_reason(name: str, top: bool) -> str | None:
    """名前だけで決まる、データにしない理由。直下の ``MAINTENANCE.md`` は ``maintenance_file``、ドット・``~$`` で
    始まるもの・``Thumbs.db`` など・置き換えの一時ファイル・``TAG.md`` は ``hidden``。"""
    if top and rules.is_file_name(name):
        return "maintenance_file"
    hidden = name.startswith((".", "~$")) or name.lower() in _SKIP_NAMES or records.is_temporary(name)
    return "hidden" if hidden or name == TAG_NAME else None


def _skipped(name: str, top: bool) -> bool:
    """データにしない名前か（中身を開かない入力の印 ``patrol_sources`` も使う）。"""
    return _skip_reason(name, top) is not None


def data_exclusion(path: Path, *, top: bool) -> str | None:
    """データにしない理由の名前（``2_Data/`` を歩く側と直置きの移動の側が共有する、#29）。データなら ``None``。

    名前で決まる ``maintenance_file``・``hidden`` に、Doberman の生成の印を先頭に持つ ``.md`` の ``generated``
    （以前の目次 ``INDEX.md`` など）を足す。リンク・フォルダ・開けないものは呼び出し側が扱う。
    """
    return _skip_reason(path.name, top) or ("generated" if records.is_generated_file(path) else None)


def _refused(path: Path) -> str | None:
    """辿らない理由（名前に制御文字・リンク）。"""
    if _CONTROL.search(path.name):
        return "invalid_name"
    return "link" if is_link(path) else None


def _stat(path: Path) -> os.stat_result | str:
    """``stat`` の結果か、開けなかった理由の名前（名前に制御文字・リンク・``stat`` の失敗）。"""
    try:
        return _refused(path) or path.stat()
    except OSError:
        return "unreadable"


def _files(
    directory: Path, relative: str, names: list[str], unsupported: list[dict], generated: list[str]
) -> list[File]:
    """1 つのフォルダの直下のファイル（``data_exclusion`` で外すものを除く）。開けなかったもの・生成の印があるものは
    ``unsupported``・``generated`` に足す。"""
    files: list[File] = []
    for name in names:
        if reason := data_exclusion(directory / name, top=not relative):
            if reason == "generated":
                generated.append(relative + name)  # 以前の Doberman が書いた目次など（#29）
            continue
        if isinstance(info := _stat(directory / name), str):
            unsupported.append({"path": relative + name, "reason": info})
            if relative:
                files.append(File(relative + name, 0, 0, problem=info))
            continue
        files.append(File(relative + name, info.st_size, info.st_mtime_ns))
    return files


def _walk(root: Path) -> tuple[list[tuple[str, list[File]]], list[File], list[dict], list[str]]:
    """``(フォルダと直下のファイル, 直置きのファイル, 扱えないもの, 生成の印があるもの)``。中身は読まない（バイト数と
    更新日時だけ。``.md`` は生成の印を調べるために先頭だけ読む、#29）。
    開けなかったファイルは、フォルダの中なら理由を持つ ``File`` として入れ、直下なら扱えないものにだけ入れる。"""
    folders: list[tuple[str, list[File]]] = []
    loose: list[File] = []
    unsupported: list[dict] = []
    generated: list[str] = []

    def failed(error: OSError) -> None:
        path = Path(str(error.filename or root))
        name = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        unsupported.append({"path": f"{name}/", "reason": "unreadable"})

    for directory, subfolders, names in root.walk(on_error=failed):
        relative = "" if directory == root else f"{directory.relative_to(root).as_posix()}/"
        kept = []
        for name in sorted(name for name in subfolders if not name.startswith(".")):
            if reason := _refused(directory / name):
                unsupported.append({"path": f"{relative}{name}/", "reason": reason})
            else:
                kept.append(name)
        subfolders[:] = kept
        files = _files(directory, relative, sorted(names), unsupported, generated)
        if not relative:
            loose = files
        elif files:
            folders.append((relative, files))
    return folders, loose, unsupported, generated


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


def _read_tag(directory: Path) -> Tag | None:
    try:
        data = (directory / TAG_NAME).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return Tag("tag_unreadable", {}, {})
    return data_tag.read_tag(data)


def read_legacy(project: Path, digests: set[str]) -> dict[str, Meta]:
    """以前のメタデータ（内容の sha256 → 読めたもの）。無い・読めないものは載せない（材料に使うだけ）。"""
    found: dict[str, Meta] = {}
    if not digests or not (project / LEGACY_RELDIR).is_dir():
        return found
    try:
        with pinned_directory(project, LEGACY_RELDIR) as (directory, dir_fd):
            present = set(os.listdir(directory))
            for digest in sorted(digests):
                if f"{digest}.md" not in present:
                    continue
                try:
                    with os.fdopen(records._open_file(directory, dir_fd, f"{digest}.md", os.O_RDONLY), "rb") as s:
                        meta = data_tag.read_meta(s.read(), digest)
                except (OSError, records.JournalError):
                    continue
                if meta.problem is None:
                    found[digest] = meta
    except (OSError, SessionLockError, records.JournalError):
        return {}
    return found


def _ordered(folders: list[Folder]) -> list[Folder]:
    return sorted(sorted(folders, key=lambda f: f.path), key=lambda f: data_tag.name_date(f.path), reverse=True)


def _cached(file: File, cache: dict[str, dict]) -> File:
    entry = cache.get(file.path)
    return replace(file, digest=entry["sha256"]) if entry and entry["stamp"] == file.stamp else file


def scan(project: Path, log: RunLog | None = None, fields: tuple[Field, ...] = ()) -> Scan:
    """フォルダとタグの状態を決める。**中身を読まない**（LLM も使わない）。``doberman sniff`` からも呼べる。

    ``log`` があれば扱えないもの・消えたものを残す。``fields`` は案件の整備定義の項目。
    """
    root = project / DATA_RELDIR
    walked, loose, unsupported, generated = _walk(root) if root.is_dir() else ([], [], [], [])
    cache = read_cache(project, log)
    folders = []
    for path, files in walked:
        tag = _read_tag(root / path)
        missing = project_fields.missing(tag.values, fields) if tag is not None and not tag.problem else ()
        problem = None if records.fits(root / path, TAG_NAME) else records.PATH_TOO_LONG
        cached = tuple(_cached(file, cache) for file in files)
        folders.append(Folder(path, cached, tag, problem, missing if fields else ()))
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
        if generated:
            log.event_sync("data_tag_generated_skipped", stage="patrol", files=generated)
    return Scan(_ordered(folders), loose, unsupported, gone, cache)


def counts(found: Scan) -> dict:
    """未整備の件数。``incomplete``・``fields_missing``・``complete`` はフォルダ、``unexamined`` はファイルの数。"""
    return {
        "folders": len(found.folders),
        "complete": found.count("complete"),
        "incomplete": found.count("incomplete"),
        "fields_missing": found.count("fields_missing"),
        "unexamined": found.unexamined,
        "gone": len(found.gone),
        "unsupported": len(found.unsupported),
    }


def basis_counts(found: Scan) -> dict[str, int]:
    """全 ``TAG.md`` の概要の根拠ごとの件数（``basis_<根拠の名前>``、#3502）。format 1 のタグは数えない。"""
    totals = dict.fromkeys(data_tag.BASIS, 0)
    for folder in found.folders:
        tag = folder.tag
        if folder.problem or tag is None or tag.problem or tag.values["format"] != data_tag.FORMAT:
            continue
        for key, count in tag.values["basis"].items():
            totals[key] += count
    return {f"basis_{key}": count for key, count in totals.items()}


def _pending_count(numbers: dict) -> int:
    return numbers["incomplete"] + numbers["fields_missing"] + numbers["unexamined"]


def needs_llm(project: Path, limit: int, fields: tuple[Field, ...] = (), *, loose: bool = True) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。中身は読まない。``loose`` は直置きのファイルも数えるか。"""
    if limit <= 0 or not (project / DATA_RELDIR).is_dir():
        return False
    found = scan(project, fields=fields)
    # stellar:debt(perf) 移せない（パスが長すぎる）直置きだけでも子を起こす。upgrade: data_bury の判定をここで使う
    if loose and found.loose:
        return True
    return any(folder.state in PENDING for folder in found.folders)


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
