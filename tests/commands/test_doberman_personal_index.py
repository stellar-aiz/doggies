"""手動の個人索引。AI の回答だけを固定して目的の採否から再構築まで確認する。"""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from click.testing import CliRunner
from openpyxl import Workbook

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
    proposal = dict(
        example="5月の承認では旧版の120円を使用",
        rule="原本の行と試算の対象セルを選び、訂正は別に扱う",
        definition=dict(
            grain="議事録の記述または試算の訂正",
            columns=[
                dict(kind=k, name=k, meaning=m)
                for k, m in [
                    ("label", "判断"),
                    ("unit", "単位"),
                    ("value", "原文"),
                    ("book", "試算表"),
                    ("cell", "使用したセル"),
                    ("amount", "採用金額"),
                ]
            ],
            key=["source", "position"],
            view="cell",
        ),
        rows=[
            dict(source=MINUTES, position="L1", label="提案", unit="なし", book="", cell=""),
            dict(source=MINUTES, position="L2", label="承認", unit="円", book=OLD, cell="試算!B2"),
            dict(source=MINUTES, position="L3", label="延期", unit="なし", book="", cell=""),
            dict(source=NEW, position="試算!B2", label="訂正", unit="円", book="", cell=""),
        ],
    )
    monkeypatch.setattr(index_proposal, "propose", lambda *a: proposal)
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
    assert query("select label,book,cell,amount,book_sha256 from personal_links") == [
        ["承認", OLD, "試算!B2", "120", sha256(Path(OLD).read_bytes()).hexdigest()]
    ]
    assert query("select value from personal_evidence where label='提案'") == [["4月 提案 A's"]]
    monkeypatch.setattr(index_proposal, "propose", lambda *a: pytest.fail("再提案した"))
    assert "personal_evidence" in invoke("承認の根拠")
    assert "見送り" in invoke(*ARGS, answers="n\n")


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("position", "L4", "invalid_location"),
        ("cell", "不存在!B2", "invalid_location"),
        ("cell", "試算!B3", "invalid_location"),
        ("cell", "試算!C3", "unconfirmed_link"),
        ("book", NEW, "unconfirmed_link"),
        ("position", "L3", "unconfirmed_link"),
    ],
)
def test_ac3_invalid_evidence(project, field, value, reason):
    invoke(*ARGS)
    before = DB.read_bytes(), GUIDE.read_bytes()
    project["rows"][1][field] = value
    assert reason in invoke(*ARGS, ok=False)
    assert before == (DB.read_bytes(), GUIDE.read_bytes())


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


def test_cite_confirms_the_original_cell_and_ignores_other_books(project, monkeypatch):
    # 列名は用途ごとに異なる。検索結果の値は引用に使わない。
    project["definition"]["columns"][-1]["name"] = "price"
    invoke(*ARGS)
    before = DB.read_bytes(), GUIDE.read_bytes()
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    direct = cite("personal_evidence", NEW, "試算!B2")
    assert direct["value"] == "135" and "amount" not in direct
    Path(NEW).unlink()
    args = ("personal_links", MINUTES, "L2", "--book", OLD, "--cell")
    response = cite(*args, "試算!B2")
    assert response["amount"] == "120" and response["book"] == OLD
    assert "承認" in response["value"]
    cite(*args, "試算!C3", reason="unconfirmed_link")
    cite("personal_links", MINUTES, "L2", "--cell", "試算!B2", reason="invalid_input")
    write_book(Path(OLD), 999)
    cite(*args, "試算!B2", reason="source_changed")
    Path(OLD).unlink()
    cite(*args, "試算!B2", reason="source_missing")
    assert before == (DB.read_bytes(), GUIDE.read_bytes())


def test_cite_book_without_cell_never_confirms_amount(project):
    Path(MINUTES).write_text("提案\n承認 旧版.xlsx を使用した。\n延期\n", encoding="utf8")
    project["rows"][1]["cell"] = ""
    invoke(*ARGS)
    args = ("personal_evidence", MINUTES, "L2", "--book", OLD)
    book_only = cite(*args)
    assert book_only["book"] == OLD and "amount" not in book_only
    cite(*args, "--cell", "試算!B2", reason="unconfirmed_link")
    cite("personal_evidence", MINUTES, "L1", "--book", OLD, reason="unconfirmed_link")
    Path(MINUTES).write_text("提案\n承認\n延期\n", encoding="utf8")
    cite(*args, reason="source_changed")


def test_ac4_rebuild(project, monkeypatch):
    invoke(*ARGS)
    rows = query("select * from personal_links")
    edited = GUIDE.read_bytes() + "補足は共有メモリを参照\n".encode()
    GUIDE.write_bytes(edited)
    assert "未反映" in invoke("承認の根拠")
    monkeypatch.setattr(index_proposal, "propose", lambda *a: pytest.fail("再推論した"))
    DB.unlink()
    invoke("--rebuild")
    assert GUIDE.read_bytes() == edited
    assert query("select * from personal_links") == rows
    assert query("select maintenance_sha256 from _meta") == [[sha256(edited).hexdigest()]]
    Path(OLD).unlink()
    before = DB.read_bytes()
    assert "unrecoverable" in invoke("--rebuild", ok=False)
    assert DB.read_bytes() == before


