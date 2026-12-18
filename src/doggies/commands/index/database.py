"""個人索引の SQLite 操作。公開ファイルを SQLite に渡さず、上限付きのメモリ内で完結する。"""

from __future__ import annotations

import json
import sqlite3 as sql
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime

MAX_DB = 64 * 1024 * 1024
MAX_BYTES = 1024 * 1024
MAX_ROWS = 1000
SECONDS = 5

# 更新していない表の根拠は古い版のまま残せるよう、資料は版を含むキーで参照する。
_TABLES = {
    "_meta": "(owner TEXT, format INTEGER, version TEXT, updated_at TEXT, maintenance_sha256 TEXT)",
    "_catalog": "(name TEXT PRIMARY KEY, description TEXT, documentation TEXT, updated_at TEXT)",
    "_sources": "(id TEXT PRIMARY KEY, path TEXT, sha256 TEXT, object_id TEXT)",
    "_dependencies": "(name TEXT REFERENCES _catalog ON DELETE CASCADE, "
    "source_id TEXT REFERENCES _sources, PRIMARY KEY(name, source_id))",
}
_SCHEMA = {name: f"CREATE TABLE {name}{columns}" for name, columns in _TABLES.items()}


_TRACKING = "CREATE TABLE _tracking(name TEXT PRIMARY KEY REFERENCES _catalog ON DELETE CASCADE, state TEXT)"


class Refused(Exception):
    """引数はログに出せる理由の名前のみ。"""


def encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@contextmanager
def _connection(
    image: bytes | None, owner: str, *, check: bool
) -> Iterator[tuple[sql.Connection, str, dict[str, str]]]:
    """既存の版は検査してから接続・版番号・表とビューの定義を渡す。初回作成だけ空から始める。"""
    if image is not None and (len(image) < 100 or image[:16] != b"SQLite format 3\x00" or image[18:20] != b"\x01\x01"):
        raise Refused("invalid_database")
    with closing(sql.connect(":memory:", cached_statements=0)) as db:
        if image is not None:
            db.deserialize(image)
        db.setconfig(sql.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.setconfig(sql.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={MAX_DB // page_size}")
        db.setlimit(sql.SQLITE_LIMIT_LENGTH, MAX_BYTES)
        db.setlimit(sql.SQLITE_LIMIT_SQL_LENGTH, MAX_BYTES)
        db.setlimit(sql.SQLITE_LIMIT_COLUMN, 256)
        db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sql.SQLITE_LIMIT_EXPR_DEPTH, 100)
        deadline = time.monotonic() + SECONDS
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        if image is None:
            for statement in _SCHEMA.values():
                db.execute(statement)
            yield db, "missing", {}
        else:
            schema = _objects(db)
            version = _validate(db, owner, schema, check=check)
            yield db, version, schema


def _objects(db: sql.Connection) -> dict[str, str]:
    """管理表のすり替え、トリガー、仮想表を含む版を受け入れない。"""
    managed = {}
    result = {}
    for kind, name, table, ddl in db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema"):
        if name == "_tracking" and ddl == _TRACKING:
            continue  # 旧版にはなく、初回の更新時に追加する。
        if name in _SCHEMA:
            managed[name] = ddl
        elif kind == "index" and (ddl is None or not table.startswith("_")):
            continue
        elif kind == "table" and name == "sqlite_sequence":
            continue
        elif kind in ("table", "view") and not name.startswith("_") and ddl.startswith("CREATE " + kind.upper() + " "):
            result[name] = ddl
        else:
            raise Refused("invalid_schema")
    if managed != _SCHEMA:
        raise Refused("invalid_schema")
    return result


def _validate(db: sql.Connection, owner: str, names: dict[str, str], *, check: bool) -> str:
    meta = db.execute("SELECT owner,format,version FROM _meta").fetchmany(2)
    if len(meta) != 1 or meta[0][:2] != (owner, 1) or not isinstance(meta[0][2], str):
        raise Refused("owner_or_format_mismatch")
    if set(names) != {row[0] for row in db.execute("SELECT name FROM _catalog")}:
        raise Refused("catalog_mismatch")
    if check:
        if db.execute("SELECT name FROM _catalog EXCEPT SELECT name FROM _dependencies").fetchone():
            raise Refused("catalog_mismatch")
        if (
            db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise Refused("integrity_failed")
        # 参照先を失ったビューは整合性検査だけでは検出できない。
        for name in names:
            db.execute('SELECT * FROM "' + name.replace('"', '""') + '" LIMIT 0')
    return meta[0][2]


# SQLite が DDL 実行中に行うスキーマ操作は許可する。直接編集は defensive と PRAGMA 拒否で防ぐ。
_READ = {sql.SQLITE_SELECT, sql.SQLITE_READ, sql.SQLITE_RECURSIVE}
_CHANGE = {
    sql.SQLITE_INSERT,
    sql.SQLITE_DELETE,
    sql.SQLITE_UPDATE,
    sql.SQLITE_CREATE_TABLE,
    sql.SQLITE_DROP_TABLE,
    sql.SQLITE_CREATE_VIEW,
    sql.SQLITE_DROP_VIEW,
}
_SECOND_ARG = {sql.SQLITE_CREATE_INDEX, sql.SQLITE_DROP_INDEX, sql.SQLITE_ALTER_TABLE}
_CHANGES = _CHANGE | _SECOND_ARG


@contextmanager
def _restricted(db: sql.Connection, changed: set[str] | None = None) -> Iterator[None]:
    """既定は拒否。SQL 本文の文字列判定に依存しない。"""
    denied = False

    def authorize(action: int, first: str | None, second: str | None, schema: str | None, via: str | None) -> int:
        nonlocal denied
        if action in _READ or (changed is not None and action == sql.SQLITE_REINDEX):
            return sql.SQLITE_OK
        if action == sql.SQLITE_FUNCTION and (second or "").lower() not in ("load_extension", "readfile", "writefile"):
            return sql.SQLITE_OK
        if changed is not None and action in _CHANGES:
            name = (second if action in _SECOND_ARG else first) or ""
            if name and not name.startswith("_"):
                if action in _CHANGE or action == sql.SQLITE_ALTER_TABLE:
                    changed.add(name)
                return sql.SQLITE_OK
        denied = True
        return sql.SQLITE_DENY

    db.set_authorizer(authorize)
    try:
        yield
    except sql.Error as exc:
        if denied:
            raise Refused("sql_denied") from exc
        raise
    finally:
        db.set_authorizer(None)


def _query(db: sql.Connection, statement: str, params: tuple[str, ...] = ()) -> dict:
    db.execute("PRAGMA query_only=ON")
    with _restricted(db):
        cursor = db.execute(statement, params)
        if not cursor.description:
            raise Refused("not_query")
        columns = [field[0] for field in cursor.description]
        rows = []
        size = len(encode(columns).encode())
        for row in cursor:
            size += len(encode(row).encode()) + 1
            if len(rows) >= MAX_ROWS or size > MAX_BYTES:
                raise Refused("result_limit")
            rows.append(row)
        return {"columns": columns, "rows": rows}


def read(image: bytes | None, owner: str, operation: str, argument: str | None = None) -> dict:
    """公開版を読み取る。全体の整合性検査は check のときだけ行う。"""
    if image is None:
        if operation == "list":
            return {"databases": []}
        raise Refused("missing")
    with _connection(image, owner, check=operation == "check") as (db, version, schema):
        meta = {"owner": owner, "version": version}
        if operation == "list":
            return {"databases": [meta]}
        if operation == "check":
            return meta
        if operation == "schema":
            if argument is not None:
                if argument not in schema:
                    raise Refused("not_found")
                schema = {argument: schema[argument]}
            return {**meta, "schema": schema}
        statement = "SELECT * FROM _catalog ORDER BY name" if operation == "catalog" else argument
        if not statement or not statement.strip():
            raise Refused("invalid_input")
        return {**meta, **_query(db, statement)}


def tracking(image: bytes, owner: str) -> dict[str, dict]:
    """公開版と一緒に確定した反映状況。未対応の旧版にも表の更新日時はある。"""
    with _connection(image, owner, check=False) as (db, _, _schema):
        states = {}
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='_tracking'").fetchone():
            states = {name: json.loads(data) for name, data in db.execute("SELECT * FROM _tracking")}
        return {
            name: dict(states.get(name, {}), updated_at=when)
            for name, when in db.execute("SELECT name, updated_at FROM _catalog")
        }


def source_versions(image: bytes | None, owner: str, table: str, version: str) -> dict[str, tuple[str, str | None]]:
    """指定した公開版の表に宣言された出典だけを返す。他の表に同じパスの別版があり得る。"""
    if image is None:
        raise Refused("missing")
    with _connection(image, owner, check=False) as (db, current, schema):
        if current != version:
            raise Refused("version_conflict")
        if table not in schema:
            raise Refused("not_found")
        rows = _query(
            db,
            "SELECT s.path, s.sha256, s.object_id FROM _dependencies d "
            "LEFT JOIN _sources s ON d.source_id=s.id WHERE d.name=?",
            (table,),
        )["rows"]
        sources = {}
        for path, digest, object_id in rows:
            if not isinstance(path, str) or not isinstance(digest, str) or path in sources:
                raise Refused("catalog_mismatch")
            if object_id is not None and not isinstance(object_id, str):
                raise Refused("catalog_mismatch")
            sources[path] = digest, object_id
        return sources


def _declare(db: sql.Connection, name: str, entry: dict, now: str, source: Callable[[str], tuple]) -> None:
    if not isinstance(entry, dict) or set(entry) != {"description", "documentation", "sources"}:
        raise Refused("invalid_declaration")
    description, documentation, paths = entry["description"], entry["documentation"], entry["sources"]
    if not all(isinstance(s, str) and s.strip() for s in (description, documentation)):
        raise Refused("invalid_declaration")
    if not isinstance(paths, list) or not paths or not all(isinstance(path, str) for path in paths):
        raise Refused("invalid_declaration")
    db.execute("DELETE FROM _catalog WHERE name=?", (name,))
    db.execute("INSERT INTO _catalog VALUES (?,?,?,?)", (name, description, documentation, now))
    for path in paths:
        record = source(path)
        db.execute("INSERT OR IGNORE INTO _sources VALUES (?,?,?,?)", record)
        db.execute("INSERT INTO _dependencies VALUES (?,?)", (name, record[0]))


def _check_references(db: sql.Connection, names: dict[str, str]) -> None:
    # 管理表の更新が外部キーの連鎖を介して業務データを書き換えないようにする。
    for name in names:
        references = db.execute('PRAGMA foreign_key_list("' + name.replace('"', '""') + '")')
        if any(row[2].startswith("_") for row in references):
            raise Refused("invalid_schema")


def _declare_tables(db, catalog, now, source, tracking_state) -> None:
    if tracking_state and not db.execute("SELECT 1 FROM sqlite_schema WHERE name='_tracking'").fetchone():
        db.execute(_TRACKING)
    for name, entry in catalog.items():
        _declare(db, name, entry, now, source)
        if tracking_state:
            db.execute("INSERT INTO _tracking VALUES (?,?)", (name, encode(tracking_state(name))))


def _update(
    db: sql.Connection,
    before: dict[str, str],
    owner: str,
    request: dict,
    source: Callable[[str], tuple],
    maintenance: str | None,
    tracking_state: Callable[[str], dict] | None,
) -> bytes:
    catalog, statements = request["catalog"], request["sql"]
    if not isinstance(catalog, dict) or not isinstance(statements, list) or len(statements) > 1000:
        raise Refused("invalid_input")
    db.execute("BEGIN")
    changed: set[str] = set()
    with _restricted(db, changed):
        for statement in statements:
            if not isinstance(statement, str) or not statement.strip():
                raise Refused("invalid_input")
            if db.execute(statement).description:
                raise Refused("unexpected_result")
    after = _objects(db)
    _check_references(db, after)
    needed = {name for name in after if name in changed or before.get(name) != after[name]}
    if not needed <= catalog.keys() <= after.keys():
        raise Refused("catalog_mismatch")
    now = datetime.now(UTC).isoformat()
    for name in before.keys() - after.keys():
        db.execute("DELETE FROM _catalog WHERE name=?", (name,))
    _declare_tables(db, catalog, now, source, tracking_state)
    db.execute("DELETE FROM _sources WHERE id NOT IN (SELECT source_id FROM _dependencies)")
    db.execute("DELETE FROM _meta")
    db.execute("INSERT INTO _meta VALUES (?,1,?,?,?)", (owner, uuid.uuid4().hex, now, maintenance))
    db.commit()
    result = db.serialize()
    if len(result) > MAX_DB:
        raise Refused("database_limit")
    return result


def prepare_update(
    before: bytes | None,
    owner: str,
    request: dict,
    source: Callable[[str], tuple],
    maintenance: str | None,
    tracking_state: Callable[[str], dict] | None = None,
) -> tuple[bytes, str]:
    """旧版を検査して更新し、単独で開き直して検査を通った新版とその版番号を返す。"""
    with _connection(before, owner, check=True) as (db, version, schema):
        if request["expected"] != version:
            raise Refused("version_conflict")
        image = _update(db, schema, owner, request, source, maintenance, tracking_state)
    with _connection(image, owner, check=True) as (_, version, _schema):
        return image, version
