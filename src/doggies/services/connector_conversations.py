"""能力「会話の取り込み」（``conversations``）の窓口（#151）。

呼び手は connector の部品（設定の解決・起動）を知らず、:func:`fetch_conversations` だけを呼ぶ（``meeting_session`` の
``connector_meeting_session`` と同じ並び）。1 回で「前回取った時点から今までに増えた物」を全部取り、案件の中に置く。
取った物をどう使うかは、読む側が決める。

**しおり**（``cursor``）: どこまで取ったかを表す文字列。決めるのは connector で、本体は解釈せず、案件ごと・connector
ごとに ``<project>/.doggies/connector/<name>/fetch.json`` に預かって次の呼び出しで渡す。更新するのは、結果が検査を
通って置けた後だけ。失敗したら進めず、次は同じところから取り直す（取りこぼすより、二重に取るほうに倒す）。

**宛先が変わったら初回に戻す**: しおりと一緒に、宛先の照合値（秘密でない設定の値と org の sha256）を置く。秘密の設定は
照合に入れない（案件フォルダは檻の中と同期先から読めるので、秘密から作った値を置かない）。token だけを入れ替えたときは
続きから取る。利用者の ID（``user_id``。#177）も宛先ではないので入れない。通知の ``connection_identity`` は
プロセスごとの乱数を鍵にしていて、次の起動では比べられない。

**結果**: connector は案件の外の一時フォルダ（``out_dir``）の ``threads.jsonl`` に、1 行 1 スレッドで書く。形は
``core/schema/connector_thread.schema.json``。検査を通ったものだけを
``<project>/.doggies/connector/<name>/fetched/<時刻>/threads.jsonl`` に置く。取り込んだ回ごとに分かれ、同じスレッドが
複数の回に入りうる。読む側は :func:`read_fetched` で、スレッドごとに一番新しい回の中身を受け取る（#161）。
一時フォルダは終わるたびに消す。途中で強制終了されると（Desktop の停止）会話の本文ごと残るので、次の取り込みの始めに
消す（:func:`remove_leftovers`。#164）。

しおり・検査・置き方の部品は、メンションの受け取り（``connector_mentions``。#177）と共用する。

記録は ``connector_fetch``（始める前の判定）と ``connector_call``（呼び出しの結果。件数・範囲・しおりを更新したか）。
メッセージの本文・表示名・しおりの中身は残さない。
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.services.connector_runtime import ConnectorCallError, invoke, is_cursor
from doggies.services.connector_settings import STATUS_MISSING, USER_ID, Resolution, declared_settings, resolve
from doggies.services.connector_store import CONVERSATIONS, ConnectorEntry, ConnectorError
from doggies.services.project_registry import org_id_for
from doggies.services.runlog import current_runlog

THREADS_NAME = "threads.jsonl"
STATE_NAME = "fetch.json"
#: 1 回の結果の上限。検査のためにまとめて読むので、暴走した connector で memory を使い切らないようにする。
MAX_THREADS_BYTES = 64 << 20
OUT_DIR_PREFIX = "doggies-connector-fetch-"
#: これより古い一時フォルダは、強制終了で残った物とみなす。``fetch`` の期限（300 秒）より長くして、別のプロセスが
#: 取り込んでいる最中の物を消さない。端末のスリープで誤って消しても、その取り込みが失敗し、次に取り直すだけで済む。
LEFTOVER_AFTER_S = 600


@dataclass(frozen=True)
class Fetched:
    """1 回の取り込みの結果。``path`` は置いた ``threads.jsonl``（増えた物が無ければ ``None``）。

    ``start`` はどこから取ったか（:func:`read_cursor` の判定）。初回に戻したときは、間の会話が
    抜けうるので、呼び手が知らせる。
    """

    threads: int
    messages: int
    range: dict[str, str]
    path: Path | None
    start: str


@dataclass(frozen=True)
class FetchedThreads:
    """案件に取り込んである会話の全部（:func:`read_fetched`）。

    ``threads`` は ``(connector の名前, スレッド)``。スレッドの形は ``connector_thread.schema.json``。``newest`` は
    ``<connector の名前>/<スレッド>`` ごとの、中身を採った回の名前（新旧は :func:`run_order` で比べる）。``runs`` は
    読めた回の数、``skipped`` は読めずに飛ばした回（``connector``・``run``・``reason``。値は入れない。フォルダごと
    開けなければ ``run`` は空）。
    """

    threads: list[tuple[str, dict[str, Any]]]
    newest: dict[str, str]
    runs: int
    skipped: list[dict[str, str]]


def checked_dir(project: Path, name: str, *parts: str) -> Path:
    """``<project>/.doggies/connector/<name>/<parts>``。途中がリンクなら案件の外へ書きうるので ``unsafe_path``。"""
    # stellar:debt(scope) 検査と書き込みの間の差し替えは防がない。upgrade: commands の pinned_directory を services へ
    current = project
    for part in (paths.DOGGIES_DIR.name, "connector", name, *parts):
        current = current / part
        if paths.is_link(current):
            raise ConnectorError("unsafe_path", f"{current} がリンクなので、取り込みません")
    return current


def connection_of(project: Path, entry: ConnectorEntry, resolution: Resolution) -> str:
    """宛先の照合値。秘密の設定と利用者の ID は入れない（module docstring）。"""
    values = {
        s.key: resolution.values[s.key]
        for s in declared_settings(entry)
        if s.key in resolution.values and not s.secret and s.key != USER_ID
    }
    message = json.dumps([entry.name, org_id_for(project) or "", sorted(values.items())])
    return hashlib.sha256(message.encode("utf-8")).hexdigest()


def read_cursor(state: Path, connection: str) -> tuple[str | None, str]:
    """``(しおり, 判定)``。判定は ``first`` / ``continued`` / ``connection_changed`` / ``unreadable``。"""
    if paths.is_link(state):
        return None, "unreadable"
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "first"
    except (OSError, ValueError, RecursionError):
        return None, "unreadable"
    cursor = data.get("cursor") if isinstance(data, dict) else None
    if not is_cursor(cursor):
        return None, "unreadable"
    return (cursor, "continued") if data.get("connection") == connection else (None, "connection_changed")


def write_file(path: Path, content: bytes) -> None:
    """隣の一時ファイル（排他で作るので、先に置かれたリンクを辿らない）に書いて置き換える。"""
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _new_fetched_dir(base: Path) -> Path:
    """``fetched/<時刻>``。同じ秒に重なったら通し番号を付ける。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (base / "fetched").mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        target = base / "fetched" / (stamp if number == 1 else f"{stamp}-{number}")
        try:
            target.mkdir()
            return target
        except FileExistsError:
            number += 1


