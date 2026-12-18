"""個人索引の CLI 契約・版の競合・失敗時の保全（#298）。"""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.index import database, files
from doggies.commands.session_lock import acquire_index_lock
from doggies.services import confinement
from doggies.utils.object_id import new_id

SOURCE = "2_Data/価格/改定.csv"
OWNER = "test@local"
TABLES = [
    "create table sales(amount integer)",
    "insert into sales values (120),(130)",
    "create index by_amount on sales(amount)",
    "create view totals as select sum(amount) total from sales",
]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(files, "owner_name", lambda: OWNER)
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    source.write_bytes(b"120\n130\n")
    return tmp_path / files.ROOT / OWNER / files.DB_NAME


def invoke(*args, data=None, ok=True):
    result = CliRunner().invoke(cli, ["index", *args], input=json.dumps(data).encode() if data is not None else None)
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    output = json.loads(result.stdout)
    assert output["ok"] is ok
    return output


def request(version="missing", statements=None, tables=("sales", "totals"), source=SOURCE) -> dict:
    return dict(
        expected=version,
        sql=TABLES if statements is None else statements,
        catalog={t: dict(description="売上", documentation="単位は円", sources=[source]) for t in tables},
    )


def create():
    return invoke("apply", data=request())["version"]


def rows(statement):
    return invoke("query", statement)["rows"]


def test_cite_uses_only_the_requested_tables_source_version(project, monkeypatch):
    old = create()
    Path(SOURCE).write_text("訂正\n", encoding="utf8")
    # 同じパスでも、宣言を更新しなかったビューの根拠は旧版のまま。
    version = invoke("apply", data=request(old, [], ["sales"]))["version"]
    before = project.read_bytes()
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    assert invoke("cite", "sales", version, SOURCE, "L1")["value"] == "訂正"
    assert invoke("cite", "totals", version, SOURCE, "L1", ok=False)["reason"] == "source_changed"
    assert invoke("cite", "sales", version, SOURCE, "L2", ok=False)["reason"] == "invalid_location"
    monkeypatch.setattr(files, "read_source", lambda *a: pytest.fail("未登録の出典や旧版を開いた"))
    assert invoke("cite", "sales", old, SOURCE, "L1", ok=False)["reason"] == "version_conflict"
    assert invoke("cite", "missing", version, SOURCE, "L1", ok=False)["reason"] == "not_found"
    for path in ("../other.md", ".doggies/settings.json", "2_Data/別の原本.md"):
        assert invoke("cite", "sales", version, path, "L1", ok=False)["reason"] == "undeclared_source"
    assert project.read_bytes() == before


def test_cite_checks_data_tag_before_opening_source(project, monkeypatch):
    tag = Path(SOURCE).with_name("TAG.md")
    tag.write_text(f"---\nid: {new_id('data')}\n---\n", encoding="utf8")
    version = create()
    args = ("cite", "sales", version, SOURCE, "L1")
    assert invoke(*args)["value"] == "120"
    original = files._read

    def read(directory, fd, name, limit):
        assert name != Path(SOURCE).name, "フォルダ ID が一致しないのに原本を開いた"
        return original(directory, fd, name, limit)

    monkeypatch.setattr(files, "_read", read)
    tag.write_text(f"---\nid: {new_id('data')}\n---\n", encoding="utf8")
    assert invoke(*args, ok=False)["reason"] == "source_changed"
    tag.unlink()
    assert invoke(*args, ok=False)["reason"] == "source_changed"


def test_cite_logs_reason_without_source_or_text(project):
    secret = "private_327"
    Path(SOURCE).write_text(secret, encoding="utf8")
    version = create()
    args = ("cite", "sales", version, SOURCE, "L1")
    assert invoke(*args)["value"] == secret
    Path(SOURCE).unlink()
    assert invoke(*args, ok=False) == {"ok": False, "reason": "source_missing"}
    events = "".join(p.read_text(encoding="utf8") for p in Path(".doggies/logs/index").glob("*/events.jsonl"))
    assert "source_missing" in events and "cite" in events
    assert secret not in events and SOURCE not in events


