"""個人索引の CLI 契約・版の競合・失敗時の保全（#298）。"""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.commands import pinned_files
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
    events = "".join(p.read_text(encoding="utf8") for p in (project_logs(Path.cwd()) / "index").glob("*/events.jsonl"))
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
    result = invoke("cite", "sales", version, SOURCE, "L1")
    assert result["value"] == Path(SOURCE).read_text(encoding="utf-8")
    assert "amount" not in result and "book" not in result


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

    def compete(*args, **kwargs):
        result = prepare(*args, **kwargs)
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
    logs = "".join(p.read_text(encoding="utf8") for p in (project_logs(Path.cwd()) / "index").rglob("*.json*"))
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
    monkeypatch.setattr("socket.gethostname", lambda: "../other")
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
        for path in (project_logs(Path.cwd()) / "index").glob("*/events.jsonl")
        for line in path.read_text(encoding="utf8").splitlines()
    ]
    assert any(
        e["event"] == "index_refused" and e["payload"]["operation"] == "apply" and e["payload"]["reason"] == "host_only"
        for e in events
    )
    assert secret not in json.dumps(events)
    assert invoke("apply", data=request(version, ["insert into sales values(5)"]))["version"] != version
    assert rows("select total from totals") == [[255]]


A = "sales@one"
B = "customers@two"
ATTACH = ("--attach", f"{A}=a", "--attach", f"{B}=b")
KEY = ("--join-key", "a.sales.customer=b.customers.id")
SUM = ("--sum", "a.sales.amount", "--group-by", "b.customers.name")
TOTAL = (
    "SELECT c.name, sum(s.amount) FROM a.sales s JOIN b.customers c ON s.customer=c.id "
    "GROUP BY c.id,c.name ORDER BY c.name"
)


@pytest.fixture
def peers(project, monkeypatch):
    versions = {}
    with monkeypatch.context() as patch:
        patch.setattr(files, "owner_name", lambda: A)
        versions[A] = invoke(
            "apply",
            data=request(
                statements=["create table sales(customer, amount)", "insert into sales values (1,120),(1,130),(2,400)"],
                tables=["sales"],
            ),
        )["version"]
        patch.setattr(files, "owner_name", lambda: B)
        versions[B] = invoke(
            "apply",
            data=request(
                statements=["create table customers(id, name)", "insert into customers values (1,'甲'),(2,'乙')"],
                tables=["customers"],
            ),
        )["version"]
    return versions