@functools.lru_cache(maxsize=1)
def _validator() -> Any:
    import jsonschema

    from doggies.assets import SCHEMA_DIR

    schema = json.loads((SCHEMA_DIR / "connector_thread.schema.json").read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker(["date"]))


def invalid_result(message: str) -> ConnectorCallError:
    return ConnectorCallError("invalid_response", message)


def _check_threads(out_dir: Path, threads: int, messages: int) -> bytes:
    """``threads.jsonl`` を検査して中身を返す。理由に値（本文・名前）は入れず、行と場所だけを書く。"""
    content = read_result(out_dir, THREADS_NAME)
    rows = _parse_threads(content)
    found = sum(len(row["messages"]) for row in rows)
    if (len(rows), found) != (threads, messages):
        raise invalid_result(
            f"件数が合いません（応答: {threads} スレッド・{messages} 件、実際: {len(rows)} スレッド・{found} 件）"
        )
    return content


def _read_threads(source: Path) -> bytes:
    if source.stat().st_size > MAX_THREADS_BYTES:
        raise ConnectorCallError("response_too_large", f"{source.name} が {MAX_THREADS_BYTES} バイトを超えました")
    return source.read_bytes()


def read_result(out_dir: Path, name: str) -> bytes:
    """connector が ``out_dir`` に書いた ``name`` の中身（無ければ空）。"""
    source = out_dir / name
    if paths.is_link(source) or (source.exists() and not source.is_file()):
        raise invalid_result(f"{name} がファイルではありません")
    return _read_threads(source) if source.exists() else b""


def thread_error(row: Any) -> str | None:
    """スレッドの形の不備（場所と規則の名前だけ。値は入れない）。適合なら ``None``。"""
    return schema_error(_validator(), row)


def schema_error(validator: Any, row: Any) -> str | None:
    error = next(iter(validator.iter_errors(row)), None)
    return f"{error.json_path}: {error.validator}" if error is not None else None


def _parse_threads(content: bytes) -> list[dict[str, Any]]:
    """``threads.jsonl`` の中身を検査して、1 行 1 スレッドで返す。"""
    return parse_rows(content, THREADS_NAME, thread_error, key="thread")


