"""手動の個人索引。AI の回答だけを固定して目的の採否から再構築まで確認する。"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from openpyxl import Workbook

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import approval
from doggies.commands.conversation_history import history_reldir
from doggies.commands.doberman import index_proposal, doctor
from doggies.commands.index import files
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.services import confinement
from tests.commands.doberman_helpers import _install_fakes, run_one

MINUTES = "1_Communication/Minutes/会議.md"
OLD = "2_Data/旧版.xlsx"
NEW = "2_Data/訂正版.xlsx"
ARGS = ["承認の根拠", "--source", MINUTES, "--source", OLD, "--source", NEW]
FOLDER = files.ROOT / "tester@local"
DB = FOLDER / files.DB_NAME
GUIDE = FOLDER / files.GUIDE


def invoke(*args, answers="y\n", ok=True):
    result = CliRunner().invoke(cli, ["doberman", "index", *args], input=answers)
    assert result.exit_code == (0 if ok else 1), (result.output, result.exception)
    return result.output


def query(sql):
    result = CliRunner().invoke(cli, ["index", "query", sql])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["rows"]


def write_book(path, value):
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "試算"
    sheet["B2"] = value
    sheet["C3"] = 999
    book.save(path)
    book.close()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(files, "owner_name", lambda: "tester@local")
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
    # キーコンテクストに本文があり、自動反映は要らない（Issue #312。時期の判定だけを見る）
    Path("0_KeyContext").mkdir()
    for name in ("charter.md", "stakeholders.md"):
        Path("0_KeyContext", name).write_text("# 既存\n", encoding="utf8")
    Path(MINUTES).parent.mkdir(parents=True)
    Path(MINUTES).write_text("4月 提案 A's\n5月 承認 旧版.xlsx（試算!B2）を使用した。\n6月 延期\n", encoding="utf8")
    Path(OLD).parent.mkdir()
    write_book(OLD, 120)
    write_book(NEW, 135)
    proposal: dict = dict(
        example="5月の承認",
        rule="延期・訂正は別に記録",
        conflict="",
        ddl=[
            "CREATE TABLE personal_evidence(source TEXT,position TEXT,label TEXT,value TEXT,"
            "PRIMARY KEY(source,position))",
            "CREATE INDEX by_label ON personal_evidence(label)",
            "CREATE VIEW personal_links AS SELECT value AS amount FROM personal_evidence WHERE label='旧版'",
        ],
        catalog=[
            dict(name=name, description="承認", documentation="原本の行またはセル", sources=[MINUTES, OLD, NEW])
            for name in ["personal_evidence", "personal_links"]
        ],
        inserts=[],
    )

    def generate(*args):
        sources = json.loads(args[2])["資料"]
        for entry in proposal["catalog"]:
            entry["sources"] = list(sources)
        result = []
        for path, values in sources.items():
            for pos, value in values.items():
                if pos == "試算!C3":
                    continue
                label = {"L1": "提案", "L2": "承認", "L3": "延期"}.get(
                    pos, {"旧版.xlsx": "旧版", "訂正版.xlsx": "訂正"}.get(Path(path).name, "実績")
                )
                items = ",".join("'" + v.replace("'", "''") + "'" for v in [path, pos, label, value])
                result.append(f"INSERT INTO personal_evidence VALUES ({items})")
        proposal["inserts"] = result
        return proposal

    monkeypatch.setattr(index_proposal, "propose", generate)
    return proposal


def test_ac1_patrol_and_chat(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(index_proposal, "propose", lambda *a: pytest.fail("自動で提案した"))
    result = CliRunner().invoke(cli, ["doberman", "patrol", ".", "--due", "--json"])
    assert result.exit_code == 0, result.output
    be = _install_fakes(monkeypatch)
    run_one(tmp_path, "こんにちは")
    assert be.received_prompt
    assert not list(tmp_path.rglob(files.DB_NAME))
    assert "catchup" not in capsys.readouterr().out


def test_ac2_adopt_only_after_review(project, monkeypatch):
    assert "見送り" in invoke(*ARGS, answers="n\n")
    assert not FOLDER.exists()
    assert "公開しました" in invoke(*ARGS)
    assert set(FOLDER.iterdir()) == {DB, GUIDE}
    assert query("select amount from personal_links") == [["120"]]
    assert query("select value from personal_evidence where label='提案'") == [["4月 提案 A's"]]
    monkeypatch.setattr(index_proposal, "propose", lambda *a: pytest.fail("再提案した"))
    assert "personal_evidence" in invoke("承認の根拠")
    assert "見送り" in invoke(*ARGS, answers="n\n")


def test_ac3_changed_source(project, monkeypatch):
    invoke(*ARGS)
    before = DB.read_bytes(), GUIDE.read_bytes()

    def changed(*args):
        write_book(OLD, 999)
        return project

    monkeypatch.setattr(index_proposal, "propose", changed)
    assert "source_changed" in invoke(*ARGS, answers="y\ny\ny\n", ok=False)
    assert before == (DB.read_bytes(), GUIDE.read_bytes())


def cite(table, source, position, *options, reason=None):
    version = query("select version from _meta")[0][0]
    args = ["index", "cite", table, version, source, position, *options]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == (1 if reason else 0), (result.output, result.exception)
    response = json.loads(result.stdout)
    if reason:
        assert response == {"ok": False, "reason": reason}
    else:
        assert response["ok"] and response["version"] == version
    return response


@pytest.mark.parametrize(
    "line",
    ["参照した。ただし採用しなかった。", "採用を見送った。", "使用したが撤回。", "使用した。\n後日訂正", "", "を確認"],
)
def test_cite_only_one_position(project, line):
    Path(MINUTES).write_text("会議\n旧版.xlsx（試算!B2）" + line, encoding="utf-8")
    invoke(*ARGS)
    row = cite("personal_links", MINUTES, "L2")
    assert row["value"] == Path(MINUTES).read_text(encoding="utf-8").splitlines()[1]
    cell = cite("personal_links", OLD, "試算!B2")
    assert cell["value"] == "120" and "amount" not in row and "amount" not in cell
    cite("personal_links", OLD, "試算!Z9", reason="invalid_location")
    result = CliRunner().invoke(cli, ["index", "cite", "personal_links", row["version"], MINUTES, "L2", "--book", OLD])
    assert result.exit_code == 2 and "--book" in result.output


def test_ac4_rebuild(project):
    invoke(*ARGS)
    original = (
        GUIDE.read_text(encoding="utf-8")
        + "訂正を残す\n```sql\nSELECT count(*)=1 FROM personal_evidence WHERE label='訂正'\n```\n"
    )
    GUIDE.write_text(original, encoding="utf-8", newline="")
    DB.unlink()
    invoke("--rebuild")
    assert GUIDE.read_text(encoding="utf-8") == original
    before = DB.read_bytes()
    GUIDE.write_text(original.replace("count(*)=1", "count(*)=2"), encoding="utf-8", newline="")
    assert "correction_conflict" in invoke("--rebuild", ok=False)
    assert DB.read_bytes() == before
    write_book(OLD, 700)
    assert "unrecoverable" in invoke("--rebuild", ok=False)


def test_ac5_limits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(files, "owner_name", lambda: "tester@local")
    secret = "private_299"
    path = Path("試験.md")
    path.write_bytes(b"x" * (index_proposal.MAX_INPUT + 1))
    assert "input_limit" in invoke(secret, "--source", path.name, ok=False)
    path.write_text(secret, encoding="utf-8")
    folder = tmp_path / "session"
    folder.mkdir()

    async def fake(*args):
        return TurnResult("", "", metrics=TurnMetrics(output_tokens=index_proposal.MAX_TOKENS + 1))

    def launch(argv, **kwargs):
        assert secret not in str(argv)
        with monkeypatch.context() as child:
            child.setenv("TMP", str(folder))
            child.setattr(confinement, "is_confined", lambda: True)
            index_proposal.child(tmp_path, "claude")
        return 0

    monkeypatch.setattr(index_proposal, "_ask", fake)
    monkeypatch.setattr(confinement, "conversation_session_tmp", lambda key: folder)
    monkeypatch.setattr(confinement, "reexec_confined", launch)
    assert "ai_limit" in invoke(secret, "--source", path.name, ok=False)
    assert not folder.exists() and not FOLDER.exists()
    logs = list((project_logs(tmp_path) / "doberman").glob("*-index*"))
    reasons = [reason for log in logs for reason in doctor.inspect_run(tmp_path, log)["failures"]]
    assert {"input_limit", "ai_limit"} <= set(reasons)
    assert all(secret not in p.read_text(encoding="utf8") for log in logs for p in log.glob("*.json*"))


def test_handwritten_guide_and_failed_database_replacement(project, monkeypatch):
    invoke(*ARGS)
    old = DB.read_bytes()
    edited = GUIDE.read_bytes() + "利用者の訂正\n".encode()
    GUIDE.write_bytes(edited)
    assert "見送り" in invoke(*ARGS, answers="y\nn\n")
    assert GUIDE.read_bytes() == edited and DB.read_bytes() == old
    replace = files.pinned_files.replace_file

    def fail(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise PermissionError()
        replace(directory, fd, name, data, **kwargs)

    revised = ["新用途", *ARGS[1:]]
    with monkeypatch.context() as patch:
        patch.setattr(files.pinned_files, "replace_file", fail)
        assert "index_failed" in invoke(*revised, answers="y\ny\ny\n", ok=False)
    assert DB.read_bytes() == old and GUIDE.read_bytes() == edited
    assert "未反映" in invoke()
    invoke("--rebuild")
    assert "未反映" not in invoke()


def test_competing_guide(project, monkeypatch):
    invoke(*ARGS)
    old = DB.read_bytes()

    def edit(*args):
        GUIDE.write_bytes(b"revised")
        return project

    monkeypatch.setattr(index_proposal, "propose", edit)
    assert "version_conflict" in invoke(*ARGS, answers="y\ny\ny\n", ok=False)
    assert GUIDE.read_bytes() == b"revised" and DB.read_bytes() == old


def test_reject_outside_and_hidden_worker(project):
    assert "unsafe_path" in invoke("目的", "--source", "../a.md", ok=False)
    assert "unsafe_path" in invoke("目的", "--source", ".doggies/a.md", ok=False)
    assert CliRunner().invoke(cli, ["doberman", "index", "--worker", "--backend", "claude"]).exit_code == 2
    assert not FOLDER.exists()


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM personal_evidence",
        "DROP TABLE personal_evidence",
        "INSERT INTO _meta VALUES(1,1,1,1,1)",
        "ATTACH ':memory:' AS x",
        "CREATE TABLE bad(a)",
        "INSERT INTO personal_evidence SELECT * FROM _catalog",
        "INSERT INTO missing VALUES (1)",
    ],
)
def test_design_denies_other_operations(project, monkeypatch, sql):
    invoke(*ARGS)
    before = DB.read_bytes(), GUIDE.read_bytes()
    project["inserts"].append(sql)
    monkeypatch.setattr(index_proposal, "propose", lambda *a: project)
    invoke("--rebuild", ok=False)
    assert (DB.read_bytes(), GUIDE.read_bytes()) == before


@pytest.mark.parametrize("fields", ["旧価格,新価格,承認日", "部門,役職,発令日", "要件,決定,依存先"])
def test_relations(project, monkeypatch, fields):
    project.update(
        ddl=[
            f"CREATE TABLE facts(id PRIMARY KEY,{fields})",
            "CREATE TABLE links(id REFERENCES facts, ref, PRIMARY KEY(id,ref))",
            "CREATE INDEX lookup ON links(ref)",
            "CREATE VIEW related AS SELECT * FROM links JOIN facts USING(id)",
        ],
        inserts=["INSERT INTO links VALUES(1,2)", "INSERT INTO facts VALUES(1,2,3,4)"],
        catalog=[
            dict(name=n, description=n, documentation=fields, sources=[MINUTES, OLD, NEW])
            for n in ["facts", "links", "related"]
        ],
    )
    monkeypatch.setattr(index_proposal, "propose", lambda *a: project)
    invoke(*ARGS)
    assert query("SELECT * FROM related") == [[1, 2, 2, 3, 4]]
    assert len(query("SELECT * FROM _dependencies")) == 9
    invoke("--rebuild")
    project["catalog"][2]["sources"] = []
    assert "invalid_proposal" in invoke("--rebuild", ok=False)


def test_unsupported_guide_is_refused_without_replacing_it(project):
    FOLDER.mkdir(parents=True)
    old = b"# title\n\n<!-- doggies:index:2 -->\n# manual"
    GUIDE.write_bytes(old)
    assert "invalid_guide" in invoke("--rebuild", ok=False)
    files.apply(
        Path.cwd(),
        files.owner_name(),
        dict(
            expected="missing",
            sql=["CREATE TABLE personal_evidence(v)", "INSERT INTO personal_evidence VALUES (7)"],
            catalog=dict(personal_evidence=dict(description="旧版", documentation="旧版", sources=[OLD])),
        ),
    )
    before = DB.read_bytes()
    assert "invalid_guide" in invoke("--refresh", ok=False)
    assert "invalid_guide" in invoke(*ARGS, answers="y\n", ok=False)
    assert query("SELECT * FROM personal_evidence") == [[7]]
    assert (DB.read_bytes(), GUIDE.read_bytes()) == (before, old)
    from doggies.utils.object_id import new_id

    tag = dict(id=new_id("minutes"), title="定例")
    version = query("SELECT version FROM _meta")[0][0]
    for title in ("定例", "改訂"):
        version = files.refresh_objects(Path.cwd(), version, [("minutes", MINUTES, dict(tag, title=title))])
    assert query("SELECT json_extract(properties,'$.title') FROM _objects") == [["改訂"]]
    assert query("SELECT * FROM personal_evidence") == [[7]] and GUIDE.read_bytes() == old


SCOPE = ["--scope", "1_Communication/Minutes", "--scope", "2_Data"]


def observe() -> dict:
    from doggies.commands.doberman import patrol_sources
    from doggies.commands.index import freshness

    stamps = patrol_sources.snapshot(Path.cwd(), "minutes") | patrol_sources.snapshot(Path.cwd(), "data")
    document = dict(checked_at="2026-12-18T11:00:00+09:00", files=stamps)
    files.pinned_files.publish_document(Path.cwd(), freshness.DIRECTORY, freshness.OBSERVATION, document)
    return document


def tables():
    result = CliRunner().invoke(cli, ["index", "query", "SELECT 1"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["tables"]


def test_301_ac1_recent(project, monkeypatch, tmp_path):
    from doggies.commands.doberman import patrol_sources, patrol_all
    from doggies.commands.session_lock import acquire_patrol_lock
    from tests.commands.test_doberman_patrol_all import _invoke

    invoke(*ARGS, *SCOPE)
    with monkeypatch.context() as patch:
        patch.setattr(files, "owner_name", lambda: "other@local")
        invoke(*ARGS, *SCOPE)
        other = files.ROOT / "other@local" / files.DB_NAME
        write_book(NEW, 151)
        for target in patrol_all.TARGETS:
            files.pinned_files.publish_document(
                tmp_path,
                patrol_all.LEDGER_RELDIR / "patrol-sources",
                target + ".json",
                patrol_sources.snapshot(tmp_path, target),
            )
        assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
        assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["151"]]
        before = other.read_bytes()
    generate = index_proposal.propose
    calls = []

    def propose(*args):
        with acquire_patrol_lock(tmp_path):
            calls.append(1)
            return generate(*args)

    monkeypatch.setattr(index_proposal, "propose", propose)
    monkeypatch.setattr(patrol_sources, "snapshot", lambda *args: pytest.fail("再走査"))
    assert tables()["personal_evidence"]["pending"] == [NEW]
    when = tables()["personal_evidence"]["checked_at"]
    for _ in range(2):
        assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
        assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["151"]]
        assert tables()["personal_evidence"]["checked_at"] == when
    assert calls == [1] and other.read_bytes() == before


def test_301_ac2_ac6(project, monkeypatch):
    invoke(*ARGS, *SCOPE)
    new = "2_Data/翌月.xlsx"
    write_book(new, 222)
    write_book(NEW, 160)
    Path("2_Data/外部.txt").write_text("対象外", encoding="utf-8")

    observe()
    invoke("--refresh")
    assert query("SELECT value FROM personal_evidence WHERE label='実績'") == [["222"]]
    assert query("SELECT amount FROM personal_links") == [["120"]]
    assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["160"]]
    assert query("SELECT value FROM personal_evidence WHERE label='延期'") == [["6月 延期"]]
    assert "外部.txt" not in GUIDE.read_text(encoding="utf-8")
    rows = query("SELECT * FROM personal_evidence")
    DB.unlink()
    invoke("--rebuild")
    assert query("SELECT * FROM personal_evidence") == rows
    assert tables()["personal_links"]["freshness"] == "fresh"


def test_301_ac3(project, monkeypatch):
    from doggies.commands.index import freshness

    invoke(*ARGS, *SCOPE)
    assert tables()["personal_evidence"]["freshness"] == "unknown"
    doc = observe()
    assert tables()["personal_evidence"]["freshness"] == "fresh"
    old = tables()["personal_evidence"]["updated_at"]
    monkeypatch.setattr(files, "read_source", lambda *a: pytest.fail("原本の読み直し"))
    for stamp in ([], [-1]):
        doc["files"][OLD] = stamp
        files.pinned_files.publish_document(Path.cwd(), freshness.DIRECTORY, freshness.OBSERVATION, doc)
        assert tables()["personal_evidence"]["freshness"] == "unknown"
    doc["files"][NEW][1] += 1
    files.pinned_files.publish_document(Path.cwd(), freshness.DIRECTORY, freshness.OBSERVATION, doc)
    assert tables()["personal_evidence"] == dict(
        freshness="stale", checked_at=doc["checked_at"], updated_at=old, pending=[NEW], unconfirmed=[OLD]
    )


def test_301_ac4(project, monkeypatch):
    invoke(*ARGS, *SCOPE)
    before = DB.read_bytes(), GUIDE.read_bytes()
    write_book(NEW, 111)
    doc = observe()
    original = files.pinned_files.replace_file

    def fail(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise PermissionError()
        original(directory, fd, name, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(files.pinned_files, "replace_file", fail)
        assert "index_failed" in invoke("--refresh", ok=False)
    assert (DB.read_bytes(), GUIDE.read_bytes()) == before
    assert tables()["personal_evidence"]["pending"] == [NEW]
    invoke("--refresh")
    assert tables()["personal_evidence"]["freshness"] == "fresh"
    assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["111"]]
    from doggies.commands.index import freshness

    assert freshness.load(Path.cwd()) == doc


@pytest.mark.parametrize("case", ["手動", "定義", "追記", "表", "上限", "旧版", "削除"])
def test_301_ac5_ac6_ac7(project, case):
    import sqlite3

    invoke(*ARGS, *([] if case == "手動" else SCOPE))
    write_book(NEW, 999)
    if case == "定義":
        project["ddl"].append("CREATE TABLE extra(v)")
    if case == "追記":
        GUIDE.write_text(GUIDE.read_text(encoding="utf-8") + "追記", encoding="utf-8", newline="")
    if case == "表":
        with sqlite3.connect(DB) as db:
            db.execute("UPDATE personal_evidence SET label='手修正'")
        db.close()
    if case == "上限":
        for n in range(32):
            Path(f"2_Data/{n}.xlsx").touch()
    if case == "旧版":
        write_book(OLD, 200)
        project["conflict"] = "版が不明"
    if case == "削除":
        Path(OLD).unlink()
    before = DB.read_bytes(), GUIDE.read_bytes()
    observe()
    invoke("--refresh", ok=case == "手動")
    assert (DB.read_bytes(), GUIDE.read_bytes()) == before


@pytest.mark.parametrize("count", [1, 2])
def test_301_ac7_move(project, count):
    from doggies.utils.object_id import new_id

    tag = f"---\nid: {new_id('data')}\n---\n"
    Path("2_Data/TAG.md").write_text(tag, encoding="utf-8")
    invoke(*ARGS, *SCOPE)
    before = DB.read_bytes()
    for n in range(count):
        folder = Path(f"2_Data/{n}")
        folder.mkdir()
        (folder / "TAG.md").write_text(tag, encoding="utf-8")
        (folder / Path(NEW).name).write_bytes(Path(NEW).read_bytes())
    Path(NEW).unlink()
    observe()
    invoke("--refresh", ok=count == 1)
    if count == 1:
        assert query("SELECT source FROM personal_evidence WHERE label='訂正'") == [["2_Data/0/訂正版.xlsx"]]
    else:
        assert DB.read_bytes() == before


@pytest.mark.parametrize("outcome", ["done", "unfinished", "failed", "rejected"])
def test_301_ac1_ac5_completion(project, tmp_path, monkeypatch, outcome):
    from doggies.commands.doberman import patrol_all

    invoke(*ARGS, *SCOPE)
    before = DB.read_bytes()
    write_book(NEW, 155)

    def finish(root, log, targets, *args, **kwargs):
        entry = dict(
            state="rejected" if outcome == "rejected" else "done", remaining=0, failed=int(outcome == "failed")
        )
        patrol_all._write(
            root,
            log,
            dict(outcome="unfinished" if outcome == "unfinished" else "done", targets={t: entry for t in targets}),
        )
        return int(outcome == "unfinished")

    monkeypatch.setattr(patrol_all, "_run", finish)
    assert patrol_all.run_all(str(tmp_path), auto=True, backend_name="claude", json_output=True) == int(
        outcome == "unfinished"
    )
    assert (DB.read_bytes() != before) == (outcome == "done")


def test_301_ac3_independent_tables(project):
    from doggies.commands.index import freshness

    invoke(*ARGS, *SCOPE)
    sources = {"minutes": MINUTES, "approved": OLD, "revised": NEW}
    files.apply(
        Path.cwd(),
        files.owner_name(),
        dict(
            expected=query("SELECT version FROM _meta")[0][0],
            sql=[f"CREATE TABLE {name}(v)" for name in sources],
            catalog={n: dict(description=n, documentation=n, sources=[p]) for n, p in sources.items()},
        ),
    )
    doc = observe()
    doc["files"][NEW][1] += 1
    doc["files"][OLD] = [-1]
    files.pinned_files.publish_document(Path.cwd(), freshness.DIRECTORY, freshness.OBSERVATION, doc)
    result = tables()
    assert [result[n]["freshness"] for n in sources] == ["fresh", "unknown", "stale"]


def test_301_ac6_manual_edit_during_extraction(project, monkeypatch):
    import sqlite3

    invoke(*ARGS, *SCOPE)
    write_book(NEW, 999)
    observe()

    def edit(*args):
        with sqlite3.connect(DB) as db:
            db.execute("UPDATE personal_evidence SET label='手修正'")
        db.close()
        return project

    monkeypatch.setattr(index_proposal, "propose", edit)
    assert "version_conflict" in invoke("--refresh", ok=False)
    assert query("SELECT DISTINCT label FROM personal_evidence") == [["手修正"]]


def test_301_observation_write_failure(project, tmp_path, monkeypatch):
    from doggies.commands.doberman import patrol_all
    from doggies.commands.index import freshness
    from tests.commands.test_doberman_patrol_all import _invoke

    invoke(*ARGS, *SCOPE)
    observe()
    before = DB.read_bytes()
    original = files.pinned_files.publish_document

    def fail(root, folder, name, value, **kwargs):
        if name == freshness.OBSERVATION:
            raise PermissionError()
        original(root, folder, name, value, **kwargs)

    monkeypatch.setattr(files.pinned_files, "publish_document", fail)
    monkeypatch.setattr(patrol_all, "_changed", lambda *a: False)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    assert tables()["personal_evidence"]["freshness"] == "unknown"
    assert "unconfirmed_source" in invoke("--refresh", ok=False)
    assert DB.read_bytes() == before


@pytest.mark.parametrize("manual", [True, False])
def test_301_interrupted_guide(project, monkeypatch, manual):
    invoke(*ARGS, *SCOPE)
    old = DB.read_bytes()
    write_book(NEW, 188)
    observe()
    original = files.pinned_files.replace_file

    def crash(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise SystemExit(77)
        original(directory, fd, name, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(files.pinned_files, "replace_file", crash)
        result = CliRunner().invoke(cli, ["doberman", "index", "--refresh"])
        assert result.exit_code == 77
    assert DB.read_bytes() == old and "未反映" in invoke()
    if manual:
        edited = GUIDE.read_bytes() + b"\n# note"
        GUIDE.write_bytes(edited)
        assert "name_conflict" in invoke("--refresh", ok=False)
        assert GUIDE.read_bytes() == edited and DB.read_bytes() == old
    else:
        invoke("--refresh")
        assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["188"]]
        assert "未反映" not in invoke()
        assert not (FOLDER / "index-recovery.json").exists()


def test_302_rebuild_without_peer(project, monkeypatch):
    invoke(*ARGS)
    before = query("select * from personal_evidence")
    with monkeypatch.context() as patch:
        patch.setattr(files, "owner_name", lambda: "peer@local")
        invoke(*ARGS)
    peer = files.ROOT / "peer@local" / files.DB_NAME
    sql = ["index", "query", "--attach", "peer@local=p", "select * from p.personal_evidence"]
    assert CliRunner().invoke(cli, sql).exit_code == 0
    peer.rename(peer.with_suffix(".bak"))
    DB.unlink()
    invoke("--rebuild")
    assert query("select * from personal_evidence") == before
    failure = CliRunner().invoke(cli, sql)
    assert failure.exit_code == 1 and json.loads(failure.output)["databases"][1]["reason"] == "missing"


def _journal(root, now, chat, turn, prompt="売上の推移", **fields):
    """Husky の会話の履歴（1 会話 1 JSONL、Issue #384）に 1 行足す。"""
    from doggies.commands.doberman import index_candidates as candidates

    folder = root / history_reldir(candidates.RESEARCH_DOG)
    folder.mkdir(parents=True, exist_ok=True)
    line = dict(
        run_id=f"tk1-{turn:032x}",
        at=now.isoformat(),
        outcome="completed",
        prompt=prompt,
        reply="犬の返答だけにある秘密",
    )
    line |= fields
    with (folder / f"sk1-{chat:032x}.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(line, ensure_ascii=False) + "\n")


def _idea(purpose="売上月報", gap="期間が不足", refs=()):
    return dict(
        purpose=purpose, turns=[0, 1, 2, 3, 4, 5, 99, -1, 0], tables=list(refs), gap=gap, example="月ごとの合計"
    )


@pytest.fixture
def discovery(tmp_path, project, monkeypatch):
    from datetime import datetime, timezone, timedelta
    from unittest.mock import Mock
    from doggies.commands.doberman import index_candidates as candidates
    from doggies.commands.doberman import index_refresh

    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    log = Mock()
    calls = []
    ideas = [_idea()]

    def propose(root, backend, prompt, runlog):
        data = json.loads(prompt)
        if "候補探索" in data:
            calls.append(data)
            return dict(candidates=ideas)
        return project

    monkeypatch.setattr(index_proposal, "propose", propose)
    monkeypatch.setattr(candidates, "_now", lambda: now)

    def patrol():
        index_refresh.automatic(tmp_path, "claude", log)
        return candidates._load(tmp_path, files.owner_name())["pending"]

    for i in range(3):
        _journal(tmp_path, now - timedelta(days=i + 1), i, i, f"機密の調査{i}社")
    return now, calls, ideas, patrol, log


def test_303_distinct_and_filtered(tmp_path, discovery):
    from datetime import timedelta

    from doggies.commands.doberman import index_candidates as candidates

    now, calls, ideas, patrol, log = discovery
    # 準備の会話 1・2 を外し、同じ会話 0 の依頼が 3 件あっても 1 会話と数える
    for i in (1, 2):
        (tmp_path / history_reldir(candidates.RESEARCH_DOG) / f"sk1-{i:032x}.jsonl").unlink()
        _journal(tmp_path, now, 0, i)
    _journal(tmp_path, now, 3, 3, "よろしくお願いします")
    _journal(tmp_path, now, 4, 4, outcome="stopped")
    _journal(tmp_path, now - timedelta(days=91), 5, 5)
    _journal(tmp_path, now + timedelta(days=1), 6, 6)
    assert not patrol() and not calls
    _journal(tmp_path, now, 1, 7, "顧客別の売上")
    _journal(tmp_path, now, 2, 8, "今月の売上順位")
    ideas[:] = [_idea(str(i)) for i in range(5)]
    pending = patrol()
    assert len(pending) == 3 and all(len(item["chats"]) == 3 for item in pending)
    assert len(calls[0]["候補探索"]) == 5
    assert "犬の返答" not in str(calls)
    assert "売上順位" not in str(log.mock_calls)
    output = invoke(answers="0\n")
    assert "本人の発言とは限りません" in output and "3会話" in output and "2026-12-20" in output
    assert not FOLDER.exists()


def test_303_catalog_and_missing_peer(tmp_path, discovery, monkeypatch):
    now, calls, ideas, patrol, log = discovery
    invoke(*ARGS)
    with monkeypatch.context() as m:
        m.setattr(files, "owner_name", lambda: "other@local")
        invoke(*ARGS)
    (files.ROOT / "missing@local").mkdir()
    ideas[:] = [
        _idea("既存", "", [0]),
        _idea("組合せ", "", [0, 2]),
        _idea("部分", "不足あり", [1]),
        _idea("捏造", "", [99]),
    ]
    pending = patrol()
    assert [item["purpose"] for item in pending] == ["部分"] and len(calls[0]["表"]) == 4
    output = invoke(answers="0\n")
    assert "1. 部分" in output and "2. " not in output
    assert "既存の表" in output and "不足あり" in output and "読めなかった索引 1 件" in output
    assert "other@local" in output and "tester@local" in output and "捏造" not in output


def test_303_per_owner_and_waiting(tmp_path, discovery, monkeypatch):
    from datetime import timedelta
    from doggies.commands.doberman import index_candidates as candidates

    now, calls, ideas, patrol, log = discovery
    assert patrol()
    assert patrol() and len(calls) == 1
    invoke(answers="1\ny\n")
    assert not patrol() and len(calls) == 1
    with monkeypatch.context() as m:
        m.setattr(files, "owner_name", lambda: "other@local")
        assert patrol()
    monkeypatch.setattr(candidates, "_now", lambda: now + timedelta(days=3))
    for i in (3, 4, 0):
        _journal(tmp_path, now + timedelta(days=1), i, 10 + i)
    assert not patrol()
    _journal(tmp_path, now + timedelta(days=2), 5, 15)
    with monkeypatch.context() as m:
        m.setattr(candidates.context_proposals, "sniff_status", lambda p: {"waiting": [{"kind": "tidy"}]})
        assert not patrol()
    assert len(patrol()[0]["chats"]) == 3
    assert not FOLDER.exists()


def test_303_edit_and_retry(discovery):
    from doggies.domain.doberman.personal_index import Plan

    now, calls, ideas, patrol, log = discovery
    assert patrol()
    assert "公開しました" in invoke(*ARGS[1:], answers="1\nn\n修正後の用途\ny\n")
    assert Plan.restore(GUIDE.read_bytes()).purpose == "修正後の用途"
    before = DB.read_bytes()
    assert "公開しました" not in invoke(*ARGS[1:], answers="n\n")
    assert before == DB.read_bytes()
    ideas[:] = [_idea("修正後の用途", "", [0])]
    assert not patrol() and calls[-1]["過去の用途"] == []
    assert "機密の調査" not in str(log.mock_calls)


def test_303_due_and_chat(discovery, tmp_path, monkeypatch):
    from doggies.commands.doberman import patrol_sources, patrol_all
    from tests.commands.test_doberman_patrol_all import _invoke

    _, calls, _, _, _ = discovery
    for target in patrol_all.TARGETS:
        files.pinned_files.publish_document(
            tmp_path,
            patrol_all.LEDGER_RELDIR / "patrol-sources",
            target + ".json",
            patrol_sources.snapshot(tmp_path, target),
        )
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    assert len(calls) == 1
    be = _install_fakes(monkeypatch)
    run_one(tmp_path, "索引を相談したい")
    assert be.received_prompt is not None
    assert "doggies doberman index" in be.received_prompt
    assert "機密の調査" not in be.received_prompt
    assert not FOLDER.exists()


def test_303_final_decline(discovery):
    _, _, _, patrol, _ = discovery
    assert patrol()
    assert "見送り" in invoke(*ARGS[1:], answers="1\nn\n修正後\nn\n")
    assert not patrol() and not FOLDER.exists()


def test_303_guidance_is_read_only_and_does_not_block(tmp_path, discovery):
    from doggies.commands.doberman import index_candidates as candidates

    now, calls, ideas, patrol, _ = discovery
    invoke(*ARGS)
    ideas[:] = [_idea("売上", "", [0])]
    patrol()
    ledger = candidates.ROOT / candidates._name(files.owner_name())
    before = ledger.read_bytes()
    output = invoke(answers="")
    assert "既存の表で回答" in output and "確認する番号" not in output and "1. 売上" not in output
    assert ledger.read_bytes() == before
    assert not patrol() and len(calls) == 1
    _journal(tmp_path, now, 3, 3)
    ideas[:] = [_idea("納期")]
    assert patrol()[0]["purpose"] == "納期" and len(calls) == 2


def test_303_decline_is_limited_to_same_purpose(tmp_path, discovery):
    now, _, ideas, patrol, _ = discovery
    assert patrol()
    invoke(answers="1\ny\n")
    _journal(tmp_path, now, 0, 4)
    ideas.append(_idea("納期"))
    assert [item["purpose"] for item in patrol()] == ["納期"]


def test_switch_scope(project, monkeypatch):
    invoke(*ARGS, *SCOPE)
    original = DB.read_bytes(), GUIDE.read_bytes()
    new = dict(
        example="新",
        rule="記録",
        conflict="",
        ddl=["CREATE TABLE updates(v)"],
        catalog=[dict(name="updates", description="新", documentation="行", sources=[MINUTES, OLD, NEW])],
        inserts=["INSERT INTO missing VALUES (1)"],
    )
    monkeypatch.setattr(index_proposal, "propose", lambda *args: new)
    assert "見送り" in invoke(*ARGS, *SCOPE, answers="y\nn\n")
    invoke(*ARGS, *SCOPE, answers="y\ny\ny\n", ok=False)
    assert original == (DB.read_bytes(), GUIDE.read_bytes())
    new["inserts"] = ["INSERT INTO updates VALUES (1)"]
    invoke(*ARGS, *SCOPE, answers="y\ny\ny\n")
    assert query("SELECT name FROM _tracking WHERE json_extract(state,'$.scope') IS NOT NULL") == [["updates"]]
    new["inserts"] = ["INSERT INTO updates VALUES (2)"]
    write_book(NEW, 155)
    observe()
    invoke("--refresh")
    assert query("SELECT * FROM updates") == [[2]]
    assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["135"]]