def test_ac5_limits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(files, "owner_name", lambda: "tester@local")
    secret = "private_299"
    path = Path("試験.md")
    path.write_bytes(b"x" * (index_proposal.MAX_INPUT + 1))
    assert "input_limit" in invoke(secret, "--source", path.name, ok=False)
    path.write_text(secret)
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
    logs = list((tmp_path / ".doggies/logs/doberman").glob("*-index*"))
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

    project["rule"] = "承認と訂正を別々にたどる"
    with monkeypatch.context() as patch:
        patch.setattr(files.pinned_files, "replace_file", fail)
        assert "index_failed" in invoke(*ARGS, answers="y\ny\ny\n", ok=False)
    assert DB.read_bytes() == old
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


def location_proposal():
    return dict(
        example="提案資料は会議.md にあります",
        rule="資料ごとに提案の最初の記述を採ります",
        definition=dict(
            grain="提案資料1件",
            columns=[dict(kind="value", name="title", meaning="提案の見出し")],
            key=["source"],
            view="all",
        ),
        rows=[dict(source=MINUTES, position="L1", label="", unit="")],
    )


def test_ac2_ac4_location_definition_and_rebuild(project, monkeypatch):
    project.update(location_proposal())
    preview = invoke("資料の所在", "--source", MINUTES)
    assert "提案の見出し" in preview and "title" in preview
    assert "試算" not in preview and "book" not in preview
    guide = GUIDE.read_bytes()
    assert "試算" not in guide.decode() and "提案の見出し" in guide.decode()
    ddl = query("SELECT sql FROM sqlite_schema WHERE name='personal_evidence'")
    assert "PRIMARY KEY" in ddl[0][0] and "book" not in ddl[0][0]
    expected = [[MINUTES, "L1", sha256(Path(MINUTES).read_bytes()).hexdigest(), "4月 提案 A's"]]
    assert query("SELECT * FROM personal_links") == expected
    assert "提案の見出し" in query("SELECT documentation FROM _catalog WHERE name='personal_links'")[0][0]
    DB.unlink()
    monkeypatch.setattr(index_proposal, "propose", lambda *a: pytest.fail("再推論した"))
    invoke("--rebuild")
    assert GUIDE.read_bytes() == guide
    assert query("SELECT sql FROM sqlite_schema WHERE name='personal_evidence'") == ddl
    assert query("SELECT * FROM personal_links") == expected


def test_ac3_book_is_not_evidence_of_a_cell(project):
    Path(MINUTES).write_text("提案\n5月 承認 旧版.xlsx を使用した。\n延期", encoding="utf8")
    for cell in ["試算!B2", "試算!C3"]:
        project["rows"][1]["cell"] = cell
        assert "unconfirmed_link" in invoke(*ARGS, ok=False)
        assert not FOLDER.exists()
    project["rows"][1]["cell"] = ""
    project["rows"][1]["unit"] = "なし"
    project["example"] = "旧版を使用、金額は未確認"
    project["definition"]["columns"] = project["definition"]["columns"][:4]
    project["definition"]["view"] = "book"
    invoke(*ARGS)
    assert query("SELECT book,book_sha256 FROM personal_links") == [[OLD, sha256(Path(OLD).read_bytes()).hexdigest()]]
    assert "amount" not in query("SELECT sql FROM sqlite_schema WHERE name='personal_evidence'")[0][0]


def test_approved_switch_of_definition(project):
    invoke(*ARGS)
    before = DB.read_bytes(), GUIDE.read_bytes()
    project.update(location_proposal())
    args = ["資料の所在", "--source", MINUTES]
    assert "見送り" in invoke(*args, answers="y\ny\nn\n")
    assert before == (DB.read_bytes(), GUIDE.read_bytes())
    invoke(*args, answers="y\ny\ny\n")
    assert query("SELECT title FROM personal_links") == [["4月 提案 A's"]]
    invoke("--rebuild")
    assert query("SELECT title FROM personal_links") == [["4月 提案 A's"]]


@pytest.mark.parametrize("name", ["source", "sha256", "bad name", "x); DROP TABLE data", "book", "rowid"])
def test_invalid_column_is_never_sql(project, name):
    project.update(location_proposal())
    project["definition"]["columns"][0]["name"] = name
    assert "invalid_proposal" in invoke(*ARGS, ok=False)
    assert not FOLDER.exists()