def test_302_read_without_own_index(project, peers, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    assert {e["owner"] for e in invoke("list")["databases"]} == {A, B}
    assert invoke("catalog", "--owner", A)["rows"][0][0] == "sales"
    assert "customers" in invoke("schema", "customers", "--owner", B)["schema"]
    result = invoke("query", *ATTACH, *KEY, *SUM)
    assert result["rows"] == [["乙", 400], ["甲", 250]]
    assert result["joins"] == [dict(before=3, after=3)]
    main, a, b = result["databases"]
    assert main["empty"] and [a["version"], b["version"]] == [peers[A], peers[B]]
    assert a["tables"]["sales"]["freshness"] == "unknown"
    assert invoke("cite", "sales", peers[A], SOURCE, "L1", "--owner", A)["value"] == "120"
    assert invoke("cite", "sales", peers[B], SOURCE, "L1", "--owner", A, ok=False)["reason"] == "version_conflict"
    assert not project.parent.exists()


@pytest.mark.parametrize(
    "change,reason",
    [
        ("insert into customers values (2,'別名')", "duplicate_join_key"),
        ("delete from customers where id=2", "join_mismatch"),
        ("update customers set id=2 where id=1", "duplicate_join_key"),
    ],
)
def test_302_bad_join(project, peers, monkeypatch, change, reason):
    with monkeypatch.context() as patch:
        patch.setattr(files, "owner_name", lambda: B)
        invoke("apply", data=request(peers[B], [change], ["customers"]))
    result = invoke("query", *ATTACH, *KEY, *SUM, ok=False)
    assert result["reason"] == reason and "rows" not in result


@pytest.mark.parametrize(
    "statement",
    [
        "select * from a._meta",
        "select count(*) from a._sources",
        "select * from b.sqlite_schema",
        "delete from a.sales",
        "pragma database_list",
        "attach database 'tmp.db' as extra",
        "select * from b._writer",
        "select * from a._tracking",
        "select * from a._catalog",
    ],
)
def test_302_denied(project, peers, statement):
    db = project.parent.with_name(A) / files.DB_NAME
    before = db.read_bytes()
    assert invoke("query", *ATTACH, statement, ok=False)["reason"] == "sql_denied"
    assert db.read_bytes() == before and not Path("tmp.db").exists()


@pytest.mark.parametrize("target", [f"{A}=temp", f"{A}=main", f"{A}=a.b", "../bad@one=a", "a@../x=a", f"{B}=A"])
def test_302_invalid_attach(project, peers, target):
    invoke("query", "--attach", f"{A}=a", "--attach", target, "SELECT 1", ok=False)


def test_302_partial_failure(project, peers, monkeypatch):
    from doggies.commands.index import shared

    db = project.parent.with_name(B) / files.DB_NAME
    assert invoke("query", *ATTACH, "select * from b.absent", ok=False)["reason"] == "missing_table"
    with monkeypatch.context() as patch:
        patch.setattr(shared, "MAX_TOTAL", 1)
        assert invoke("query", *ATTACH, TOTAL, ok=False)["databases"][1]["reason"] == "total_size_limit"
    db.rename(db.with_suffix(".bak"))
    for reason in ("missing", "invalid_database"):
        result = invoke("query", *ATTACH, "select * from a.sales", ok=False)
        assert result["databases"][1]["version"] == peers[A] and result["databases"][2]["reason"] == reason
        assert "rows" not in result
        assert invoke("list")["unavailable"][0]["reason"] == reason
        db.write_bytes(b"broken")


def test_302_current_takeover_and_missing_writer_refusal(project, peers, monkeypatch):
    from doggies.commands import approval

    version = create()
    assert invoke("query", *ATTACH, "select total from main.totals")["rows"] == [[250]]
    initial = project.read_bytes()
    monkeypatch.setattr(files, "device_id", lambda: "1" * 32)
    assert invoke("apply", data=request(version, [], []), ok=False)["reason"] == "writer_conflict"
    assert invoke("claim", version, ok=False)["reason"] == "approval_unavailable"
    assert project.read_bytes() == initial
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
    result = CliRunner().invoke(cli, ["index", "claim", version], input="y\n")
    assert result.exit_code == 0, result.output
    current = invoke("check")["version"]
    assert current != version
    with closing(sqlite3.connect(project)) as db:
        db.execute("drop table _writer")
        db.commit()
    unsupported = project.read_bytes()
    assert invoke("query", "select total from totals", ok=False)["reason"] == "invalid_writer"
    assert invoke("apply", data=request(current, [], []), ok=False)["reason"] == "invalid_writer"
    monkeypatch.setattr(approval, "obtain_approval", lambda *_args, **_kwargs: "interactive")
    assert invoke("claim", current, ok=False)["reason"] == "invalid_writer"
    assert project.read_bytes() == unsupported


def test_302_require_keys_for_cross_totals(project, peers):
    assert invoke("query", *ATTACH, TOTAL, ok=False)["reason"] == "join_key_required"
    assert invoke("query", *ATTACH, "select * from a.sales")["rows"][0] == [1, 120]
    assert (
        invoke("query", *ATTACH, "--join-key", "a.sales.customer=b.customers.bad", *SUM, ok=False)["reason"]
        == "SQLITE_ERROR"
    )
    assert (
        invoke("query", *ATTACH, "--join-key", "a.sales.customer=b.customers.id;", *SUM, ok=False)["reason"]
        == "invalid_join_key"
    )


def test_302_recheck_integrity_and_snapshot(project, peers, monkeypatch):
    peer = project.parent.with_name(B) / files.DB_NAME
    original = peer.read_bytes()
    published = files.published
    seen = []

    def switch(root, owner):
        image = published(root, owner)
        seen.append(owner)
        if owner == B:
            peer.write_bytes(b"another version")
        return image

    with monkeypatch.context() as patch:
        patch.setattr(files, "published", switch)
        assert invoke("query", *ATTACH, *KEY, *SUM)["rows"] == [["乙", 400], ["甲", 250]]
        assert seen == [OWNER, A, B]
    peer.write_bytes(original)
    with closing(sqlite3.connect(peer)) as db:
        db.execute("delete from _dependencies")
        db.commit()
    assert invoke("query", *ATTACH, *KEY, *SUM, ok=False)["databases"][2]["reason"] == "catalog_mismatch"


def test_302_remote_attribute_uncertainty(project, peers):
    from doggies.commands.index import freshness

    stat = Path(SOURCE).stat()
    for size, status in [(stat.st_size, "unknown"), (stat.st_size + 1, "stale")]:
        pinned_files.publish_document(
            Path.cwd(),
            freshness.DIRECTORY,
            freshness.OBSERVATION,
            {"checked_at": "2026-12-18T10:00:00+09:00", "files": {SOURCE: [stat.st_mode, size, 1]}},
        )
        assert invoke("catalog", "--owner", A)["tables"]["sales"]["freshness"] == status


def test_302_confined_cannot_claim_or_change_owner(project, peers, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    assert invoke("claim", peers[A], ok=False)["reason"] == "host_only"
    assert invoke("query", *ATTACH, *KEY, *SUM)["joins"] == [{"before": 3, "after": 3}]
    assert invoke("catalog", "--owner", "../bad@local", ok=False)["reason"] == "unsafe_path"


def test_302_invalid_writer(project, peers):
    with closing(sqlite3.connect(project.parent.with_name(B) / files.DB_NAME)) as db:
        db.execute("delete from _writer")
        db.commit()
    assert invoke("query", *ATTACH, *KEY, *SUM, ok=False)["databases"][2]["reason"] == "invalid_writer"


@pytest.mark.parametrize("condition", ["1=1", "s.customer=c.id OR c.id=2", "s.customer=c.id"])
def test_302_no_second_join_condition(project, peers, condition):
    sql = TOTAL.replace("s.customer=c.id", condition)
    result = invoke("query", *ATTACH, *KEY, sql, ok=False)
    assert result["reason"] == "invalid_input" and "rows" not in result


def test_302_checked_sum(project, peers):
    result = invoke("query", *ATTACH, *KEY, "--sum", "a.sales.amount")
    assert result["rows"] == [[650]] and result["columns"] == ["total"]
    grouped = invoke("query", *ATTACH, *KEY, "--group-by", "b.customers.id", *SUM)
    assert grouped["rows"] == [[1, "甲", 250], [2, "乙", 400]]
    assert grouped["joins"] == [{"before": 3, "after": 3}]


@pytest.mark.parametrize(
    "args",
    [
        KEY,
        SUM,
        (*KEY, *SUM, "select 1"),
        (*KEY, "--sum", "b.customers.id"),
        (*KEY, "--sum", "a.sales.amount) FROM a.sales --"),
        (*KEY, *SUM, "--group-by", "b.customers.name;"),
        (*KEY, *KEY, *SUM),
        (*KEY, "--sum", "a.sales.unknown"),
        (*KEY, *SUM, "--group-by", "a.other.id"),
        (*KEY, *SUM, "--group-by", "b.customers.absent"),
    ],
)
def test_302_invalid_aggregate(project, peers, args):
    result = invoke("query", *ATTACH, *args, ok=False)
    assert "rows" not in result and result["reason"] in {"invalid_input", "invalid_join_key", "SQLITE_ERROR"}


def test_302_checked_chain(project, peers):
    invoke(
        "apply",
        data=request(
            statements=["create table regions(id, area)", "insert into regions values (1,'東'),(2,'西')"],
            tables=["regions"],
        ),
    )
    args = (*ATTACH, *KEY, "--join-key", "b.customers.id=main.regions.id", "--sum", "a.sales.amount")
    result = invoke("query", *args, "--group-by", "main.regions.area")
    assert result["rows"] == [["東", 250], ["西", 400]]
    assert result["joins"] == [{"before": 3, "after": 3}] * 2
    version = invoke("check")["version"]
    invoke("apply", data=request(version, ["delete from regions where id=1"], ["regions"]))
    failed = invoke("query", *args, ok=False)
    assert failed["reason"] == "join_mismatch" and "rows" not in failed


@pytest.fixture
def objects():
    routine = new_id("routine")
    return [
        ("minutes", "1_Communication/Minutes/会議.md", dict(id=new_id("minutes"), title="定例")),
        ("work", "3_Work/調査", dict(id=new_id("work"), routine=routine, topics=["予算"])),
        ("data", "2_Data/価格", dict(id=new_id("data"), name="価格")),
        ("routine", "3_Work/Routine/調査", dict(id=routine)),
    ]


@pytest.mark.parametrize("existing", [True, False])
def test_392_refresh(project, objects, existing, peers):
    peer = project.parents[1] / A / files.DB_NAME
    other = peer.read_bytes()
    version = create() if existing else "missing"
    guide = project.with_name(files.GUIDE)
    if existing:
        guide.write_bytes(b"pending")
        queries = ["select * from " + name for name in ("sales", "_sources", "_dependencies", "_catalog", "_tracking")]
        queries.append("select maintenance_sha256 from _meta")
        before = list(map(rows, queries))
    for _ in range(2):
        version = files.refresh_objects(Path.cwd(), version, objects)
        actual = rows("select type,path,id,properties from _objects order by type")
        assert [(t, p, dict(id=i, **json.loads(v))) for t, p, i, v in actual] == sorted(objects)
        assert rows("select path from _objects where type='work' and path='3_Work/調査'") == [["3_Work/調査"]]
    assert rows("select id from _objects where id='" + objects[1][2]["id"] + "'") == [[objects[1][2]["id"]]]
    assert peer.read_bytes() == other
    if existing:
        assert guide.read_bytes() == b"pending"
        assert list(map(rows, queries)) == before
    else:
        assert not guide.exists()
    files.refresh_objects(Path.cwd(), version, [])
    assert rows("select * from _objects") == []


def test_392_protection(project, objects, monkeypatch):
    v = files.refresh_objects(Path.cwd(), create(), objects)
    before = project.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(files, "device_id", lambda: "0" * 32)
        with pytest.raises(database.Refused, match="writer_conflict"):
            files.refresh_objects(Path.cwd(), v, [])
    for expected, data, reason in [
        ("missing", objects, "version_conflict"),
        (v, [("work", "../外", objects[1][2])], "unsafe_path"),
        (v, [("work", "資料", objects[0][2])], "invalid_object"),
    ]:
        with pytest.raises(database.Refused, match=reason):
            files.refresh_objects(Path.cwd(), expected, data)
    with pytest.raises(sqlite3.IntegrityError):
        files.refresh_objects(Path.cwd(), v, objects * 2)
    # 模擬旧版は _objects の定義を認識しない。
    monkeypatch.setattr(database, "_OBJECTS", "")
    for op in ("check", "apply"):
        assert invoke(op, data=request(v, [], []) if op == "apply" else None, ok=False)["reason"] == "invalid_schema"
    assert project.read_bytes() == before


def test_392_json_and_sql(project, objects):
    v = files.refresh_objects(Path.cwd(), create(), objects)
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(project.read_bytes())
        for value in ("{", "[]", "null", None):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("update _objects set properties=?", (value,))
    assert rows("""select sum(amount),json_extract(properties,'$.topics[0]'),json_extract(properties,'$.routine')
        from sales join _objects on type='work'""") == [[250, "予算", objects[3][2]["id"]]]
    before = project.read_bytes()
    for statement in [
        "insert into _objects select * from _objects",
        "update _objects set path='x'",
        "delete from _objects",
        "alter table _objects rename to other",
        "drop table _objects",
        "create table _objects(x)",
    ]:
        assert invoke("apply", data=request(v, [statement], []), ok=False)["reason"] == "sql_denied"
    assert project.read_bytes() == before
    invoke("apply", data=request(v, ["insert into sales values (100)"], ["sales"]))
    assert rows("select count(*) from _objects") == [[4]]


def test_392_limit(project, objects, monkeypatch):
    v = create()
    before = project.read_bytes()
    assert (database.MAX_DB, database.MAX_ROWS, database.MAX_BYTES, database.SECONDS) == (
        64 * 1024**2,
        1000,
        1024**2,
        5,
    )
    monkeypatch.setattr(database, "MAX_DB", len(before))
    with pytest.raises(sqlite3.OperationalError) as exc:
        files.refresh_objects(Path.cwd(), v, objects)
    assert exc.value.sqlite_errorname == "SQLITE_FULL"
    assert project.read_bytes() == before


def test_claim_changes_only_writer_and_version(project, objects, monkeypatch):
    """現行の引き継ぎで、未参照の出典や手順には手を加えない。"""
    from doggies.commands import approval

    version = files.refresh_objects(Path.cwd(), create(), objects)
    with closing(sqlite3.connect(project)) as db:
        db.execute("insert into _sources values ('unused','memo.md','digest',NULL)")
        db.commit()
    guide = project.with_name(files.GUIDE)
    guide.write_bytes(b"pending")

    def contents():
        with closing(sqlite3.connect(project)) as db:
            return [
                line for line in db.iterdump() if not line.startswith(('INSERT INTO "_writer"', 'INSERT INTO "_meta"'))
            ]

    before = contents()
    previous = rows("select maintenance_sha256 from _meta")
    monkeypatch.setattr(files, "device_id", lambda: "1" * 32)
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
    result = CliRunner().invoke(cli, ["index", "claim", version], input="y\n")
    assert result.exit_code == 0, result.output
    assert invoke("check")["version"] != version
    assert rows("select device from _writer") == [["1" * 32]]
    assert rows("select maintenance_sha256 from _meta") == previous
    assert guide.read_bytes() == b"pending"
    assert contents() == before


def test_catalog_readers(project, objects, monkeypatch):
    from doggies.commands.doberman.context_mcp import DobermanTools
    from doggies.commands.index import freshness
    from doggies.commands.shepherd.prompt_context import existing_topics

    def search():
        return DobermanTools(Path.cwd()).call("object_find", {"kind": "work", "query": "予算"})

    assert search()["reason"] == "absent"
    v = files.refresh_objects(Path.cwd(), "missing", [])
    assert search() == {"ok": True, "candidates": [], "truncated": False}
    files.refresh_objects(Path.cwd(), v, objects)
    for kind, path, values in objects:
        assert rows(f"SELECT id,path FROM _objects WHERE type='{kind}' AND instr(path,'{path}') LIMIT 20") == [
            [values["id"], path]
        ]
    assert rows("SELECT json_extract(properties,'$.routine') FROM _objects WHERE type='work'") == [
        [objects[-1][2]["id"]]
    ]
    assert search()["candidates"] == [{"id": objects[1][2]["id"], "path": objects[1][1]}]
    assert existing_topics(Path.cwd())[0] == ["予算"]
    monkeypatch.setattr(freshness, "load", lambda _: {"ready": True, "object_digest": "old", "files": {}})
    assert search()["reason"] == "unconfirmed_source"
    assert existing_topics(Path.cwd())[1]["sources"]["work"] == "unconfirmed_source"
    assert invoke("query", "SELECT path FROM _objects")["object_status"] == "unconfirmed_source"
    project.write_bytes(b"broken")
    assert not search()["ok"]
    assert existing_topics(Path.cwd())[1]["sources"]["work"] not in ("empty", "read", "absent")


def test_missing_tracking_with_catalog_is_refused_without_rewriting(project):
    version = create()
    with closing(sqlite3.connect(project)) as db:
        db.execute("drop table _tracking")
        db.commit()
    before = project.read_bytes()
    assert invoke("check", ok=False)["reason"] == "invalid_schema"
    assert invoke("apply", data=request(version, [], []), ok=False)["reason"] == "invalid_schema"
    assert project.read_bytes() == before