@pytest.mark.parametrize(
    "path,reason",
    [("2_Data/空.xlsx", "invalid_source"), ("2_Data/添付.bin", "unsupported_source")],
)
def test_cite_reports_unreadable_source(project, path, reason):
    Path(path).write_bytes(b"")
    version = invoke("apply", data=request(source=path))["version"]
    assert invoke("cite", "sales", version, path, "L1", ok=False) == {"ok": False, "reason": reason}


def test_cite_does_not_guess_when_book_names_collide(project):
    Path(SOURCE).write_text("初版.xlsx（試算!B2）を使用した。", encoding="utf8")
    books = ["2_Data/初版.xlsx", "2_Data/価格/初版.xlsx"]
    for path in books:
        Path(path).write_bytes(b"")
    req = request()
    req["catalog"]["sales"]["sources"].extend(books)
    version = invoke("apply", data=req)["version"]
    args = ("cite", "sales", version, SOURCE, "L1", "--book", books[0], "--cell", "試算!B2")
    assert invoke(*args, ok=False)["reason"] == "unconfirmed_link"


def test_ac1_publication_and_provenance(project):
    assert invoke("list")["databases"] == []
    assert invoke("check", ok=False)["reason"] == "missing"
    assert not project.parent.exists()
    project.parent.mkdir(parents=True)
    (project.parent / files.GUIDE).write_bytes(b"rules")
    oid = new_id("data")
    Path(SOURCE).with_name("TAG.md").write_text(f"---\nid: {oid}\n---\n", encoding="utf8")
    version = create()
    assert invoke("list")["databases"] == [{"owner": OWNER, "version": version}]
    assert invoke("check")["version"] == version
    assert [row[0] for row in invoke("catalog")["rows"]] == ["sales", "totals"]
    assert set(invoke("schema", "sales")["schema"]) == {"sales"}
    assert rows("select total from totals") == [[250]]
    assert rows("select name from sqlite_schema where name='by_amount'") == [["by_amount"]]
    assert rows("select version,maintenance_sha256 from _meta") == [[version, hashlib.sha256(b"rules").hexdigest()]]
    assert rows(
        "select d.name,s.path,s.object_id from _dependencies d join _sources s on s.id=d.source_id order by 1"
    ) == [[t, SOURCE, oid] for t in ["sales", "totals"]]


def test_ac2_change_and_drop(project):
    v = create()
    req = request(
        v,
        [
            "alter table sales add column note text",
            "update sales set amount=99 where amount=120",
            "delete from sales where amount=130",
            "drop view totals",
            "create table spare(x)",
        ],
        ["sales", "spare"],
    )
    v = invoke("apply", data=req)["version"]
    assert rows("select * from sales") == [[99, None]]
    old = rows("select sha256 from _sources")
    Path(SOURCE).write_bytes(b"80")
    v = invoke("apply", data=request(v, ["update sales set amount=80"], ["sales"]))["version"]
    assert rows("select count(*) from _sources") == [[2]]
    assert rows("select sha256 from _sources s join _dependencies d on d.source_id=s.id where name='spare'") == old
    invoke("apply", data=request(v, ["drop table spare"], []))
    assert rows("select name from _catalog") == [["sales"]]
    assert rows("select count(*) from _sources") == [[1]]
    assert rows("select name from _dependencies") == [["sales"]]


def test_ac3_rollback(project, monkeypatch):
    v = create()
    before = project.read_bytes()
    for data in [
        request(),
        request(v, ["delete from sales", "broken"]),
        request(v, [], ["sales"], "gone"),
        request(v, ["drop table sales"], []),
        request(v, ["update sales set amount=1"], []),
    ]:
        invoke("apply", data=data, ok=False)
        assert project.read_bytes() == before
    with acquire_index_lock(Path.cwd(), OWNER):
        assert invoke("apply", data=request(v, [], []), ok=False)["reason"] == "busy"

    def fail(*args, **kwargs):
        raise PermissionError()

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        assert invoke("apply", data=request(v, [], []), ok=False)["reason"] == "io_error"
    assert project.read_bytes() == before
    assert list(project.parent.iterdir()) == [project]


