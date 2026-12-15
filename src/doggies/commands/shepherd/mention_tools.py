"""メンションに答える LLM に渡す、案件を読むだけの道具（#177）。

**LLM は誘導される前提で作る。** スレッドや案件の資料に紛れた指示に従っても書けず、見せない場所を読めないように、
書く操作を持たない 3 つの道具だけを、Claude には同じプロセスの中で、Codex には stdio で渡す（:data:`TOOL_NAMES`）。
Codex では stage の「読むだけ」の宣言が効かないので、シェルは渡す側（``mention_answer``）が外す。

- **読める場所**は :data:`_FOLDERS` の下だけ。``.`` で始まる名前、リンク、ハードリンクは読まない
- **見せないファイル**は :func:`_withheld`。関係者の評価が入りうる。答えはチャンネルの全員が読む
- 名前は、フォルダの一覧に実際にある綴りと突き合わせて決める。大文字・小文字や末尾の ``.`` を変えた別名は通らない
- 中を読むのは文字のファイルだけ。ほかは一覧に名前が出る

読んだファイルの一覧（:attr:`ProjectReader.sources`）は、LLM の申告ではなく道具の側で取る。Codex の道具は別の
プロセスなので、控え（``receipt``。案件の外の一時ファイル）に書いて親へ渡す。控えに本文と検索の言葉は書かない。
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from doggies.commands.console_encoding import pin_utf8_streams
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.paths import is_reparse_stat
from doggies.services.llm.ports import InProcessTool

SERVER = "shepherd_project"
_INDEX = (".doggies", "index")
_FOLDERS: tuple[tuple[str, ...], ...] = (
    ("0_KeyContext",),
    ("1_Communication",),
    ("2_Data",),
    ("3_Work",),
    ("9_FinalOutput",),
    _INDEX,
)
#: 名前のどこかにこの語があれば見せない。写し（``stakeholders (1).md``・``Copy of stakeholders.md``）も隠すため。
_WITHHELD = "stakeholder"
#: ``0_KeyContext`` の下だけで見せない語。``history.md`` には ``stakeholders.md`` から移した経緯が入る。
_WITHHELD_CONTEXT = "history"
_TEXT_SUFFIXES = (".md", ".txt", ".csv", ".tsv")
#: 1 回に返す字数、一覧の件数、検索で当たる行の数と 1 行の字数。
TEXT_LIMIT = 20_000
LIST_LIMIT = 500
MATCH_LIMIT = 50
LINE_LIMIT = 300
#: 1 件の答えで呼べる回数。
CALL_LIMIT = 40
#: 検索 1 回で読む字数の合計。超えたら ``truncated`` で返す。
SEARCH_CHARS = 20_000_000
#: 1 ファイルから読むバイト数の上限。
_FILE_BYTES = 4 * 1024 * 1024

_FOLDER_HINT = "・".join("/".join(parts) for parts in _FOLDERS)
_TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "list_files": (
        f"フォルダの中のファイルを、下の階層まで一覧にする。見られるのは {_FOLDER_HINT} の下だけ。",
        {
            "type": "object",
            "properties": {"folder": {"type": "string"}},
            "required": ["folder"],
            "additionalProperties": False,
        },
    ),
    "read_file": (
        f"文字のファイル（{'・'.join(_TEXT_SUFFIXES)}）を、案件からの相対パスで読む。"
        "長ければ next_offset を offset に渡して続きを読む。",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "offset": {"type": "integer", "minimum": 0}},
            "required": ["path"],
            "additionalProperties": False,
        },
    ),
    "search": (
        "文字のファイルから、言葉をそのまま含む行を探す（大文字・小文字は区別しない）。folder を省くと全部を探す。",
        {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1}, "folder": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    ),
}
TOOL_NAMES: tuple[str, ...] = tuple(_TOOLS)


class _Refused(Exception):
    """読ませない理由の名前。LLM と控えに出す。"""


def _same_name(name: str) -> str:
    """macOS は濁点を分けた綴りで返すことがあるので、そこだけをそろえる。"""
    return unicodedata.normalize("NFC", name)


def _withheld(root: str, name: str) -> bool:
    plain = unicodedata.normalize("NFKC", name).casefold()
    return name.startswith(".") or _WITHHELD in plain or (root == "0_KeyContext" and _WITHHELD_CONTEXT in plain)


def _parts(path: str) -> tuple[str, ...]:
    """案件からの相対パスを、許した場所の下のものだけ分ける。"""
    if "\\" in path or "\x00" in path or path.startswith("/"):
        raise _Refused("not_allowed")
    parts = PurePosixPath(path).parts
    root = next((folder for folder in _FOLDERS if parts[: len(folder)] == folder), None)
    if root is None or any(_withheld(parts[0], part) for part in parts[len(root) :]):
        raise _Refused("not_allowed")
    return parts


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise _Refused("not_text")


class ProjectReader:
    """1 件の答えのための読み手。``sources`` は中身を渡したファイル（渡した順、重複なし）。"""

    def __init__(self, project: Path, receipt: Path | None = None) -> None:
        self._project = project.resolve()
        self._receipt = receipt
        self.sources: list[str] = []
        self.count = 0
        self.refused: Counter[str] = Counter()

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.count += 1
        given: list[str] = []
        try:
            if self.count > CALL_LIMIT:
                raise _Refused("call_limit")
            result = {"ok": True, **self._run(name, args, given)}
        except (_Refused, SessionLockError, OSError) as exc:
            reason = str(exc) if isinstance(exc, _Refused) else _os_reason(exc)
            self.refused[reason] += 1
            result = {"ok": False, "reason": reason}
        self.sources += [path for path in dict.fromkeys(given) if path not in self.sources]
        if self._receipt is not None:
            line = {
                "tool": name,
                "reason": result.get("reason"),
                "unreadable": result.get("unreadable", 0),
                "sources": given,
            }
            with self._receipt.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(line) + "\n")
        return result

    def _run(self, name: str, args: dict[str, Any], given: list[str]) -> dict[str, Any]:
        match name, args:
            case "list_files", {"folder": str(folder), **rest} if not rest:
                return self._list(_parts(folder))
            case "read_file", {"path": str(path), **rest} if not set(rest) - {"offset"}:
                offset = rest.get("offset", 0)
                if type(offset) is int and offset >= 0:
                    return self._read(_parts(path), offset, given)
            case "search", {"query": str(query), **rest} if query.strip() and not set(rest) - {"folder"}:
                folder = rest.get("folder")
                if folder is None or isinstance(folder, str):
                    return self._search(query.strip(), [_parts(folder)] if folder is not None else _FOLDERS, given)
        raise _Refused("invalid_params")

    def _list(self, folder: tuple[str, ...]) -> dict[str, Any]:
        files: list[str] = []
        closed: list[str] = []
        for parts in self._walk(folder, closed):
            if len(files) == LIST_LIMIT:
                return {"files": files, "truncated": True, "unreadable": len(closed)}
            files.append(_same_name("/".join(parts)))
        return {"files": files, "truncated": False, "unreadable": len(closed)}

    def _read(self, parts: tuple[str, ...], offset: int, given: list[str]) -> dict[str, Any]:
        if not parts[-1].lower().endswith(_TEXT_SUFFIXES):
            raise _Refused("not_text")
        text, cut = self._text(self._actual(parts))
        given.append(_same_name("/".join(parts)))
        end = offset + TEXT_LIMIT
        return {
            "path": given[0],
            "text": text[offset:end],
            "next_offset": end if end < len(text) else None,
            "truncated": cut,
        }

    def _search(self, query: str, folders: Any, given: list[str]) -> dict[str, Any]:
        wanted = _same_name(query).casefold()
        left = SEARCH_CHARS
        matches: list[dict[str, Any]] = []
        unreadable: list[str] = []
        for folder in folders:
            for parts in self._walk(folder, unreadable, missing_ok=len(folders) > 1):
                if not parts[-1].lower().endswith(_TEXT_SUFFIXES):
                    continue
                if left <= 0:
                    return {"matches": matches, "truncated": True, "unreadable": len(unreadable)}
                try:
                    text, _cut = self._text(parts)
                except (_Refused, SessionLockError, OSError):
                    unreadable.append(parts[-1])
                    continue
                left -= len(text)
                path = _same_name("/".join(parts))
                for number, line in enumerate(text.splitlines(), start=1):
                    if wanted not in _same_name(line).casefold():
                        continue
                    if len(matches) == MATCH_LIMIT:
                        return {"matches": matches, "truncated": True, "unreadable": len(unreadable)}
                    matches.append({"path": path, "line": number, "text": line.strip()[:LINE_LIMIT]})
                    given.append(path)
        return {"matches": matches, "truncated": False, "unreadable": len(unreadable)}

    def _walk(
        self, folder: tuple[str, ...], closed: list[str], *, missing_ok: bool = False
    ) -> Iterator[tuple[str, ...]]:
        """``folder`` の下のファイルを、実際の綴りで名前の順に返す。隠す名前とリンクには入らない。

        開けない下のフォルダ（権限が無い、末尾が ``.`` など）は飛ばし、``closed`` に足す。``missing_ok`` なら、
        ``folder`` が開けないときも同じに扱い、無いときは黙って飛ばす。
        """
        try:
            actual = self._actual(folder)
            entries = self._entries(actual)
        except (FileNotFoundError, _Refused):
            if missing_ok:
                return
            raise
        except (SessionLockError, OSError):
            if missing_ok:
                closed.append(folder[-1])
                return
            raise
        yield from self._below(actual, entries, closed)

    def _entries(self, folder: tuple[str, ...]) -> list[tuple[str, os.stat_result]]:
        with pinned_directory(self._project, Path(*folder)) as (directory, _fd):
            with os.scandir(directory) as found:
                shown = [entry for entry in found if not _withheld(folder[0], entry.name)]
                return sorted((entry.name, entry.stat(follow_symlinks=False)) for entry in shown)

    def _below(
        self, folder: tuple[str, ...], entries: list[tuple[str, os.stat_result]], closed: list[str]
    ) -> Iterator[tuple[str, ...]]:
        for name, info in entries:
            if is_reparse_stat(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                try:
                    inside = self._entries((*folder, name))
                except (SessionLockError, OSError):
                    closed.append(name)
                    continue
                yield from self._below((*folder, name), inside, closed)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink <= 1:  # Windows の一覧は 0 を返す
                yield (*folder, name)

    def _actual(self, parts: tuple[str, ...]) -> tuple[str, ...]:
        """フォルダの一覧にある綴り。無ければ（大文字違いなどの別名も）``not_found``。"""
        actual: tuple[str, ...] = ()
        for part in parts:
            with pinned_directory(self._project, Path(*actual)) as (directory, _fd):
                names = os.listdir(directory)
            found = part if part in names else next((n for n in names if _same_name(n) == _same_name(part)), None)
            if found is None:
                raise _Refused("not_found")
            actual = (*actual, found)
        return actual

    def _text(self, parts: tuple[str, ...]) -> tuple[str, bool]:
        """ファイルの文字と、上限で切ったか。``parts`` は実際の綴り（:meth:`_actual` か :meth:`_walk` の値）。"""
        *folder, name = parts
        with pinned_directory(self._project, Path(*folder)) as (directory, dir_fd):
            if os.name == "nt":
                if is_reparse_stat((directory / name).lstat()):
                    raise _Refused("link")
                stream = (directory / name).open("rb")
            else:
                stream = os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd), "rb")
            with stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise _Refused("link")
                data = stream.read(_FILE_BYTES + 1)
        if len(data) <= _FILE_BYTES:
            return _decode(data), False
        # 途中で切った文字は読めないので、切れ目の 1 行を落とす
        return _decode(data[: data.rfind(b"\n", 0, _FILE_BYTES) + 1]), True


def _os_reason(exc: Exception) -> str:
    return "not_found" if isinstance(exc, FileNotFoundError) else type(exc).__name__


@dataclass(frozen=True)
class Calls:
    """道具の呼び出しのまとめ。``refused`` は断った理由ごとの数、``unreadable`` は開けずに飛ばした延べ数。"""

    sources: list[str] = field(default_factory=list)
    count: int = 0
    refused: dict[str, int] = field(default_factory=dict)
    unreadable: int = 0


def read_receipt(receipt: Path) -> Calls:
    """Codex の道具が残した控え。1 回も呼ばれなければ空。書きかけで止まった行は数えない（答えは捨てない）。"""
    try:
        text = receipt.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return Calls()
    rows = [row for line in text.splitlines() if isinstance(row := _receipt_row(line), dict)]
    sources = list(dict.fromkeys(path for row in rows for path in row["sources"]))
    refused = dict(Counter(row["reason"] for row in rows if row["reason"]))
    return Calls(sources, len(rows), refused, sum(row["unreadable"] for row in rows))


def _receipt_row(line: str) -> dict[str, Any] | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    shaped = isinstance(row, dict) and isinstance(row.get("sources"), list) and isinstance(row.get("unreadable"), int)
    return row if shaped and "reason" in row else None


def build_tools(reader: ProjectReader) -> list[InProcessTool]:
    """Claude に渡す形。別のスレッドで動かし、読むのに時間がかかっても呼ぶ側の時間切れが効くようにする。"""
    one_at_a_time = threading.Lock()

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        with one_at_a_time:
            return reader.call(name, args)

    def handler(name: str) -> Any:
        async def run(args: dict[str, Any]) -> dict[str, Any]:
            result = await asyncio.to_thread(call, name, args)
            return {"content": [{"type": "text", "text": _encoded(result)}], "is_error": not result["ok"]}

        return run

    return [
        InProcessTool(SERVER, name, description, schema, handler(name))
        for name, (description, schema) in _TOOLS.items()
    ]


def codex_config(project: Path, receipt: Path) -> dict[str, Any]:
    """Codex に渡す形。``required`` なので、道具が動かなければ会話が始まらない。

    ``-I`` は、作業フォルダ（案件）に置かれた同じ名前の Python ファイルを読み込ませないため。
    """
    launch = (
        ["tool", "shepherd-project-mcp"]
        if getattr(sys, "frozen", False)
        else ["-I", "-m", "doggies.commands.shepherd.mention_tools"]
    )
    return {
        "mcp_servers": {
            SERVER: {
                "command": sys.executable,
                "args": [*launch, str(receipt)],
                "cwd": str(project.resolve()),
                "enabled_tools": list(TOOL_NAMES),
                "required": True,
            }
        }
    }


def _encoded(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)


def _dispatch(message: dict[str, Any], reader: ProjectReader) -> dict[str, Any] | None:
    request_id, method = message.get("id"), message.get("method")
    if request_id is None:
        return None
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER, "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": name,
                    "description": description,
                    "inputSchema": schema,
                    "annotations": {"readOnlyHint": True},
                }
                for name, (description, schema) in _TOOLS.items()
            ]
        }
    elif method == "tools/call":
        params = message.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        args = params.get("arguments") if isinstance(params, dict) else None
        if name not in _TOOLS or not isinstance(args, dict):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        called = reader.call(str(name), args)
        result = {"content": [{"type": "text", "text": _encoded(called)}], "isError": not called["ok"]}
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method_not_found"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main(receipt: str) -> None:
    pin_utf8_streams(sys.stdin, sys.stdout)
    reader = ProjectReader(Path.cwd(), Path(receipt))
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and (response := _dispatch(message, reader)) is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
