"""手動の個人索引。AI の回答だけを固定して目的の採否から再構築まで確認する。"""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from click.testing import CliRunner
from openpyxl import Workbook

from doggies.cli import cli
from doggies.commands import approval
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
    replace = files.records.replace_file

    def fail(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise PermissionError()
        replace(directory, fd, name, data, **kwargs)

    project["rule"] = "承認と訂正を別々にたどる"
    with monkeypatch.context() as patch:
        patch.setattr(files.records, "replace_file", fail)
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
    replace = files.records.replace_file

    def fail(directory, fd, name, data, **kwargs):
        if name == files.DB_NAME:
            raise PermissionError()
        replace(directory, fd, name, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(files.records, "replace_file", fail)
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
