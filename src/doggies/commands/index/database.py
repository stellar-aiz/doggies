"""個人索引の SQLite 操作。公開ファイルを SQLite に渡さず、上限付きのメモリ内で完結する。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3 as sql
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from dataclasses import dataclass, field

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


_OBJECTS = (
    "CREATE TABLE _objects(id TEXT PRIMARY KEY NOT NULL, type TEXT NOT NULL, path TEXT NOT NULL, "
    "properties TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(properties) AND json_type(properties) = 'object'))"
)
_WRITER = "CREATE TABLE _writer(device TEXT NOT NULL)"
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
    tracking = False
    for kind, name, table, ddl in db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema"):
        if name == "_objects" and ddl == _OBJECTS:
            continue
        if name == "_writer" and ddl == _WRITER:
            continue
        if name == "_tracking" and ddl == _TRACKING:
            tracking = True
            continue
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
    if managed != _SCHEMA or (not tracking and db.execute("SELECT 1 FROM _catalog LIMIT 1").fetchone()):
        raise Refused("invalid_schema")
    return result


def _validate(db: sql.Connection, owner: str, names: dict[str, str], *, check: bool) -> str:
    meta = db.execute("SELECT owner,format,version FROM _meta").fetchmany(2)
    if len(meta) != 1 or meta[0][:2] != (owner, 1) or not isinstance(meta[0][2], str):
        raise Refused("owner_or_format_mismatch")
    if set(names) != {row[0] for row in db.execute("SELECT name FROM _catalog")}:
        raise Refused("catalog_mismatch")
    _writer(db)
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


@dataclass
class _SharedReads:
    """SQLite が実際に解決した表を記録する。SQL の字面から接続先を推測しない。"""

    schemas: set[str] = field(default_factory=set)
    aggregate: bool = False

    def observe(self, action: int, table: str | None, name: str | None, schema: str | None) -> bool:
        if action == sql.SQLITE_FUNCTION and (name or "").lower() in {
            "sum",
            "avg",
            "total",
            "count",
            "min",
            "max",
            "group_concat",
            "string_agg",
            "json_group_array",
            "json_group_object",
            "jsonb_group_array",
            "jsonb_group_object",
        }:
            self.aggregate = True
        if action == sql.SQLITE_READ and table:
            if table.lower().startswith(("_", "sqlite_", "pragma_")):
                return False
            if schema:
                self.schemas.add(schema.lower())
        return True


def _execute_all(db: sql.Connection, statements: list[str]) -> None:
    for statement in statements:
        if not isinstance(statement, str) or not statement.strip():
            raise Refused("invalid_input")
        if db.execute(statement).description:
            raise Refused("unexpected_result")


@dataclass(frozen=True)
class Design:
    """承認する構造と、再投入する範囲。通常の手動 SQL からは指定できない。"""

    ddl: list[str]
    replace: bool
    checks: tuple[str, ...]

    def apply(self, db: sql.Connection, before: dict[str, str], catalog: dict, statements: list[str]) -> str:
        names = set(catalog)
        if not names or any(not n or n.lower().startswith(("_", "sqlite_", "pragma_")) for n in names):
            raise Refused("invalid_declaration")
        if len(self.ddl) + len(statements) > 1000:
            raise Refused("input_limit")
        db.execute("PRAGMA defer_foreign_keys=ON")
        if self.replace:
            self._clear(db, names, before)
        else:
            self._create(db, names, before)
        with _restricted(db, set(), allowed=names, phase="fill"):
            _execute_all(db, statements)
        with _restricted(db, allowed=names):
            for check in self.checks:
                if db.execute(check).fetchmany(2) != [(1,)]:
                    raise Refused("correction_conflict")
        return self.signature(db, names)

    def _clear(self, db: sql.Connection, names: set[str], before: dict[str, str]) -> None:
        if not names <= before.keys():
            raise Refused("name_conflict")
        old = self.signature(db, names)
        saved = dict(db.execute("SELECT name,state FROM _tracking"))
        if any(json.loads(saved.get(n, "{}")).get("snapshot") != old for n in names):
            raise Refused("name_conflict")
        with _restricted(db, set(), allowed=names, phase="clear"):
            for n in names:
                if before[n].startswith("CREATE TABLE "):
                    db.execute('DELETE FROM "' + n.replace('"', '""') + '"')

    def _create(self, db: sql.Connection, names: set[str], before: dict[str, str]) -> None:
        if names & before.keys():
            raise Refused("name_conflict")
        with _restricted(db, set(), allowed=names, phase="create"):
            _execute_all(db, self.ddl)
        if _objects(db).keys() - before.keys() != names:
            raise Refused("catalog_mismatch")

    def signature(self, db: sql.Connection, names: set[str]) -> str:
        """対象の構造（索引を含む）と保存行を照合。ビューも参照の範囲を検査する。"""
        digest = hashlib.sha256(encode(self.ddl).encode())
        size = count = 0
        for kind, n, table, ddl in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name"):
            if table not in names or ddl is None:
                continue
            digest.update(encode([n, ddl]).encode())
            if kind == "index":
                continue
            quoted = '"' + n.replace('"', '""') + '"'
            if any(r[2] not in names for r in db.execute("PRAGMA foreign_key_list(" + quoted + ")")):
                raise Refused("sql_denied")
            with _restricted(db, allowed=names):
                cursor = db.execute("SELECT * FROM " + quoted + (" LIMIT 0" if kind == "view" else ""))
                rows = []
                for row in cursor:
                    raw = encode(row).encode()
                    size += len(raw)
                    count += 1
                    if size > MAX_BYTES or count > MAX_ROWS:
                        raise Refused("result_limit")
                    rows.append(raw)
                for raw in sorted(rows):
                    digest.update(raw)
        return digest.hexdigest()


def _within_design(action: int, first: str | None, second: str | None, names: set[str], phase: str) -> bool:
    if phase == "create" and first in ("sqlite_master", "sqlite_schema"):
        return True
    if action == sql.SQLITE_READ:
        return first in names
    if action == sql.SQLITE_REINDEX:
        return phase == "create"
    if action not in _CHANGES:
        return True
    target = second if action in _SECOND_ARG else first
    permissions = {
        "create": (sql.SQLITE_CREATE_TABLE, sql.SQLITE_CREATE_VIEW, sql.SQLITE_CREATE_INDEX),
        "fill": (sql.SQLITE_INSERT,),
        "clear": (sql.SQLITE_DELETE,),
    }
    return target in names and action in permissions.get(phase, ())


@contextmanager
def _restricted(
    db: sql.Connection,
    changed: set[str] | None = None,
    *,
    shared: _SharedReads | None = None,
    allowed: set[str] | None = None,
    phase: str = "",
) -> Iterator[None]:
    """既定は拒否。SQL 本文の文字列判定に依存しない。"""
    denied = False

    def authorize(action: int, first: str | None, second: str | None, schema: str | None, via: str | None) -> int:
        nonlocal denied
        if (allowed is not None and not _within_design(action, first, second, allowed, phase)) or (
            shared and not shared.observe(action, first, second, schema)
        ):
            denied = True
            return sql.SQLITE_DENY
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


def _query(
    db: sql.Connection, statement: str, params: tuple[str, ...] = (), *, shared: _SharedReads | None = None
) -> dict:
    db.execute("PRAGMA query_only=ON")
    with _restricted(db, shared=shared):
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
    """公開版と一緒に確定した反映状況。用途別表が無い索引には反映状況も無い。"""
    with _connection(image, owner, check=False) as (db, _, schema):
        if not schema:
            return {}
        tracking = {}
        for name, state, when in db.execute(
            "SELECT c.name, t.state, c.updated_at FROM _catalog c LEFT JOIN _tracking t ON c.name=t.name"
        ):
            if not isinstance(state, str):
                raise Refused("invalid_schema")
            tracking[name] = dict(json.loads(state), updated_at=when)
        return tracking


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
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='_tracking'").fetchone():
        db.execute(_TRACKING)
    for name, entry in catalog.items():
        _declare(db, name, entry, now, source)
        db.execute("INSERT INTO _tracking VALUES (?,?)", (name, encode(tracking_state(name))))


def _update(
    db: sql.Connection,
    before: dict[str, str],
    now: str,
    request: dict,
    source: Callable[[str], tuple],
    tracking_state: Callable[[str], dict],
    design: Design | None = None,
) -> None:
    catalog, statements = request["catalog"], request["sql"]
    if not isinstance(catalog, dict) or not isinstance(statements, list) or len(statements) > 1000:
        raise Refused("invalid_input")
    changed: set[str] = set()
    if design:
        signature = design.apply(db, before, catalog, statements)
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='_tracking'").fetchone():
            # 手順書は本人につき一つ。前の用途は出典と観測値を保ち、巡回から外す。
            db.execute(
                "UPDATE _tracking SET state=json_remove(state,'$.scope','$.approved','$.snapshot','$.rows_hash') "
                "WHERE json_extract(state,'$.approved') IS NOT NULL"
            )

        def state(name: str, /) -> dict:
            return dict(tracking_state(name), snapshot=signature)
    else:
        state = tracking_state
        with _restricted(db, changed):
            _execute_all(db, statements)
    after = _objects(db)
    _check_references(db, after)
    needed = {name for name in after if name in changed or before.get(name) != after[name]}
    if not needed <= catalog.keys() <= after.keys():
        raise Refused("catalog_mismatch")
    for name in before.keys() - after.keys():
        db.execute("DELETE FROM _catalog WHERE name=?", (name,))
    _declare_tables(db, catalog, now, source, state)
    db.execute("DELETE FROM _sources WHERE id NOT IN (SELECT source_id FROM _dependencies)")


def _finish(db: sql.Connection, owner: str, now: str, maintenance: str | None) -> bytes:
    db.execute("DELETE FROM _meta")
    db.execute("INSERT INTO _meta VALUES (?,1,?,?,?)", (owner, uuid.uuid4().hex, now, maintenance))
    db.commit()
    result = db.serialize()
    if len(result) > MAX_DB:
        raise Refused("database_limit")
    return result


def _writer(db: sql.Connection) -> str:
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='_writer'").fetchone():
        raise Refused("invalid_writer")
    rows = db.execute("SELECT device FROM _writer").fetchmany(2)
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not re.fullmatch("[0-9a-f]{32}", rows[0][0]):
        raise Refused("invalid_writer")
    return rows[0][0]


def check_writer(image: bytes, owner: str, device: str) -> None:
    with _connection(image, owner, check=False) as (db, _, _schema):
        if _writer(db) != device:
            raise Refused("writer_conflict")


def _previous_maintenance(db: sql.Connection) -> str | None:
    row = db.execute("SELECT maintenance_sha256 FROM _meta").fetchone()
    return row[0] if row else None


def _claim_writer(db: sql.Connection, device: str) -> None:
    db.execute("DELETE FROM _writer")
    db.execute("INSERT INTO _writer VALUES (?)", (device,))


def object_state(image: bytes | None, owner: str) -> tuple[str, bool]:
    """未作成・用途別表だけの索引・目録が整備済み（0件を含む）を区別する。"""
    if image is None:
        return "missing", False
    with _connection(image, owner, check=False) as (db, version, _):
        return version, _has_objects(db)


def _has_objects(db: sql.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE name='_objects'").fetchone())


def object_digest(rows: Iterator[tuple[str, str, str, str]]) -> str:
    """ID 順の全件目録の指紋。目録外の変更や公開端末の違いには依存しない。"""
    digest = hashlib.sha256()
    for row in rows:
        digest.update(encode(row).encode())
    return digest.hexdigest()


def _current_digest(db: sql.Connection) -> str:
    return object_digest(iter(db.execute("SELECT * FROM _objects ORDER BY id")))


def published_digest(image: bytes | None, owner: str) -> str | None:
    if image is None:
        return None
    with _connection(image, owner, check=False) as (db, _, _schema):
        if not _has_objects(db):
            return None
        return _current_digest(db)


@contextmanager
def object_reader(
    image: bytes | None, owner: str, observed: str | None, *, check: bool = False
) -> Iterator[sql.Connection]:
    """固定の検索用。確認できた巡回と異なる版は空結果にしない。"""
    if image is None:
        raise Refused("absent")
    with _connection(image, owner, check=check) as (db, _, _schema):
        db.execute("PRAGMA query_only=ON")
        if not _has_objects(db):
            raise Refused("missing_table")
        if observed and observed != _current_digest(db):
            raise Refused("unconfirmed_source")
        yield db


def object_places(image: bytes, owner: str, ids: set[str]) -> dict[str, str] | None:
    """実際に重複した ID だけを主キーで照合する。用途別表だけの索引には目録の履歴が無い。"""
    with _connection(image, owner, check=True) as (db, _, _schema):
        if not _has_objects(db):
            return None
        return {
            key: row[0] for key in ids if (row := db.execute("SELECT path FROM _objects WHERE id=?", (key,)).fetchone())
        }


def matches_objects(db: sql.Connection, kinds: tuple[str, ...], rows: list[tuple[str, str, str, str]]) -> bool:
    if not _has_objects(db):
        return False
    expected = {row[0]: row for row in rows}
    if len(expected) != len(rows):
        return False  # 重複は主キー制約で拒否する
    statement = "SELECT * FROM _objects"
    if kinds:
        statement += " WHERE type IN (" + ",".join("?" for _ in kinds) + ")"
    for row in db.execute(statement, kinds):
        if expected.pop(row[0], None) != row:
            return False
    return not expected


def _replace_objects(db: sql.Connection, objects: list[tuple[str, str, str, str]], kinds: tuple[str, ...]) -> None:
    if not _has_objects(db):
        db.execute(_OBJECTS)
    if kinds:
        db.executemany("DELETE FROM _objects WHERE type=?", ((kind,) for kind in kinds))
    else:
        db.execute("DELETE FROM _objects")
    db.executemany("INSERT INTO _objects VALUES (?,?,?,?)", objects)


def prepare_update(
    before: bytes | None,
    owner: str,
    expected: str,
    change: Callable[[sql.Connection, dict[str, str], str], str | None],
) -> tuple[bytes, str]:
    """版を検査し、メモリ内で変更した新版を開き直して検査する。

    change は書き手を確認または引き継ぎ、反映済みの手順書のハッシュを返す。
    """
    with _connection(before, owner, check=True) as (db, version, schema):
        if expected != version:
            raise Refused("version_conflict")
        _check_references(db, schema)
        now = datetime.now(UTC).isoformat()
        db.execute("BEGIN")
        maintenance = change(db, schema, now)
        image = _finish(db, owner, now, maintenance)
    with _connection(image, owner, check=True) as (_, version, _schema):
        return image, version


def prepare_claim(before: bytes | None, owner: str, expected: str, device: str) -> tuple[bytes, str]:
    """承認済みの引き継ぎに限り、既存の書き手と異なる端末を登録する。"""
    if before is None:
        raise Refused("version_conflict")

    def claim(db: sql.Connection, schema: dict[str, str], now: str) -> str | None:
        _claim_writer(db, device)
        return _previous_maintenance(db)

    return prepare_update(before, owner, expected, claim)


def _ensure_writer(db: sql.Connection, before: bytes | None, device: str) -> None:
    if before is None:
        db.execute(_WRITER)
        db.execute("INSERT INTO _writer VALUES (?)", (device,))
    elif _writer(db) != device:
        raise Refused("writer_conflict")


def prepare_objects(
    before: bytes | None,
    owner: str,
    expected: str,
    device: str,
    objects: Iterator[tuple[str, str, str, str]],
    kinds: tuple[str, ...],
    observed: str | None = None,
) -> tuple[bytes, str]:
    class Unchanged(Exception):
        """新版の採番・再公開が不要。"""

    def replace(db: sql.Connection, schema: dict[str, str], now: str) -> str | None:
        _ensure_writer(db, before, device)
        rows = list(objects)
        if observed is not None:
            rows.sort()
            if kinds or object_digest(iter(rows)) != observed:
                raise Refused("unconfirmed_source")
        if kinds and (not _has_objects(db) or any(row[1] not in kinds for row in rows)):
            raise Refused("invalid_object")
        if matches_objects(db, kinds, rows):
            raise Unchanged
        _replace_objects(db, rows, kinds)
        return _previous_maintenance(db)

    try:
        return prepare_update(before, owner, expected, replace)
    except Unchanged:
        assert before is not None
        return before, expected


def prepare_sql(
    before: bytes | None,
    owner: str,
    request: dict,
    device: str,
    source: Callable[[str], tuple],
    maintenance: str | None,
    tracking_state: Callable[[str], dict],
    design: Design | None = None,
) -> tuple[bytes, str]:
    def write(db: sql.Connection, schema: dict[str, str], now: str) -> str | None:
        _ensure_writer(db, before, device)
        _update(db, schema, now, request, source, tracking_state, design)
        return maintenance

    return prepare_update(before, owner, request["expected"], write)


def _join_side(value: str, names: set[str]) -> tuple[str, str]:
    parts = value.split(".")
    if len(parts) != 3 or parts[0] not in names or not all(re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", p) for p in parts):
        raise Refused("invalid_join_key")
    alias, table, column = parts
    # 二重引用符が文字列として解釈される列名の誤記を防ぐため、列も表別名で修飾する。
    return f'"{alias}"."{table}"', f'"{column}"'


@dataclass(frozen=True)
class Aggregate:
    keys: tuple[str, ...]
    amount: str | None
    groups: tuple[str, ...]


@dataclass(frozen=True)
class JoinKey:
    details: str
    foreign: str
    lookup: str
    primary: str

    @classmethod
    def parse(cls, value: str, aliases: set[str]) -> JoinKey:
        left, _, right = value.partition("=")
        return cls(*_join_side(left, aliases), *_join_side(right, aliases))

    def join(self, source: str) -> str:
        return f"{source} LEFT JOIN {self.lookup} ON {self.details}.{self.foreign}={self.lookup}.{self.primary}"


def _check_join(db: sql.Connection, key: JoinKey, source: str, count: int) -> dict:
    """集計と同じ結合で、参照キーの重複・欠落と明細件数の変化を検査する。"""
    primary = f"{key.lookup}.{key.primary}"
    with _restricted(db, shared=_SharedReads()):
        duplicate = db.execute(
            f"SELECT 1 FROM {key.lookup} GROUP BY {primary} HAVING {primary} IS NULL OR count(*) > 1 LIMIT 1"
        ).fetchone()
        if duplicate:
            raise Refused("duplicate_join_key")
        joined, matched = db.execute(f"SELECT count(*), count({primary}) FROM {source}").fetchone()
    if count != joined or count != matched:
        raise Refused("join_mismatch")
    return {"before": count, "after": matched}


def _aggregate(db: sql.Connection, spec: Aggregate, aliases: set[str]) -> dict:
    keys = [JoinKey.parse(value, aliases) for value in spec.keys]
    source = keys[0].details
    table, column = _join_side(spec.amount or "", aliases)
    if table != source:
        raise Refused("invalid_join_key")
    tables = {source}
    checks = []
    with _restricted(db, shared=_SharedReads()):
        count = db.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
    for key in keys:
        if key.details not in tables or key.lookup in tables:
            raise Refused("invalid_join_key")
        source = key.join(source)
        checks.append(_check_join(db, key, source, count))
        tables.add(key.lookup)
    groups = []
    for value in spec.groups:
        group_table, group_column = _join_side(value, aliases)
        if group_table not in tables:
            raise Refused("invalid_join_key")
        groups.append(f"{group_table}.{group_column}")
    fields = ", ".join([*groups, f"sum({table}.{column}) AS total"])
    statement = f"SELECT {fields} FROM {source}"
    if groups:
        by = ", ".join(groups)
        statement += f" GROUP BY {by} ORDER BY {by}"
    return {**_query(db, statement, shared=_SharedReads()), "joins": checks}


def cross_query(images: dict[str, bytes], owner: str, statement: str | Aggregate) -> dict:
    """検査済みのバイト列だけを接続し、利用者の SQL を実行する前に接続を再禁止する。"""
    with _connection(images.get("main"), owner, check=False) as (db, _, _schema):
        db.setlimit(sql.SQLITE_LIMIT_ATTACHED, len(images))
        for alias, image in images.items():
            if alias != "main":
                db.execute("ATTACH DATABASE ':memory:' AS ?", (alias,))
                db.deserialize(image, name=alias)
        db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
        db.execute("PRAGMA query_only=ON")
        if isinstance(statement, Aggregate):
            return _aggregate(db, statement, set(images))
        reads = _SharedReads()
        result = _query(db, statement, shared=reads)
        if reads.aggregate and len(reads.schemas) > 1:
            raise Refused("join_key_required")
        return {**result, "joins": []}
