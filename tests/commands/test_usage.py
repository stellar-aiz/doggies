"""#551 共有する業務操作と、端末内だけに残す内部処理の境界。"""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import session_lock, usage
from doggies.commands.doberman import groom
from doggies.commands.shepherd import listen
from doggies.services import activation, confinement, local_identity, project_registry
from doggies.services.runlog import RunLog
from tests.link_fixtures import make_dir_link


def test_open_and_record_only_the_selected_project(tmp_path, monkeypatch):
    a, b = tmp_path / "架空の機密案件", tmp_path / "別案件"
    for project in (a, b):
        (project / "0_KeyContext").mkdir(parents=True)
        project_registry.add_project(project)
    runner = CliRunner()
    assert runner.invoke(cli, ["project", "list", "--json"]).exit_code == 0
    assert not (a / usage.ROOT).exists()
    assert runner.invoke(cli, ["project", "opened", "--", str(a)]).exit_code == 0

    async def fake_listen(*args, **kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", fake_listen)
    monkeypatch.setattr(listen, "doctor_env_snapshot", lambda **kw: {})
    listen.run_listen(str(a), wire_out=io.StringIO())
    assert [(r["dog"], r["feature"], r["mode"]) for r in usage.iter_events(a)] == [
        ("desktop", "project_open", "manual"),
        ("shepherd", "record", "manual"),
    ]
    assert not (b / usage.ROOT).exists()
    assert "機密" not in str(list(usage.iter_events(a)))


def test_parallel_writers_share_only_the_alias(tmp_path, monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(activation, "usage_name", lambda: (_ for _ in ()).throw(AssertionError()))

    def raise_unexpected_read():
        raise AssertionError("子が端末 ID を読み直した")

    monkeypatch.setattr(local_identity, "client_id", raise_unexpected_read)

    def write(writer):
        usage.record_request(tmp_path, "/sales:slides 機密", ["sales:slides"], "佐藤", writer)
        usage.record_request(tmp_path, "/secret 機密 https://example.org", [], "佐藤", writer)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, ("a" * 32, "b" * 32)))
    assert len(list((tmp_path / usage.ROOT).glob("*/*.jsonl"))) == 2
    rows = list(usage.iter_events(tmp_path))
    assert len({r["id"] for r in rows}) == 4
    assert {r["alias"] for r in rows} == {"佐藤"}
    assert {(r["feature"], r["plugin"], r["skill"]) for r in rows} == {("create", "sales", "slides"), ("chat", "", "")}
    assert all(token not in str(rows) for token in ("機密", "secret", "https"))


def test_internal_events_and_errors_stay_local(tmp_path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as log:
        for i in range(1000):
            log.event_sync("progress", current=i, error="架空の機密エラー")
        usage.record(tmp_path, "shepherd", "result", outcome="failed", artifact="minutes")
    (path,) = (tmp_path / usage.ROOT).glob("*/*.jsonl")
    text = path.read_text(encoding="utf-8")
    assert len(text.splitlines()) == 1 and "機密" not in text
    assert json.loads(text)["outcome"] == "failed"


def test_automatic_expiry_checks_all_writers_and_skips_locked_days(tmp_path):
    usage.record(tmp_path, "desktop", "project_open", outcome="completed")
    (row,) = usage.iter_events(tmp_path)
    now = datetime.fromisoformat(row["at"])
    cutoff = now - timedelta(days=30)

    def day(writer, stamp):
        path = tmp_path / usage.ROOT / writer / f"{stamp.date()}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**row, "at": stamp.isoformat()}) + "\n")
        return path

    old = day("a" * 32, cutoff)
    busy = day("b" * 32, cutoff - timedelta(days=1))
    recent = day("c" * 32, cutoff + timedelta(seconds=1))
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-all") as log:
        assert groom.automatic(tmp_path, log, clock=lambda: now)
        assert old.exists()
        with session_lock.acquire_session_lock(tmp_path, "b" * 32, dog="usage"):
            assert groom.automatic(tmp_path, log, clock=lambda: now, execute_if=lambda _: True)
        assert not old.exists() and busy.exists() and recent.exists()
        assert groom.automatic(tmp_path, log, clock=lambda: now, execute_if=lambda _: True)
        assert not busy.exists() and recent.exists()
        assert not groom.automatic(tmp_path, log, clock=lambda: now, execute_if=lambda _: True)
    assert len(list(usage.iter_events(tmp_path))) == 2


def test_linked_writer_is_never_followed(tmp_path, monkeypatch):
    project, outside = tmp_path / "project", tmp_path / "outside"
    (project / usage.ROOT).mkdir(parents=True)
    outside.mkdir()
    writer = "a" * 32
    make_dir_link(project / usage.ROOT / writer, outside)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    usage.record(project, "husky", "chat", writer=writer, alias="試験")
    assert not list(outside.iterdir())
    keep = outside / "2020-01-01.jsonl"
    keep.touch()
    assert not list(usage.iter_events(project))
    assert usage.expired(project, datetime.now(), delete=True) == 0
    assert keep.exists()


def test_invalid_writer_does_not_block_project_open(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "0_KeyContext").mkdir(parents=True)
    project_registry.add_project(project)
    monkeypatch.setattr(local_identity, "user_config_dir", lambda home: tmp_path)
    (tmp_path / "client-id").write_text("broken", encoding="ascii")
    assert CliRunner().invoke(cli, ["project", "opened", "--", str(project)]).exit_code == 0
    assert not (project / usage.ROOT).exists()
