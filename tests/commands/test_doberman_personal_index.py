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
    book.save(path)
    book.close()


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(files, "owner_name", lambda: "tester@local")
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
    Path(MINUTES).parent.mkdir(parents=True)
    Path(MINUTES).write_text("4月 提案 A's\n5月 承認 旧版.xlsx を使用した。\n6月 延期\n", encoding="utf8")
    Path(OLD).parent.mkdir()
    write_book(OLD, 120)
    write_book(NEW, 135)
    proposal = dict(
        example="5月の承認では旧版の120円を使用",
        rule="原本の行と試算の対象セルを選び、訂正は別に扱う",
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