@pytest.mark.parametrize("target", [files.DB_NAME, files.GUIDE])
def test_ac3_competing_publication(project, monkeypatch, target):
    v = create()
    before = project.read_bytes()
    prepare = database.prepare_update
    changed = project.with_name(target)

    def compete(*args):
        result = prepare(*args)
        changed.write_bytes(b"another writer")
        return result

    monkeypatch.setattr(database, "prepare_update", compete)
    assert invoke("apply", data=request(v, [], []), ok=False)["reason"] == "version_conflict"
    assert changed.read_bytes() == b"another writer"
    if changed != project:
        assert project.read_bytes() == before


def test_ac3_check_and_apply_require_complete_dependencies(project):
    v = create()
    with closing(sqlite3.connect(project)) as db:
        db.execute("DELETE FROM _dependencies WHERE name='sales'")
        db.commit()
    before = project.read_bytes()
    # 通常の読み取りは全件検査を省く。更新で依存関係が復元される場合も、旧版の不整合で中止する。
    assert rows("select total from totals") == [[250]]
    assert invoke("check", ok=False)["reason"] == "catalog_mismatch"
    assert invoke("apply", data=request(v, [], ["sales"]), ok=False)["reason"] == "catalog_mismatch"
    assert project.read_bytes() == before


@pytest.mark.parametrize(
    "statement",
    [
        "delete from _meta",
        "alter table _catalog rename to old",
        "create index ix on _sources(path)",
        "drop table _dependencies",
        "create trigger bad after insert on sales begin delete from sales; end",
        "attach database 'other.db' as other",
        "pragma writable_schema=on",
        "vacuum into 'other.db'",
        "select load_extension('secret')",
        "create virtual table bad using fts5(text)",
        "commit",
    ],
)
def test_ac4_denied(project, statement):
    v = create()
    before = project.read_bytes()
    invoke("apply", data=request(v, [statement], []), ok=False)
    invoke("query", statement, ok=False)
    assert not Path("other.db").exists()
    assert project.read_bytes() == before


def test_ac4_limits_and_logs(project, monkeypatch):
    v = create()
    before = project.read_bytes()
    secret = "private_example_298"
    invoke("query", f"update sales set note='{secret}'", ok=False)
    assert invoke("query", "delete from sales", ok=False)["reason"] == "sql_denied"
    assert (
        invoke("query", "with recursive n(x) as (values(0) union all select x+1 from n) select * from n", ok=False)[
            "reason"
        ]
        == "result_limit"
    )
    monkeypatch.setattr(database, "SECONDS", 0)
    assert (
        invoke(
            "query", "with recursive n(x) as (values(0) union all select x+1 from n) select max(x) from n", ok=False
        )["reason"]
        == "SQLITE_INTERRUPT"
    )
    monkeypatch.setattr(database, "SECONDS", 5)
    monkeypatch.setattr(database, "MAX_DB", len(before))
    invoke("apply", data=request(v, ["insert into sales values (zeroblob(200000))"], ["sales"]), ok=False)
    assert project.read_bytes() == before
    logs = "".join(p.read_text(encoding="utf8") for p in Path(".doggies/logs/index").rglob("*.json*"))
    assert "index_refused" in logs and "sql_denied" in logs and secret not in logs


@pytest.mark.parametrize(
    "path", ["../outside", "/outside", "C:/outside", "x\\outside", "x/../file", ".doggies/index/other"]
)
def test_ac4_scope(project, path):
    assert invoke("apply", data=request(source=path), ok=False)["reason"] == "unsafe_path"
    assert not project.exists()