def parse_rows(content: bytes, name: str, error_of: Callable[[Any], str | None], *, key: str) -> list[dict[str, Any]]:
    """JSONL の中身を 1 行ずつ ``error_of`` で検査して返す。``key`` の値は行の間で重ならないこと。"""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    # 本文に U+2028 などが入りうるので、改行だけで分ける（splitlines は使わない）。
    for number, line in enumerate(content.removesuffix(b"\n").split(b"\n") if content else [], start=1):
        try:
            row = json.loads(line.decode("utf-8"))  # bytes のまま渡すと、BOM 付きや UTF-16 も通る
        except (ValueError, RecursionError):
            raise invalid_result(f"{name} の {number} 行目が JSON として読めません") from None
        error = error_of(row)
        if error is not None:
            raise invalid_result(f"{name} の {number} 行目の形が違います（{error}）")
        if row[key] in seen:
            raise invalid_result(f"{name} の {number} 行目の {key} が、前の行と重なっています")
        seen.add(row[key])
        rows.append(row)
    return rows


#: 取り込んだ回のフォルダの名前（:func:`_new_fetched_dir`）。同じ秒の通し番号は数として並べる。
_RUN_NAME = re.compile(r"(\d{8}-\d{6})(?:-(\d+))?")


def run_order(name: str) -> tuple[str, int]:
    """取り込んだ回の名前の新旧。大きい方が新しい。名前の形でなければ一番古い扱い。"""
    match = _RUN_NAME.fullmatch(name)
    return (match[1], int(match[2] or 1)) if match else ("", 0)


def _folders(parent: Path) -> list[Path]:
    """中のフォルダとリンク（リンクは呼び手が飛ばして記録する）。``parent`` が無ければ空、リンクなら失敗。"""
    if paths.is_link(parent):
        raise invalid_result("link")
    if not parent.exists():
        return []
    return sorted(path for path in parent.iterdir() if paths.is_link(path) or path.is_dir())


def read_fetched(project: Path) -> FetchedThreads:
    """案件に取り込んである会話を、connector とスレッドごとに一番新しい回の中身で返す（#161）。

    増えた物のあったスレッドは丸ごと取り込まれるので、新しい回の中身が前の回の中身を含む。読めない・形の違う回は
    飛ばして ``skipped`` に残す（案件のフォルダは同期先からも書けるので、置いた後も検査する）。
    """
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    newest: dict[str, str] = {}
    skipped: list[dict[str, str]] = []
    runs = 0

    def skip(connector: str, run: str, exc: OSError | ConnectorCallError) -> None:
        reason = exc.code if isinstance(exc, ConnectorCallError) else type(exc).__name__
        skipped.append({"connector": connector, "run": run, "reason": reason})

    root = project / paths.DOGGIES_DIR.name
    try:
        if paths.is_link(root):
            raise invalid_result("link")
        connectors = _folders(root / "connector")
    except (OSError, ConnectorCallError) as exc:
        skip("", "", exc)
        connectors = []
    for connector in connectors:
        try:
            if paths.is_link(connector):
                raise invalid_result("link")
            found = [run for run in _folders(connector / "fetched") if _RUN_NAME.fullmatch(run.name)]
        except (OSError, ConnectorCallError) as exc:
            skip(connector.name, "", exc)
            continue
        for run in sorted(found, key=lambda path: run_order(path.name)):
            source = run / THREADS_NAME
            try:
                if paths.is_link(run) or paths.is_link(source):
                    raise invalid_result("link")
                rows = _parse_threads(_read_threads(source))
            except (OSError, ConnectorCallError) as exc:
                skip(connector.name, run.name, exc)
                continue
            runs += 1
            latest.update({(connector.name, row["thread"]): row for row in rows})
            newest.update({f"{connector.name}/{row['thread']}": run.name for row in rows})
    return FetchedThreads([(name, row) for (name, _thread), row in latest.items()], newest, runs, skipped)


def _store(base: Path, content: bytes, state: dict[str, str]) -> Path | None:
    """結果を置いてから、しおりを更新する。しおりを書けなければ置いた物を消す（次に同じ所から取り直すため）。"""
    target = None
    try:
        base.mkdir(parents=True, exist_ok=True)
        if content:
            target = _new_fetched_dir(base)
            write_file(target / THREADS_NAME, content)
        write_file(base / STATE_NAME, json.dumps(state, indent=2).encode("ascii"))
    except OSError as exc:
        if target is not None:
            shutil.rmtree(target, ignore_errors=True)
        raise ConnectorCallError("store_failed", f"取り込んだ物を案件に置けません（{type(exc).__name__}）") from exc
    return target / THREADS_NAME if target is not None else None