def test_recover_interrupted_change_of_definition(project, monkeypatch):
    invoke(*ARGS)
    old = DB.read_bytes()
    project.update(location_proposal())
    replace = files.pinned_files.replace_file

    def fail(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise PermissionError()
        replace(directory, fd, name, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(files.pinned_files, "replace_file", fail)
        assert "index_failed" in invoke("資料の所在", "--source", MINUTES, answers="y\ny\ny\n", ok=False)
    assert DB.read_bytes() == old and "未反映" in invoke()
    invoke("--rebuild")
    assert "未反映" not in invoke()
    assert query("SELECT title FROM personal_links") == [["4月 提案 A's"]]


@pytest.mark.parametrize(
    "key,view", [(["source"], "all"), (["source", "unknown"], "all"), (["source", "position"], "other")]
)
def test_reject_duplicate_key_and_unknown_definition(project, key, view):
    project["definition"].update(key=key, view=view)
    invoke(*ARGS, ok=False)
    assert not FOLDER.exists()


def test_revalidate_saved_definition_before_rebuild(project):
    invoke(*ARGS)
    old = DB.read_bytes()
    data = GUIDE.read_bytes().replace(b'"name":"label"', b'"name":"source"')
    assert data != GUIDE.read_bytes()
    GUIDE.write_bytes(data)
    assert "invalid_guide" in invoke("--rebuild", ok=False)
    assert DB.read_bytes() == old and GUIDE.read_bytes() == data


def test_view_uses_the_approved_column_names(project):
    for column in project["definition"]["columns"]:
        column["name"] = "approved_" + column["kind"]
    invoke(*ARGS)
    assert query("SELECT approved_book, approved_cell, approved_amount FROM personal_links") == [
        [OLD, "試算!B2", "120"]
    ]
    assert query("SELECT count(*) FROM personal_evidence") == [[4]]


def test_guide_cannot_replace_an_unrelated_schema(project):
    invoke(*ARGS)
    before = DB.read_bytes()
    changed = GUIDE.read_bytes().replace(b'"name":"amount"', b'"name":"price"')
    assert changed != GUIDE.read_bytes()
    GUIDE.write_bytes(changed)
    assert "name_conflict" in invoke("--rebuild", ok=False)
    assert DB.read_bytes() == before and GUIDE.read_bytes() == changed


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
    calls = []

    def propose(*args):
        with acquire_patrol_lock(tmp_path):
            calls.append(1)
            return project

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
    Path("2_Data/外部.txt").write_text("対象外")
    project["rows"].append(dict(source=new, position="試算!B2", label="実績", unit="円"))
    observe()
    invoke("--refresh")
    assert query("SELECT value FROM personal_evidence WHERE label='実績'") == [["222"]]
    assert query("SELECT amount FROM personal_links") == [["120"]]
    assert query("SELECT value FROM personal_evidence WHERE label='訂正'") == [["160"]]
    assert query("SELECT value FROM personal_evidence WHERE label='延期'") == [["6月 延期"]]
    assert "外部.txt" not in GUIDE.read_text()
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
        project["definition"]["grain"] = "勝手な変更"
    if case == "追記":
        GUIDE.write_text(GUIDE.read_text() + "追記")
    if case == "表":
        with sqlite3.connect(DB) as db:
            db.execute("UPDATE personal_evidence SET label='手修正'")
        db.close()
    if case == "上限":
        for n in range(32):
            Path(f"2_Data/{n}.xlsx").touch()
    if case == "旧版":
        write_book(OLD, 200)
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
    Path("2_Data/TAG.md").write_text(tag)
    invoke(*ARGS, *SCOPE)
    before = DB.read_bytes()
    for n in range(count):
        folder = Path(f"2_Data/{n}")
        folder.mkdir()
        (folder / "TAG.md").write_text(tag)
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


def test_301_incremental_after_32_sources(project, monkeypatch):
    project.update(location_proposal())
    args = ["資料の所在", "--scope", "1_Communication/Minutes", "--source", MINUTES]
    for n in range(31):
        path = f"1_Communication/Minutes/{n}.md"
        Path(path).write_text(f"提案 {n}")
        project["rows"].append(dict(source=path, position="L1", label="", unit=""))
        args.extend(["--source", path])
    invoke(*args)
    new = "1_Communication/Minutes/追加.md"
    Path(new).write_text("追加の提案")
    observe()
    calls = []

    def propose(root, backend, prompt, log):
        calls.append(json.loads(prompt))
        return {**project, "rows": [dict(source=new, position="L1", label="", unit="")]}

    monkeypatch.setattr(index_proposal, "propose", propose)
    invoke("--refresh")
    assert len(calls) == 1 and list(calls[0]["資料"]) == [new] and "前回" not in calls[0]
    rows = query("SELECT * FROM personal_evidence ORDER BY source")
    assert len(rows) == 33
    DB.unlink()
    invoke("--rebuild")
    assert query("SELECT * FROM personal_evidence ORDER BY source") == rows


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