@pytest.mark.skipif(os.name == "nt", reason="シンボリックリンクの作成権限が必要")
def test_ac4_links(project):
    Path("link").symlink_to(Path(SOURCE))
    invoke("apply", data=request(source="link"), ok=False)
    project.symlink_to(Path(SOURCE).absolute())
    invoke("apply", data=request(), ok=False)
    assert project.is_symlink() and Path(SOURCE).read_bytes() == b"120\n130\n"


def test_ac5_coexistence(project):
    originals = [Path(SOURCE), Path(SOURCE).with_name("TAG.md")]
    for name in ("minutes", "work", "data", "routine"):
        originals.append(files.ROOT / name / "ALL_INDEX.md")
    for p in originals[1:]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"original")
    expected = {p: p.read_bytes() for p in originals}
    v = create()
    invoke("apply", data=request(v, ["update sales set amount=100"], ["sales"]))
    assert {p: p.read_bytes() for p in originals} == expected
    assert list(project.parent.iterdir()) == [project]


def test_untrusted_database_and_owner(project, monkeypatch):
    v = create()
    with monkeypatch.context() as patch:
        patch.setattr(files, "owner_name", lambda: "other@local")
        other = project.parent.with_name("other@local")
        other.mkdir()
        (other / files.DB_NAME).write_bytes(project.read_bytes())
        assert invoke("apply", data=request(v, [], []), ok=False)["reason"] == "owner_or_format_mismatch"
    journal = project.with_suffix(".sqlite3-journal")
    journal.write_bytes(b"pending")
    assert invoke("list", ok=False)["reason"] == "sidecar_present"
    journal.unlink()
    project.write_bytes(b"invalid")
    assert invoke("check", ok=False)["reason"] == "invalid_database"
    assert invoke("apply", data=request(), ok=False)["reason"] == "invalid_database"
    assert project.read_bytes() == b"invalid"


def test_bad_owner(monkeypatch):
    monkeypatch.setattr(files.socket, "gethostname", lambda: "../other")
    with pytest.raises(database.Refused, match="invalid_owner"):
        files.owner_name()


def test_no_cascade_from_management(project):
    v = create()
    sql = "create table bad(ref text references _catalog(name) on delete cascade)"
    assert invoke("apply", data=request(v, [sql], ["bad"]), ok=False)["reason"] == "invalid_schema"
    assert invoke("check")["version"] == v


def test_confined_reader_can_search_but_cannot_apply(project, monkeypatch):
    guide = project.with_name(files.GUIDE)
    guide.parent.mkdir(parents=True)
    guide.write_bytes(b"guide")
    version = create()
    before = project.read_bytes(), guide.read_bytes()
    with monkeypatch.context() as child:
        child.setenv(confinement.IN_CONTAINER_ENV, "1")
        assert invoke("catalog")["version"] == invoke("schema", "sales")["version"] == version
        assert rows("select total from totals") == [[250]]
        assert invoke("query", "delete from sales", ok=False)["reason"] == "sql_denied"
        secret = "private_300"
        update = request(version, [f"delete from sales where '{secret}' <> ''"])
        assert invoke("apply", data=update, ok=False)["reason"] == "host_only"
        # 入力のない場合も JSON の解析や更新に進まない。
        assert invoke("apply", ok=False)["reason"] == "host_only"
    assert before == (project.read_bytes(), guide.read_bytes())
    events = [
        json.loads(line)
        for path in Path(".doggies/logs/index").glob("*/events.jsonl")
        for line in path.read_text(encoding="utf8").splitlines()
    ]
    assert any(
        e["event"] == "index_refused" and e["payload"]["operation"] == "apply" and e["payload"]["reason"] == "host_only"
        for e in events
    )
    assert secret not in json.dumps(events)
    assert invoke("apply", data=request(version, ["insert into sales values(5)"]))["version"] != version
    assert rows("select total from totals") == [[255]]