def remove_leftovers() -> dict[str, int]:
    """強制終了された取り込みが残した一時フォルダを消す。消した数と、消せなかった数を返す。"""
    removed = failed = 0
    try:
        found = list(Path(tempfile.gettempdir()).glob(f"{OUT_DIR_PREFIX}*"))
    except OSError:
        return {"leftovers_removed": 0, "leftovers_failed": 1}
    for path in found:
        try:
            info = path.lstat()
            if paths.is_link(path) or not path.is_dir() or time.time() - info.st_mtime < LEFTOVER_AFTER_S:
                continue
            if os.name != "nt" and info.st_uid != os.getuid():
                continue  # 一時フォルダを共有する OS の、ほかの利用者の物
            shutil.rmtree(path)
            removed += 1
        except FileNotFoundError:
            continue  # 同時に始まった別の取り込みが先に消した
        except OSError:
            failed += 1
    return {"leftovers_removed": removed, "leftovers_failed": failed}


def _record(status: str, entry: ConnectorEntry, resolution: Resolution, **fields: Any) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "connector_fetch",
            stage="connector",
            level="info" if status == "ready" else "warn",
            connector=entry.name,
            **{**resolution.log_fields(), "status": status},
            **fields,
        )


def not_ready(entry: ConnectorEntry, resolution: Resolution) -> ConnectorError:
    """設定がそろわず、呼ばなかったときの失敗。"""
    reason = resolution.detail or ", ".join(resolution.missing + resolution.invalid) or "-"
    hint = f"。`doggies connector setup {entry.name}` で入れられます" if resolution.status == STATUS_MISSING else ""
    return ConnectorError(resolution.status, f"{entry.name} はこの project では有効ではありません（{reason}）{hint}")


def fetch_conversations(project: Path, entry: ConnectorEntry, *, dog: str) -> Fetched:
    """``entry`` の宛先から、前回の続きから今までに増えた会話を取り込む。失敗は :class:`ConnectorError`。"""
    resolution = resolve(project, entry)
    if entry.status == "installed" and not entry.provides(CONVERSATIONS):
        _record("no_capability", entry, resolution)
        raise ConnectorError(
            "no_capability",
            f"{entry.name} は会話の取り込み（能力 {CONVERSATIONS}）を提供していません。何も呼んでいません",
        )
    if not resolution.ready:
        _record(resolution.status, entry, resolution)
        raise not_ready(entry, resolution)
    try:
        base = checked_dir(project, entry.name, "fetched").parent
    except ConnectorError as exc:
        _record(exc.detail_code, entry, resolution)
        raise
    connection = connection_of(project, entry, resolution)
    cursor, cursor_state = read_cursor(base / STATE_NAME, connection)
    _record("ready", entry, resolution, cursor=cursor_state, **remove_leftovers())

    out_dir = Path(tempfile.mkdtemp(prefix=OUT_DIR_PREFIX))
    placed: list[Path | None] = []

    def accept(result: dict[str, Any]) -> dict[str, Any]:
        try:
            content = _check_threads(out_dir, result["threads"], result["messages"])
        except OSError as exc:
            raise invalid_result(f"{THREADS_NAME} を読めません（{type(exc).__name__}）") from exc
        placed.append(_store(base, content, {"connection": connection, "cursor": result["cursor"]}))
        return {**{key: result[key] for key in ("threads", "messages", "range")}, "cursor_updated": True}

    try:
        result = invoke(entry, resolution, "fetch", {"cursor": cursor, "out_dir": str(out_dir)}, dog=dog, accept=accept)
    except ConnectorCallError as exc:
        hint = "次の実行で同じところから取り直します"
        if exc.code == "invalid_cursor":
            hint = (
                f"前回の続きから取れません。{base / STATE_NAME} を消すと、次の実行で初回として取り直します"
                "（直近の分だけなので、間の会話は抜けることがあります）"
            )
        raise ConnectorError(exc.code, f"{entry.name} から会話を取り込めませんでした: {exc}。{hint}") from exc
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
    return Fetched(result["threads"], result["messages"], result["range"], placed[0], cursor_state)
