"""``doberman patrol --all``・``--due``・``--stopped``: 週に一度、未整備が無くなるまで整備する（#3489）。

実 LLM は呼ばない。補完と判断の stage の ``resolve`` を偽の backend に差し替え、host が起こす confined の子
（``confinement.reexec_confined``）は、子の印（``IN_CONTAINER_ENV``）を立てて同じプロセスで ``patrol_all.run_child`` を
呼ぶ偽物にする。議事録・作業は今月の名前にして日付の移動をさせない。
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands.doberman import (
    bury,
    patrol,
    data_tags,
    doctor,
    minutes_bury,
    minutes_tags,
    patrol_all,
    patrol_sources,
    stages,
    tagging,
    tags,
    work_tags,
)
from doggies.commands.doberman.doctor import run_doctor
from doggies.domain.common.ports import TurnMetrics, TurnResult
from doggies.services import confinement
from doggies.services.runlog import RunLog
from doggies.services.llm.backend import REASON_PROVIDER_ERROR, BackendFailure, ProviderSpendLimit

_MINUTES = Path("1_Communication/Minutes")
_WORK = Path("3_Work")
_DATA = Path("2_Data")
_LEDGER = Path(".doggies/doberman/patrol.json")
_JST = timezone(timedelta(hours=9))
_NOW = datetime(2026, 11, 26, 10, 0, tzinfo=_JST)


def _item(spec, prompt: str) -> str:
    if spec is stages.DOBERMAN_TAG_MINUTES:
        return prompt.split("# 会議 ", 1)[1].split("\n", 1)[0].strip()
    if spec is stages.DOBERMAN_TAG_WORK:
        return prompt.split("作業フォルダ: ", 1)[1].split("\n", 1)[0]
    if "フォルダ: " in prompt:
        return prompt.split("フォルダ: ", 1)[1].split("\n", 1)[0]
    return prompt.split("データ: ", 1)[1].split("\n", 1)[0]


def _reply(spec, prompt: str) -> dict:
    keys = prompt.split("返す項目: ", 1)[1].split("\n", 1)[0].split(", ") if "返す項目: " in prompt else []
    if spec is stages.DOBERMAN_TAG_DATA:  # 直置きのデータのしまう先と名前（bury）
        values = {"kind": "文書・報告書", "summary": "資料", "topic": "営業", "short_name": "資料"}
    else:  # タグ（Issue #90）
        values = {"title": "定例", "participants": ["山田"], "topics": ["定例"]}
    return {key: values[key] for key in keys}


class _Fake:
    """偽の backend。``ok`` 件まで答え、その後は ``error`` で落ちる。``broken`` の項目はいつも落ちる。
    ``invalid`` の項目は決まった形でない答えを返す。"""

    def __init__(
        self, ok: int | None = None, broken: frozenset[str] = frozenset(), error=None,
        invalid: frozenset[str] = frozenset(),
    ) -> None:  # fmt: skip
        self.ok, self.broken, self.error, self.invalid = ok, broken, error, invalid
        self.asked: list[str] = []
        self.refused = 0

    def resolve(self, spec, *, ctx, backend_name):
        return _Session(self, spec)


class _Session:
    def __init__(self, fake: _Fake, spec) -> None:
        self.fake, self.spec = fake, spec

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        fake, item = self.fake, _item(self.spec, prompt)
        fake.asked.append(item)
        if item in fake.broken or (fake.ok is not None and len(fake.asked) - fake.refused > fake.ok):
            fake.refused += 1
            raise fake.error or BackendFailure("failed", reason=REASON_PROVIDER_ERROR, phase="turn")
        metrics = TurnMetrics(input_tokens=1000, output_tokens=10)
        reply = {"unexpected": 1} if item in fake.invalid else _reply(self.spec, prompt)
        return TurnResult(text="", session_id="s", structured_output=reply, metrics=metrics)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 16))
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(patrol_all, "_now", lambda: _NOW)


@pytest.fixture
def children(monkeypatch) -> list[str]:
    """host が起こした子の対象（同じプロセスで ``run_child`` を呼ぶ）。"""
    started: list[str] = []

    def reexec(argv, *, project_dir, backend_name, hydrate_globs):
        target = argv[argv.index("--all-target") + 1]
        bury_run = argv[argv.index("--bury-run") + 1] if "--bury-run" in argv else None
        started.append(target)
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        try:
            return patrol_all.run_child(str(project_dir), target=target, backend_name=backend_name, bury_run=bury_run)
        finally:
            monkeypatch.delenv(confinement.IN_CONTAINER_ENV)

    monkeypatch.setattr(confinement, "reexec_confined", reexec)
    return started


def _use(fake: _Fake, monkeypatch) -> None:
    for module in (bury, minutes_tags, work_tags, data_tags):
        monkeypatch.setattr(module, "resolve", fake.resolve)


def _seed(project: Path, minutes: int = 0, works: int = 0, data: int = 0) -> None:
    # キーコンテクストには本文がある（自動反映は新しい議事録にだけ要る、Issue #312。試すのは下の専用の節）
    for name in ("charter.md", "stakeholders.md"):
        if not (project / "0_KeyContext" / name).exists():
            _write(project / "0_KeyContext" / name, "# 既存\n")
    for i in range(minutes):
        _write(project / _MINUTES / f"20261110_{i // 60:02d}{i % 60:02d}_会議{i:03d}.md", f"# 会議 {i}\n定例\n")
    for i in range(works):
        _write(project / _WORK / f"20261110_{i:04d}_作業{i:03d}" / "v1" / "outputs" / "memo.md", f"# 作業 {i}\n")
    for i in range(data):  # フォルダ 1 つにファイル 1 件（タグはフォルダごと、#3501）
        _write(project / _DATA / f"資料{i:03d}" / "営業.txt", f"営業の資料 {i}\n")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _invoke_lines(project: Path, *args: str) -> tuple[int, list[dict]]:
    result = CliRunner().invoke(
        cli, ["doberman", "patrol", str(project), "--json", "--backend", "claude", *(args or ("--all",))]
    )
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    assert lines, result.output
    return result.exit_code, lines


def _invoke(project: Path, *args: str) -> tuple[int, dict]:
    code, lines = _invoke_lines(project, *args)
    return code, lines[-1]["payload"]


def _ledger(project: Path) -> dict:
    return json.loads((project / _LEDGER).read_text(encoding="utf-8"))["last"]


def _put_ledger(project: Path, **last: object) -> None:
    (project / _LEDGER).parent.mkdir(parents=True, exist_ok=True)
    targets = {target: patrol_all._fresh() | {"state": "done"} for target in patrol_all.TARGETS}
    document = {"format": 1, "last": {"run_id": "r", "targets": targets} | last}
    (project / _LEDGER).write_text(json.dumps(document), encoding="utf-8")


# ---------------------------------------------------------------------------
# AC-1: 時期の判定
# ---------------------------------------------------------------------------


def _ago(**delta: float) -> str:
    return (_NOW - timedelta(**delta)).isoformat()


@pytest.mark.parametrize(
    ("last", "reason"),
    [
        (None, "first"),
        ({"outcome": "done", "finished_at": _ago(days=6, hours=23)}, "changed"),
        ({"outcome": "done", "finished_at": _ago(days=7)}, "changed"),
        ({"outcome": "unfinished", "finished_at": _ago(hours=1)}, "resume"),
        ({"outcome": "running", "finished_at": None}, "resume"),
        ({"outcome": "stopped_by_user", "auto_stopped_at": _ago(hours=9, minutes=59)}, "stopped_today"),
        ({"outcome": "stopped_by_user", "auto_stopped_at": _ago(hours=10, minutes=1)}, "resume"),
    ],
)
def test_ac1_due_reasons(tmp_path, last, reason):
    _seed(tmp_path, minutes=1)
    if last is not None:
        _put_ledger(tmp_path, **last)
    code, payload = _invoke(tmp_path, "--due")
    assert code == 0
    assert (payload["reason"], payload["due"]) == (reason, reason in ("first", "changed", "resume"))
    assert [p.name.split("-", 2)[-1] for p in (project_logs(tmp_path) / "doberman").iterdir()] == ["patrol-due"]


def test_ac1_stopped_today_uses_the_local_date_across_offsets(tmp_path, monkeypatch):
    """停止の日時が別の時刻帯で書かれていても、今のローカルの日付で比べる。"""
    stopped = datetime(2026, 11, 25, 15, 30, tzinfo=timezone.utc)  # JST では 11-26 00:30
    _seed(tmp_path, minutes=1)
    _put_ledger(tmp_path, outcome="stopped_by_user", auto_stopped_at=stopped.isoformat())
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"
    monkeypatch.setattr(patrol_all, "_now", lambda: datetime(2026, 11, 27, 0, 0, tzinfo=_JST))
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    monkeypatch.setattr(patrol_all, "_now", lambda: datetime(2026, 11, 26, 23, 59, tzinfo=_JST))
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"


def test_ac1_disabled_in_project_settings(tmp_path):
    _seed(tmp_path, minutes=1)
    result = CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert result.exit_code == 0, result.output
    assert json.loads((tmp_path / ".doggies/settings.json").read_text())["doberman"] == {"auto_patrol": False}
    assert _invoke(tmp_path, "--due")[1]["reason"] == "disabled"
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    assert _invoke(tmp_path, "--due")[1]["reason"] == "first"
    rejected = CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "off"])
    assert rejected.exit_code != 0


def test_ac1_unreadable_ledger_is_first_and_named_in_the_log(tmp_path):
    _seed(tmp_path, minutes=1)
    (tmp_path / _LEDGER).parent.mkdir(parents=True)
    (tmp_path / _LEDGER).write_text("{", encoding="utf-8")
    assert _invoke(tmp_path, "--due")[1]["reason"] == "first"
    run = next((project_logs(tmp_path) / "doberman").glob("*-patrol-due"))
    assert "patrol_ledger_unreadable" in (run / "events.jsonl").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# AC-2・AC-5: 聞くものが無くなるまでまとまりを繰り返す
# ---------------------------------------------------------------------------


def test_ac2_runs_batches_until_nothing_is_left(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=205, works=3, data=2)
    _use(fake := _Fake(), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    last = _ledger(tmp_path)
    assert payload == last and (last["outcome"], last["reason"]) == ("done", None)
    minutes = last["targets"]["minutes"]
    assert (minutes["state"], minutes["processed"], minutes["written"], minutes["remaining"]) == ("done", 205, 205, 0)
    assert minutes["batches"] >= 2
    assert last["targets"]["work"]["written"] == 3 and last["targets"]["data"]["written"] == 2
    assert children == ["minutes", "work", "data"]
    assert len(fake.asked) == len(set(fake.asked)) == 205 + 3 + 2  # データはフォルダに 1 回ずつ（Issue #90）
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"


def test_ac5_one_failing_item_is_tried_once_and_leaves_the_run_unfinished(tmp_path, monkeypatch, children):
    monkeypatch.setattr(patrol_all, "BATCH", 5)
    _seed(tmp_path, minutes=12, works=1)
    _use(fake := _Fake(broken=frozenset({"3"})), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 1, payload
    last = _ledger(tmp_path)
    minutes = last["targets"]["minutes"]
    assert (minutes["state"], minutes["written"], minutes["failed"], minutes["remaining"]) == ("halted", 11, 1, 1)
    assert fake.asked.count("3") == 1  # 同じ実行では選び直さない
    assert minutes["batches"] == 4  # 5・5・1 件と、聞くものが無いことを確かめた 1 回
    # 失敗が残っても完了にせず、後の対象は続ける（#3531）
    assert (last["outcome"], last["reason"]) == ("unfinished", "failures_left")
    assert children == ["minutes", "work"] and last["targets"]["work"]["state"] == "done"
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"


def test_ac7_all_calls_failing_is_not_done_and_resumes_without_waiting_a_week(tmp_path, monkeypatch, children):
    _seed(tmp_path, data=3)
    _use(fake := _Fake(ok=0), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 1
    last = _ledger(tmp_path)
    assert payload == last and (last["outcome"], last["reason"]) == ("unfinished", "failures_left")
    data = last["targets"]["data"]
    assert (data["state"], data["failed"], data["remaining"]) == ("halted", 3, 3)
    assert len(fake.asked) == 3  # 失敗した 1 件は同じ実行で聞き直さない
    # 再開する対象が残る確認は片付いていないので、確認日時を送らない（画面は前回の日時のまま、#225）
    payload = _invoke(tmp_path, "--due")[1]
    assert payload.pop("check_id")  # 自動整備に渡す確認の識別子（#238）
    assert payload.pop("context")["status"] == "none"  # 調べ直した確認はキーコンテクストも判定する（#249）
    assert payload == {"due": True, "reason": "resume", "last": last}

    # AC-8: 答えるようになれば、続きから進めて完了にする
    _use(_Fake(), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    assert (_ledger(tmp_path)["outcome"], _ledger(tmp_path)["reason"]) == ("done", None)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"


# ---------------------------------------------------------------------------
# AC-3: 未整備が 0 件なら LLM も子も起こさない
# ---------------------------------------------------------------------------


def test_ac3_nothing_to_do_starts_no_child_and_no_llm(tmp_path, monkeypatch):
    (tmp_path / _MINUTES).mkdir(parents=True)
    _write(tmp_path / _WORK / "README.md", "x")

    def forbidden(*args, **kwargs):
        raise AssertionError("must not start")

    monkeypatch.setattr(confinement, "reexec_confined", forbidden)
    for module in (bury, minutes_tags, work_tags, data_tags):
        monkeypatch.setattr(module, "resolve", forbidden)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    last = _ledger(tmp_path)
    assert last["outcome"] == "done"
    assert {entry["state"] for entry in last["targets"].values()} == {"done"}


# ---------------------------------------------------------------------------
# AC-4: 続けて 10 件失敗したら止め、次は残りから
# ---------------------------------------------------------------------------


def test_ac4_ten_consecutive_failures_halt_then_resume_from_the_rest(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=40, works=2)
    _use(capped := _Fake(ok=15), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"]) == ("unfinished", "consecutive_failures")
    assert last["targets"]["minutes"]["state"] == "halted"
    assert last["targets"]["minutes"]["written"] == 15
    # 止まった後に始めた呼び出しは無い（並行の 6 件のうち、止まる前に始まった分だけ多い）。
    assert tagging.STREAK_LIMIT <= capped.refused < tagging.STREAK_LIMIT + tags.CONCURRENCY
    assert children == ["minutes"]  # 後の対象は起こさない
    assert last["targets"]["work"]["state"] == "pending"
    done = {
        p.name: p.read_bytes() for p in (tmp_path / _MINUTES).glob("*_会議*.md") if p.read_bytes().startswith(b"---")
    }
    assert len(done) == 15
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"

    _use(healthy := _Fake(), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    assert _ledger(tmp_path)["outcome"] == "done"
    assert not set(healthy.asked) & set(capped.asked[:15])
    assert {name: (tmp_path / _MINUTES / name).read_bytes() for name in done} == done


def test_provider_limit_halts_at_once(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=20)
    _use(fake := _Fake(ok=2, error=ProviderSpendLimit("limit", raw_message="credit balance")), monkeypatch)
    assert _invoke(tmp_path)[0] == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"]) == ("unfinished", "provider_limit")
    assert fake.refused < tags.CONCURRENCY + 1


def _codex_usage_limit() -> Exception:
    """Codex の backend が利用上限（``usageLimitExceeded``）で失敗した turn から作る失敗（#3496）。"""
    from doggies.services.llm.backend.codex import CodexBackend
    from tests.services.llm.backend.test_codex import _StubContext, _failed_turn_handle, _spec

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    with pytest.raises(ProviderSpendLimit) as caught:
        asyncio.run(backend._collect_turn_stream(_failed_turn_handle("usageLimitExceeded")))
    return caught.value


def test_codex_usage_limit_halts_at_the_first_failure(tmp_path, monkeypatch, children):
    """#3496 AC-4: Codex の利用上限の 1 件目で止まり、以後の呼び出しをせず、台帳に未了と ``provider_limit`` が残る。"""
    _seed(tmp_path, minutes=20, works=2)
    _use(fake := _Fake(ok=0, error=_codex_usage_limit()), monkeypatch)
    assert _invoke(tmp_path)[0] == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"]) == ("unfinished", "provider_limit")
    assert last["targets"]["minutes"]["state"] == "halted"
    assert last["targets"]["minutes"]["written"] == 0
    # 止まる前に並行で始まった分だけ。止まった後に始めた呼び出しは無い。
    assert len(fake.asked) <= tags.CONCURRENCY
    assert children == ["minutes"]


def _codex_rate_limited() -> Exception:
    """Codex の backend が、提供元の再試行の 429 で尽きた turn から作る失敗（#32）。"""
    from doggies.services.llm.backend import BackendFailure
    from doggies.services.llm.backend.codex import CodexBackend
    from tests.services.llm.backend.test_codex import _StubContext, _failed_turn_handle, _spec

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(id="root")
    info = {"responseTooManyFailedAttempts": {"httpStatusCode": 429}}
    with pytest.raises(BackendFailure) as caught:
        asyncio.run(backend._collect_turn_stream(_failed_turn_handle(info)))
    return caught.value


@pytest.mark.parametrize("reason", ["provider_rate_limited", "provider_limit"])
def test_data_stops_the_sweep_after_the_first_provider_limit(tmp_path, monkeypatch, children, reason):
    monkeypatch.setattr(patrol_all, "BATCH", 5)
    _seed(tmp_path, data=12)
    error = _codex_rate_limited() if reason == "provider_rate_limited" else _codex_usage_limit()
    _use(fake := _Fake(ok=0, error=error), monkeypatch)
    assert _invoke(tmp_path)[0] == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"]) == ("unfinished", reason)
    assert (last["targets"]["data"]["state"], last["targets"]["data"]["batches"]) == ("halted", 1)
    assert 1 <= len(fake.asked) <= 5 and children == ["data"]


def test_codex_rate_limit_halts_at_the_first_failure(tmp_path, monkeypatch, children):
    """#32 AC-4: 提供元の混雑（429）の 1 件目で、連続失敗を待たずに止まり、止めた理由が残る。"""
    _seed(tmp_path, minutes=20, works=2)
    _use(fake := _Fake(ok=0, error=_codex_rate_limited()), monkeypatch)
    assert _invoke(tmp_path)[0] == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"]) == ("unfinished", "provider_rate_limited")
    assert last["targets"]["minutes"]["state"] == "halted"
    assert len(fake.asked) <= tags.CONCURRENCY
    assert children == ["minutes"]
    assert [e["reason"] for e in _events_named(tmp_path, "patrol_all_halted")] == ["provider_rate_limited"]


def test_a_child_that_writes_no_ledger_stops_the_run(tmp_path, monkeypatch):
    _seed(tmp_path, minutes=3, works=2)
    started: list[list[str]] = []
    monkeypatch.setattr(confinement, "reexec_confined", lambda argv, **kw: started.append(argv) or 1)
    assert _invoke(tmp_path)[0] == 1
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"], last["targets"]["minutes"]["state"]) == (
        "unfinished",
        "child_exit",
        "halted",
    )
    assert len(started) == 1


# ---------------------------------------------------------------------------
# AC-6: 手動の patrol は台帳を動かさない
# ---------------------------------------------------------------------------


def test_ac6_manual_patrol_leaves_the_ledger(tmp_path, monkeypatch):
    _seed(tmp_path, minutes=3)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    _use(_Fake(), monkeypatch)
    assert CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--target", "minutes"]).exit_code == 0
    assert not (tmp_path / _LEDGER).exists()
    _put_ledger(tmp_path, outcome="done", finished_at=_ago(days=1))
    before = (tmp_path / _LEDGER).read_bytes()
    _seed(tmp_path, minutes=5)
    assert CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--target", "minutes"]).exit_code == 0
    assert (tmp_path / _LEDGER).read_bytes() == before


# ---------------------------------------------------------------------------
# 利用者の停止の記録（Desktop が停止の後に呼ぶ）
# ---------------------------------------------------------------------------


def test_stopped_marks_only_a_running_ledger(tmp_path):
    _put_ledger(tmp_path, outcome="running", finished_at=None, reason=None)
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": True}
    last = _ledger(tmp_path)
    assert (last["outcome"], last["reason"], last["stopped_at"]) == ("stopped_by_user", "user_stop", _NOW.isoformat())
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": False}
    assert _ledger(tmp_path)["stopped_at"] == _NOW.isoformat()


# ---------------------------------------------------------------------------
# AC-11: doctor が自動整備の判定・進み・止めた理由を読む
# ---------------------------------------------------------------------------


def test_ac11_doctor_reads_progress_and_the_reason_it_stopped(tmp_path, monkeypatch, children, capsys):
    _seed(tmp_path, minutes=30)
    _use(_Fake(ok=5), monkeypatch)
    _invoke(tmp_path)
    _invoke(tmp_path, "--due")
    capsys.readouterr()
    assert run_doctor(str(tmp_path), limit=10, json_output=True) == 1
    runs = json.loads(capsys.readouterr().out)["runs"]
    kinds = [run["run_kind"] for run in runs]
    assert kinds.count("patrol-due") == 1  # 失敗の無い判定は直近の 1 件だけ出す（#223）
    events = [event for run in runs if run["run_kind"] == "patrol-all" for event in run.get("events", [])]
    names = {event["event"] for event in events}
    assert {
        "patrol_all_started",
        "patrol_all_batch_settled",
        "patrol_all_target_settled",
        "patrol_all_halted",
        "patrol_all_settled",
    } <= names
    halted = next(event for event in events if event["event"] == "patrol_all_halted")
    assert (halted["target"], halted["reason"]) == ("minutes", "consecutive_failures")
    settled = next(event for event in events if event["event"] == "patrol_all_settled")
    assert (settled["outcome"], settled["reason"]) == ("unfinished", "consecutive_failures")
    assert any(event.get("reason") == "halted" for event in events if event["event"] == "minutes_tag_failed")


def test_ac10_doctor_reads_failures_left(tmp_path, monkeypatch, children, capsys):
    _seed(tmp_path, data=2)
    _use(_Fake(ok=0), monkeypatch)
    _invoke(tmp_path)
    capsys.readouterr()
    assert run_doctor(str(tmp_path), limit=10, json_output=True) == 1
    runs = json.loads(capsys.readouterr().out)["runs"]
    events = [event for run in runs if run["run_kind"] == "patrol-all" for event in run.get("events", [])]
    halted = next(event for event in events if event["event"] == "patrol_all_halted")
    assert (halted["target"], halted["reason"]) == ("data", "failures_left")
    settled = next(event for event in events if event["event"] == "patrol_all_settled")
    assert (settled["outcome"], settled["reason"]) == ("unfinished", "failures_left")
    assert "failures_left" in (doctor.__doc__ or "")


# ---------------------------------------------------------------------------
# --all・--due・--stopped は排他で、手動の整備の引数と併せない
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--all", "--due"], "--all と --due は同時に使えません"),
        (["--due", "--stopped"], "--due と --stopped は同時に使えません"),
        (["--all", "--target", "minutes"], "--all と --target は併せて使えません"),
        (["--all", "--limit", "50"], "--all と --limit は併せて使えません"),
        (["--all", "--judge-limit", "5"], "--all と --judge-limit は併せて使えません"),
        (["--due", "--dry-run"], "--dry-run は無くなりました"),  # Issue #336
        ([], "--target を指定してください"),
    ],
)
def test_modes_are_exclusive_and_refuse_manual_options(tmp_path, monkeypatch, args, message):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("must not start")

    monkeypatch.setattr(confinement, "reexec_confined", forbidden)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), *args])
    assert result.exit_code == 2, result.output
    assert message in result.output
    assert not (tmp_path / _LEDGER).exists()


# ---------------------------------------------------------------------------
# #3609: 聞くものが無くなっても残りがあれば完了にしない。印だけ変わった物は LLM に聞かずに読み直す
# ---------------------------------------------------------------------------


def _events_named(project: Path, name: str) -> list[dict]:
    """host と子のすべての実行の、名前の合うイベントの payload。"""
    runs = sorted((project_logs(project) / "doberman").glob("*/events.jsonl"))
    lines = [json.loads(line) for run in runs for line in run.read_text(encoding="utf-8").splitlines()]
    return [line["payload"] for line in lines if line["event"] == name]


def _after_data_batches(monkeypatch, change) -> None:
    """データのまとまりのたびに ``change(回数)`` を呼ぶ（子の中で、次のまとまりの前に）。"""
    original, done = patrol.patrol_target, []

    def wrapped(project, log, target, **kwargs):
        result = original(project, log, target, **kwargs)
        if target == "data":
            done.append(target)
            change(len(done))
        return result

    monkeypatch.setattr(patrol, "patrol_target", wrapped)


def _touch(path: Path, seconds: int) -> None:
    """中身を変えず、更新日時だけを進める。"""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + seconds * 1_000_000_000))


@pytest.mark.parametrize("change", ["touch", "rewrite"])
def test_3609_a_file_changed_after_its_folder_was_tagged_is_not_asked_again(tmp_path, monkeypatch, children, change):
    """タグはフォルダに付くので、タグを書いた後に中のファイルが変わっても聞き直さない（Issue #90）。"""
    _seed(tmp_path, data=2)
    target = tmp_path / _DATA / "資料000" / "営業.txt"
    if change == "touch":
        _after_data_batches(monkeypatch, lambda count: count == 1 and _touch(target, 5))
    else:
        _after_data_batches(monkeypatch, lambda count: count == 1 and _write(target, "書き換えた資料\n"))
    _use(fake := _Fake(), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    last = _ledger(tmp_path)
    data = last["targets"]["data"]
    assert (data["state"], data["remaining"]) == ("done", 0) and "reason" not in data
    assert (last["outcome"], last["reason"]) == ("done", None)
    assert sorted(fake.asked) == ["資料000", "資料001"]
    assert all(f"``{word}``" in (doctor.__doc__ or "") for word in ("left", "tried_this_run"))


def test_3609_minutes_invalid_output_is_left_not_resumed(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=3)
    _use(_Fake(invalid=frozenset({"1"})), monkeypatch)
    code, payload = _invoke(tmp_path)
    assert code == 0, payload
    last = _ledger(tmp_path)
    minutes = last["targets"]["minutes"]
    assert (minutes["state"], minutes["reason"], minutes["failed"], minutes["remaining"]) == (
        "left", "tried_this_run", 1, 1,
    )  # fmt: skip
    assert (last["outcome"], last["reason"]) == ("done", None)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"


def test_3609_ac3_unchanged_run_keeps_ledger_index_json(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=2, works=1, data=2)
    _use(_Fake(), monkeypatch)
    assert _invoke(tmp_path)[0] == 0
    first = _ledger(tmp_path)
    assert all("reason" not in entry for entry in first["targets"].values())
    assert {entry["state"] for entry in first["targets"].values()} == {"done"}

    def files() -> dict[str, bytes]:
        roots = [tmp_path / _DATA, tmp_path / _MINUTES, tmp_path / _WORK, tmp_path / ".doggies/index"]
        return {p.as_posix(): p.read_bytes() for root in roots for p in sorted(root.rglob("*")) if p.is_file()}

    def strip(last: dict) -> dict:
        return {key: value for key, value in last.items() if key not in ("run_id", "started_at", "finished_at")}

    _use(_Fake(ok=0), monkeypatch)  # 何も聞かない
    runs = []
    for _ in range(2):
        before = files()
        code, payload = _invoke(tmp_path)
        assert code == 0, payload
        assert files() == before and payload == _ledger(tmp_path)
        runs.append(strip(payload))
    assert runs[0] == runs[1]
    assert {key: value["remaining"] for key, value in runs[0]["targets"].items()} == dict.fromkeys(
        patrol_all.TARGETS, 0
    )
    assert all("reason" not in entry for entry in runs[0]["targets"].values())


def test_open_fast_path_after_indexing(tmp_path, monkeypatch, children):
    """Both immediately and a week later: no document opened or index written."""
    _seed(tmp_path, minutes=2, works=2, data=2)
    _use(fake := _Fake(), monkeypatch)
    assert _invoke(tmp_path, "--auto")[0] == 0
    calls, started = fake.asked.copy(), children.copy()
    index = tmp_path / ".doggies/index"
    mtimes = {p: p.stat().st_mtime_ns for p in index.rglob("*") if p.is_file()}
    original = Path.open
    roots = [tmp_path / path for path in (_MINUTES, _WORK, _DATA)]

    def checked_open(path, *args, **kwargs):
        assert not any(path.is_relative_to(root) for root in roots), path
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked_open)
    for days in (0, 7):
        monkeypatch.setattr(patrol_all, "_now", lambda days=days: _NOW + timedelta(days=days))
        assert _invoke(tmp_path, "--due")[1]["due"] is False
        assert _invoke(tmp_path, "--auto")[1]["reason"] == "not_yet"
    assert fake.asked == calls and children == started
    assert {p: p.stat().st_mtime_ns for p in index.rglob("*") if p.is_file()} == mtimes


def test_auto_rechecks_disabled_busy_and_stopped_before_opening_sources(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1)
    _use(fake := _Fake(), monkeypatch)
    with patrol_all.acquire_patrol_lock(tmp_path):
        assert _invoke(tmp_path, "--due")[1]["due"] is False
        assert _invoke(tmp_path, "--auto")[1]["reason"] == "running"
    result = CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert result.exit_code == 0 and _invoke(tmp_path, "--auto")[1]["reason"] == "disabled"
    result = CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    assert result.exit_code == 0
    _put_ledger(tmp_path, outcome="running")
    assert _invoke(tmp_path, "--stopped")[1]["recorded"]
    _seed(tmp_path, works=1)
    assert _invoke(tmp_path, "--auto")[1]["reason"] == "stopped_today"
    assert fake.asked == [] and children == []
    monkeypatch.setattr(patrol_all, "_now", lambda: _NOW + timedelta(days=1))
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert children == ["minutes", "work"]


def test_auto_retries_only_unfinished_targets(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1, works=1)
    _use(_Fake(broken=frozenset(("20261110_0000_作業000",))), monkeypatch)
    assert _invoke(tmp_path, "--auto")[0] == 1
    assert children == ["minutes", "work"]
    children.clear()
    _use(healthy := _Fake(), monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert children == ["work"] and healthy.asked == ["20261110_0000_作業000"]


def test_write_failure_retries_index_without_retagging(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1)
    _use(fake := _Fake(), monkeypatch)
    with monkeypatch.context() as fault:
        fault.setattr(patrol.object_catalog, "refresh", lambda *a, **kw: False)
        code, last = _invoke(tmp_path, "--auto")
        assert code == 1 and last["reason"] == "object_catalog_failed"
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert fake.asked == ["0"]
    assert _invoke(tmp_path, "--due")[1]["due"] is False


#: Issue #113 で消した探し方の機能が案件に残したファイル。
_REMOVED_USECASE_FILES = {
    ".doggies/doberman/definitions/usecases/sales.md": (
        "---\ndescription: 売上\nfind:\n  - target: minutes\n    any: [0]\n---\n"
    ),
    ".doggies/index/sales_INDEX.md": "# 売上\n",
    ".doggies/doberman/track.json": '{"format": 1, "read": null, "declined": [], "candidates": [], "reviews": []}\n',
}


@pytest.mark.parametrize("mode", ["--all", "--auto"])
def test_113_patrol_leaves_the_removed_usecase_files_alone(tmp_path, monkeypatch, children, mode):
    """Issue #113 AC-2・AC-3: 残った定義・目次・候補を 1 バイトも変えず、探し方の目次も候補の段も無い。"""
    _seed(tmp_path, minutes=1, works=1, data=1)
    for rel, text in _REMOVED_USECASE_FILES.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode("utf-8"))
    _use(fake := _Fake(), monkeypatch)
    assert _invoke(tmp_path, mode)[0] == 0
    assert set(children) <= set(patrol_all.TARGETS)
    for rel, text in _REMOVED_USECASE_FILES.items():
        assert (tmp_path / rel).read_bytes() == text.encode("utf-8")
    index = tmp_path / ".doggies/index"
    assert sorted(p.name for p in index.glob("*_INDEX.md")) == ["sales_INDEX.md"]
    assert all(not (index / target / "ALL_INDEX.md").exists() for target in patrol_all.TARGETS)
    assert fake.asked


def test_113_all_target_track_is_refused():
    """Issue #113 AC-3: 候補を探す段 ``track`` は無いので、``--all-target track`` は知らない値として拒む。"""
    result = CliRunner().invoke(cli, ["doberman", "patrol", ".", "--all-target", "track"])
    assert result.exit_code == 2 and "track" in result.output


def test_abrupt_exit_resumes_only_unfinished_work_on_same_day(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1, works=1)
    _use(fake := _Fake(), monkeypatch)
    run_child = patrol_all._run_child

    def interrupt(project, log, last, target, backend_name):
        if target == "work":
            raise KeyboardInterrupt
        return run_child(project, log, last, target, backend_name)

    with monkeypatch.context() as fault:
        fault.setattr(patrol_all, "_run_child", interrupt)
        stopped = CliRunner().invoke(cli, ["doberman", "patrol", "--auto", str(tmp_path), "--backend", "claude"])
    assert stopped.exit_code != 0
    assert _ledger(tmp_path)["outcome"] == "running"
    assert fake.asked == ["0"]
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert fake.asked == ["0", "20261110_0000_作業000"]


@pytest.mark.parametrize("needs_child", [False, True], ids=["host", "child"])
def test_checkpoint_failure_retries_without_reporting_completion(tmp_path, monkeypatch, children, needs_child):
    (tmp_path / _MINUTES).mkdir(parents=True)
    if needs_child:
        _seed(tmp_path, minutes=1)
    _use(fake := _Fake(), monkeypatch)
    publish = patrol_all.pinned_files.publish_document

    def fail_checkpoint(project, reldir, name, document):
        if reldir == patrol_all.LEDGER_RELDIR / "patrol-sources":
            raise OSError("checkpoint unavailable")
        return publish(project, reldir, name, document)

    with monkeypatch.context() as fault:
        fault.setattr(patrol_all.pinned_files, "publish_document", fail_checkpoint)
        result = CliRunner().invoke(cli, ["doberman", "patrol", "--auto", "--json", str(tmp_path)])
        assert result.exit_code != 0
    assert children == (["minutes"] if needs_child else [])
    assert not any(event["state"] == "done" for event in _events_named(tmp_path, "patrol_all_target_settled"))
    assert _ledger(tmp_path)["targets"]["minutes"]["state"] not in patrol_all.SETTLED
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    calls = fake.asked.copy()
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert fake.asked == calls
    assert _ledger(tmp_path)["targets"]["minutes"]["state"] == "done"
    assert _invoke(tmp_path, "--due")[1]["due"] is False


# ---------------------------------------------------------------------------
# Issue #223: 変更なしを確認してから 60 分未満の到達では入力を調べ直さない
# ---------------------------------------------------------------------------

_CHECK = Path(".doggies/doberman/patrol-check.json")


def _scans(monkeypatch) -> list[str]:
    """入力の印を作った対象（``patrol_sources.snapshot`` の呼び出し）。"""
    calls: list[str] = []
    original = patrol_sources.snapshot

    def counted(project, target):
        calls.append(target)
        return original(project, target)

    monkeypatch.setattr(patrol_sources, "snapshot", counted)
    return calls


def _at(monkeypatch, **delta: float) -> None:
    monkeypatch.setattr(patrol_all, "_now", lambda: _NOW + timedelta(**delta))


def _indexed(project: Path, monkeypatch) -> None:
    _seed(project, minutes=1)
    _use(_Fake(), monkeypatch)
    assert _invoke(project, "--auto")[0] == 0


def test_patrol_groom_keeps_recording_when_stop_ledger_is_unreadable(tmp_path, monkeypatch, children):
    from doggies.commands import project_settings
    from tests.commands.test_doberman_groom import _session, _ts

    _indexed(tmp_path, monkeypatch)
    old = _session(tmp_path, _ts(_NOW, 40), minutes=False) / "audio.wav"
    project_settings.set_value(tmp_path, "doberman.auto_delete_recordings", "true")
    (tmp_path / _LEDGER).write_text("{", encoding="utf-8")
    assert not _invoke(tmp_path, "--due")[1]["due"]
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert old.exists()


@pytest.mark.parametrize("revoke", [False, True])
def test_patrol_groom_rechecks_age_and_permission(tmp_path, monkeypatch, children, revoke):
    from doggies.commands import project_settings
    from tests.commands.test_doberman_groom import _session, _ts

    _indexed(tmp_path, monkeypatch)
    key = "doberman.auto_delete_recordings"
    assert project_settings.get_value(tmp_path, key) is None
    old = _session(tmp_path, _ts(_NOW, 30, -3600), minutes=False) / "audio.wav"
    young = _session(tmp_path, _ts(_NOW, 29), minutes=False) / "audio.wav"
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    _at(monkeypatch, minutes=59)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    _at(monkeypatch, minutes=60)
    due = _invoke(tmp_path, "--due")[1]
    assert due["due"] and due["reason"] == "groom" and old.exists()
    if revoke:
        project_settings.set_value(tmp_path, key, "false")
        assert _invoke(tmp_path, "--auto")[0] == 0 and old.exists()
        project_settings.set_value(tmp_path, key, "true")
    assert _invoke(tmp_path, "--auto")[0] == 0 and not old.exists()
    assert _invoke(tmp_path, "--auto")[0] == 0 and young.exists()


def _check(project: Path) -> dict:
    return json.loads((project / _CHECK).read_text(encoding="utf-8"))


def _due_events(project: Path) -> list[dict]:
    """``patrol_due_checked`` を実行の順に（同じ秒の実行は名前の末尾の番号で並ぶ）。"""
    matches = [doctor._RUN.fullmatch(run.name) for run in (project_logs(project) / "doberman").iterdir()]
    found = sorted((m[1], int(m[3] or 1), m[0]) for m in matches if m is not None and m[2] == "patrol-due")
    runs = [project_logs(project) / "doberman" / name for *_, name in found]
    return [
        json.loads(line)
        for run in runs
        for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if '"patrol_due_checked"' in line
    ]


@pytest.mark.parametrize(
    "document",
    [
        None,  # 記録なし（旧台帳だけの案件）
        "{",
        {"format": 1, "checked_at": "yesterday", "reason": "not_yet"},
        {"format": 1, "checked_at": "2026-11-26T09:59:00", "reason": "not_yet"},  # 時刻帯なし
        {"format": 2, "checked_at": _ago(minutes=1), "reason": "not_yet"},
        {"format": 1, "checked_at": _ago(minutes=1), "reason": "skipped"},
        {"format": 1, "checked_at": (_NOW + timedelta(minutes=1)).isoformat(), "reason": "not_yet"},  # 未来
    ],
)
def test_223_ac1_missing_or_invalid_record_is_unchecked(tmp_path, monkeypatch, children, document):
    _indexed(tmp_path, monkeypatch)
    if document is not None:
        (tmp_path / _CHECK).write_text(document if isinstance(document, str) else json.dumps(document), "utf-8")
    scans = _scans(monkeypatch)
    code, payload = _invoke(tmp_path, "--due")
    assert code == 0 and payload["reason"] == "not_yet" and scans
    assert "checked_at" not in payload and _due_events(tmp_path)[-1]["payload"]["checked_at"] == _NOW.isoformat()
    check = _check(tmp_path)
    assert check.pop("observation_id")
    assert check == {"format": 1, "checked_at": _NOW.isoformat(), "reason": "not_yet"}
    if document is not None:
        logs = (project_logs(tmp_path) / "doberman").glob("*-patrol-due*/events.jsonl")
        assert any("patrol_check_unreadable" in log.read_text(encoding="utf-8") for log in logs)


def test_223_ac2_unchanged_project_is_not_scanned_again_within_an_hour(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    other = tmp_path / "other"
    _indexed(other, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    scans = _scans(monkeypatch)
    _at(monkeypatch, minutes=59, seconds=59)
    code, payload = _invoke(tmp_path, "--due")
    assert (code, payload["due"], payload["reason"]) == (0, False, "recently_checked")
    assert scans == [] and _due_events(tmp_path)[-1]["payload"]["checked_at"] == _NOW.isoformat()
    assert _check(tmp_path)["checked_at"] == _NOW.isoformat()  # 省いた到達では時刻を延ばさない
    assert _invoke(other, "--due")[1]["reason"] == "not_yet" and scans  # 別案件は自分の記録で決まる
    scans.clear()
    _at(monkeypatch, minutes=60)
    code, payload = _invoke(tmp_path, "--due")
    assert payload["reason"] == "not_yet" and scans
    later = (_NOW + timedelta(minutes=60)).isoformat()
    assert _due_events(tmp_path)[-1]["payload"]["checked_at"] == later and _check(tmp_path)["checked_at"] == later


def test_223_ac3_changed_check_does_not_hold_back_the_run_or_its_retry(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=59)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"  # 60 分未満の変更は次の確認で拾う
    _at(monkeypatch, minutes=60)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed"
    assert _check(tmp_path)["reason"] == "changed"
    # --auto が起動できなかった: 次の到達でも調べ直して時期と答える
    scans = _scans(monkeypatch)
    _at(monkeypatch, minutes=61)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed" and scans
    children.clear()
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert children == ["work"]


def test_223_ac3_ac4_resume_is_not_skipped_by_a_recent_check(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    targets = {target: patrol_all._fresh() | {"state": "done"} for target in patrol_all.TARGETS}
    targets["minutes"]["state"] = "halted"
    _put_ledger(tmp_path, outcome="unfinished", targets=targets)
    _at(monkeypatch, minutes=5)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"


def test_223_ac4_held_answers_and_broken_checks_do_not_advance_the_time(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    recorded = _check(tmp_path)
    _at(monkeypatch, hours=2)
    with patrol_all.acquire_patrol_lock(tmp_path):
        assert _invoke(tmp_path, "--due")[1] | {"last": None} == {
            "due": False, "reason": "running", "last": None
        }  # fmt: skip
    # 実行中でも直近の確認を RunLog に残す
    assert _due_events(tmp_path)[-1]["payload"]["checked_at"] == _NOW.isoformat()
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert _invoke(tmp_path, "--due")[1]["reason"] == "disabled"
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    assert _check(tmp_path) == recorded
    # 読めない入力があった確認は正常な確認にしない（要否の判定は従来どおり）
    original = patrol_sources.snapshot
    monkeypatch.setattr(
        patrol_sources, "snapshot", lambda project, target: original(project, target) | {"x": patrol_sources.UNREADABLE}
    )
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed"
    assert _check(tmp_path) == recorded
    assert _due_events(tmp_path)[-1]["payload"]["unreadable"] == sorted(patrol_all.TARGETS)
    monkeypatch.setattr(patrol_sources, "snapshot", original)
    # 台帳が読めなければ、直近の確認があっても調べ直す
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    _at(monkeypatch, hours=2, minutes=1)
    (tmp_path / _LEDGER).write_text("{", encoding="utf-8")
    scans = _scans(monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


def test_223_ac4_auto_and_manual_runs_ignore_the_recent_check(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=1)
    children.clear()
    assert _invoke(tmp_path, "--auto")[0] == 0 and children == ["work"]
    _seed(tmp_path, data=1)
    children.clear()
    assert _invoke(tmp_path, "--all")[0] == 0 and "data" in children


def test_223_ac5_logs_and_doctor_tell_skipped_from_unchanged(tmp_path, monkeypatch, children, capsys):
    _seed(tmp_path)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload.pop("context")["status"] == "none"
    assert payload == {"due": False, "reason": "not_yet", "last": None}
    _at(monkeypatch, minutes=30)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    unchanged, skipped = (event["payload"] for event in _due_events(tmp_path))
    assert (unchanged["reason"], unchanged["recorded"], unchanged["checked_age_s"]) == ("not_yet", True, None)
    assert (skipped["reason"], skipped["recorded"]) == ("recently_checked", False)
    assert (skipped["previous_reason"], skipped["checked_age_s"]) == ("not_yet", 1800)
    capsys.readouterr()
    run_doctor(str(tmp_path), limit=10, json_output=True)
    # 新しい順。直近の 1 件（省いた到達）は計測が無くても出る
    due = next(run for run in json.loads(capsys.readouterr().out)["runs"] if run["run_kind"] == "patrol-due")
    [event] = [event for event in due["events"] if event["event"] == "patrol_due_checked"]
    expected = {"reason": "recently_checked", "recorded": False, "previous_reason": "not_yet", "checked_age_s": 1800}
    assert {key: event.get(key) for key in expected} == expected


# ---------------------------------------------------------------------------
# Issue #248: 確認日時は CLI の RunLog（patrol_due_checked）にだけ残し、知らせには載せない
# ---------------------------------------------------------------------------


def test_248_notices_carry_no_check_time(tmp_path, monkeypatch, children):
    """到達の判定（変更なし・変更あり・整備中・無効）も自動・手動の整備の終わりも、checked_at を知らせに載せない。"""
    _indexed(tmp_path, monkeypatch)
    assert "checked_at" not in _invoke(tmp_path, "--due")[1]  # 変更なし
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=60)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "changed" and "checked_at" not in payload
    with patrol_all.acquire_patrol_lock(tmp_path):  # ほかのプロセスが整備中
        assert "checked_at" not in _invoke(tmp_path, "--due")[1]
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert "checked_at" not in _invoke(tmp_path, "--due")[1]
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    _at(monkeypatch, minutes=80)
    code, payload = _invoke(tmp_path, "--auto")
    assert code == 0 and payload["outcome"] == "done" and "checked_at" not in payload


def test_248_unfinished_and_manual_runs_carry_no_check_time(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    _seed(tmp_path, works=1)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed"
    _use(_Fake(ok=0), monkeypatch)
    code, payload = _invoke(tmp_path, "--auto")  # 途中で止まった
    assert code != 0 and payload["outcome"] == "unfinished" and "checked_at" not in payload
    _use(_Fake(), monkeypatch)
    code, payload = _invoke(tmp_path, "--all")  # 手動の整備
    assert code == 0 and payload["outcome"] == "done" and "checked_at" not in payload


def test_248_runlog_keeps_the_latest_check_time(tmp_path, monkeypatch, children):
    """patrol_due_checked の checked_at は直近の正常な確認の日時で、変更あり・整備中・省いた到達でも選ばずに残す。"""
    _indexed(tmp_path, monkeypatch)
    _invoke(tmp_path, "--due")  # 変更なし（今回の確認）
    _at(monkeypatch, minutes=30)
    _invoke(tmp_path, "--due")  # 省いた到達（前回の確認）
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=60)
    _invoke(tmp_path, "--due")  # 変更あり（今回の確認）
    with patrol_all.acquire_patrol_lock(tmp_path):
        _invoke(tmp_path, "--due")  # 整備中（前回の確認）
    at = [_NOW, _NOW, _NOW + timedelta(minutes=60), _NOW + timedelta(minutes=60)]
    assert [event["payload"]["checked_at"] for event in _due_events(tmp_path)] == [moment.isoformat() for moment in at]
    assert all("settled" not in event["payload"] for event in _due_events(tmp_path))


def test_248_runlog_check_time_is_null_without_a_record(tmp_path, monkeypatch, children):
    _seed(tmp_path)
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert _invoke(tmp_path, "--due")[1]["reason"] == "disabled"  # 調べず記録もしない
    assert _due_events(tmp_path)[-1]["payload"]["checked_at"] is None


# ---------------------------------------------------------------------------
# #226: 手動の --all は自動整備の当日停止と確認の記録を変えず、手動と自動をログで分ける
# ---------------------------------------------------------------------------


def _started(project: Path) -> list[dict]:
    """host の ``patrol_all_started`` の payload（実行の順）。"""
    runs = sorted((project_logs(project) / "doberman").glob("*-patrol-all*"))
    events = [json.loads(line) for run in runs for line in (run / "events.jsonl").read_text("utf-8").splitlines()]
    return [e["payload"] for e in events if e["event"] == "patrol_all_started" and e["payload"].get("role") == "host"]


@pytest.mark.parametrize("fails", [False, True], ids=["done", "unfinished"])
def test_226_ac6_manual_run_keeps_the_day_stop_of_the_automatic_runs(tmp_path, monkeypatch, children, fails):
    _seed(tmp_path, minutes=3)
    _put_ledger(tmp_path, outcome="running", finished_at=None, reason=None)
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": True}
    _use(_Fake(ok=1) if fails else _Fake(), monkeypatch)
    code, payload = _invoke(tmp_path, "--all")
    assert (code, payload["outcome"]) == ((1, "unfinished") if fails else (0, "done"))
    assert (payload["trigger"], payload["auto_stopped_at"]) == ("manual", _NOW.isoformat())
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"
    # 2 回目の手動も引き継ぎ、翌日には止めない
    _invoke(tmp_path, "--all")
    assert _ledger(tmp_path)["auto_stopped_at"] == _NOW.isoformat()
    _at(monkeypatch, days=1)
    assert _invoke(tmp_path, "--due")[1]["reason"] != "stopped_today"


def test_manual_run_does_not_inherit_a_legacy_stop(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1)
    _use(_Fake(), monkeypatch)
    _invoke(tmp_path, "--all")
    assert _ledger(tmp_path)["auto_stopped_at"] is None
    _seed(tmp_path, minutes=2)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed"
    _put_ledger(tmp_path, outcome="stopped_by_user", stopped_at=_ago(hours=1))
    assert _invoke(tmp_path, "--due")[1]["reason"] != "stopped_today"
    _invoke(tmp_path, "--all")
    assert _ledger(tmp_path)["auto_stopped_at"] is None


def test_226_ac3_manual_run_does_not_touch_the_check_record(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    before = (tmp_path / _CHECK).read_bytes()
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=5)
    assert _invoke(tmp_path, "--all")[0] == 0
    assert (tmp_path / _CHECK).read_bytes() == before
    # 未確認なら未確認のまま
    other = tmp_path / "other"
    _seed(other, minutes=1)
    assert _invoke(other, "--all")[0] == 0
    assert not (other / _CHECK).exists()


def test_usage_counts_only_the_host_once_per_maintenance(tmp_path, monkeypatch, children):
    from doggies.commands.usage import iter_events

    _seed(tmp_path, minutes=1)
    _use(_Fake(), monkeypatch)
    _invoke(tmp_path, "--all")
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=1)
    _invoke(tmp_path, "--auto")
    assert children
    assert [(row["feature"], row["mode"]) for row in iter_events(tmp_path)] == [
        ("maintenance", "manual"),
        ("maintenance", "automatic"),
    ]


def test_226_logs_and_ledger_tell_manual_from_auto(tmp_path, monkeypatch, children, capsys):
    _seed(tmp_path, minutes=1)
    _use(_Fake(), monkeypatch)
    _invoke(tmp_path, "--all")
    _seed(tmp_path, works=1)
    _at(monkeypatch, minutes=1)
    _invoke(tmp_path, "--auto")
    assert [p["trigger"] for p in _started(tmp_path)] == ["manual", "auto"]
    assert _ledger(tmp_path)["trigger"] == "auto"
    capsys.readouterr()
    run_doctor(str(tmp_path), limit=20, json_output=True)
    runs = json.loads(capsys.readouterr().out)["runs"]
    events = [event for run in runs for event in run["events"]]
    started = [e for e in events if e["event"] == "patrol_all_started" and e.get("role") == "host"]
    assert sorted(e.get("trigger") for e in started) == ["auto", "manual"]


def test_226_ac7_left_and_rejected_are_named_per_target_in_a_done_run(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=3)
    _use(_Fake(invalid=frozenset({"0"})), monkeypatch)
    code, payload = _invoke(tmp_path, "--all")
    assert (code, payload["outcome"]) == (0, "done")
    assert payload["targets"]["minutes"]["state"] == "left"


def test_226_ac6_stopping_a_manual_run_stops_only_that_run(tmp_path, monkeypatch, children):
    _seed(tmp_path, minutes=1)
    _put_ledger(tmp_path, outcome="running", finished_at=None, reason=None, trigger="manual", auto_stopped_at=None)
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": True}
    last = _ledger(tmp_path)
    assert (last["outcome"], last["stopped_at"], last["auto_stopped_at"]) == ("stopped_by_user", _NOW.isoformat(), None)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"
    # 実行前からの当日停止は手動の停止でも残る
    earlier = _ago(hours=1)
    _put_ledger(tmp_path, outcome="running", finished_at=None, reason=None, trigger="manual", auto_stopped_at=earlier)
    _invoke(tmp_path, "--stopped")
    assert _ledger(tmp_path)["auto_stopped_at"] == earlier
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"


def test_237_the_ledger_keeps_what_patrol_cannot_fix(tmp_path, monkeypatch, children):
    """#237: 整備では直らないタグの問題は、整備の結果から台帳の対象ごとの記録に写す（画面は件数を数え直さない）。

    Issue #355: 画面から直せない形の合わないタグは台帳に載せず、RunLog に残す。
    """
    _seed(tmp_path, minutes=1)
    _write(tmp_path / _WORK / "20261101_0900_古い形" / "TAG.md", "---\nsummary: 古い要約\n---\n")
    _use(_Fake(), monkeypatch)
    code, payload = _invoke(tmp_path, "--all")
    assert code == 0
    work = _ledger(tmp_path)["targets"]["work"]["problems"]
    assert work == {
        "unreadable": 0,
        "duplicates": [],
        "duplicates_total": 0,
        "broken_links": [],
        "broken_links_total": 0,
    }
    assert payload["targets"]["work"]["problems"] == work
    assert "mismatched" not in _ledger(tmp_path)["targets"]["minutes"]["problems"]
    assert _events_named(tmp_path, "work_tag_mismatched")[0]["reasons"] == ["unknown_key"]


def test_237_no_problems_are_recorded_for_a_rejected_rule(tmp_path, monkeypatch, children):
    _seed(tmp_path, works=1)
    _write(tmp_path / ".doggies/maintenance/work/MAINTENANCE.md", "---\norganize: nothing\n---\n")
    _use(_Fake(), monkeypatch)
    _invoke(tmp_path, "--all")
    entry = _ledger(tmp_path)["targets"]["work"]
    assert entry["state"] == "rejected" and "problems" not in entry


# ---------------------------------------------------------------------------
# Issue #238: 変更ありの確認に対応する自動整備が全対象を正常に終えたら、その確認から 60 分未満も調べ直さない
# ---------------------------------------------------------------------------


def _changed_check(project: Path, monkeypatch, **seed: int) -> str:
    """整備済みの案件に変更を足し、10 時の ``--due`` で変更ありを確認する。返す値は確認の識別子。"""
    _indexed(project, monkeypatch)
    _seed(project, **seed)
    _at(monkeypatch)
    payload = _invoke(project, "--due")[1]
    assert payload["due"] is True and payload["reason"] == "changed"
    assert payload["check_id"] == _check(project)["check_id"]
    return payload["check_id"]


def _auto(project: Path, check_id: str | None) -> tuple[int, dict]:
    return _invoke(project, "--auto", *(("--check-id", check_id) if check_id else ()))


def _settles(project: Path) -> list[dict]:
    runs = sorted((project_logs(project) / "doberman").glob("*-patrol-all*"))
    events = [json.loads(line) for run in runs for line in (run / "events.jsonl").read_text("utf-8").splitlines()]
    return [e["payload"] for e in events if e["event"] == "patrol_check_settled"]


@pytest.mark.parametrize("seed", [{"data": 1}, {}], ids=["changed", "unchanged"])
def test_238_ac1_settled_check_is_not_scanned_again_within_the_hour(tmp_path, monkeypatch, children, seed):
    if seed:
        check_id = _changed_check(tmp_path, monkeypatch, **seed)
        _at(monkeypatch, minutes=20)
        children.clear()
        code, payload = _auto(tmp_path, check_id)
        assert code == 0 and payload["outcome"] == "done" and children == ["data"]
        assert list(_ledger(tmp_path)["targets"]) == ["data"]  # 議事録・作業が実行記録に無くても省ける
        assert _check(tmp_path)["settled_by"] == payload["run_id"]
    else:
        _indexed(tmp_path, monkeypatch)
        assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    scans = _scans(monkeypatch)
    for minutes, seconds in ((25, 0), (59, 59)):
        _at(monkeypatch, minutes=minutes, seconds=seconds)
        payload = _invoke(tmp_path, "--due")[1]
        assert (payload["due"], payload["reason"]) == (False, "recently_checked") and scans == []
        assert _check(tmp_path)["checked_at"] == _NOW.isoformat()  # 省いても起点を延ばさない
    _at(monkeypatch, minutes=60)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


def test_238_ac2_the_run_after_a_changed_check_and_its_retry_are_not_held_back(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, minutes=2)
    # 起動しなかった: 期限内でも調べ直して時期と答える
    _at(monkeypatch, minutes=5)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "changed"
    check_id = payload["check_id"]
    # 起動した整備は抑えない。途中で止まれば片付けにせず、期限内でも再開する
    _use(_Fake(ok=0), monkeypatch)
    children.clear()
    code, payload = _auto(tmp_path, check_id)
    assert code != 0 and payload["outcome"] == "unfinished" and children == ["minutes"]
    assert "settled_by" not in _check(tmp_path)
    assert _settles(tmp_path)[-1] | {"check_id": None} == {"settled": False, "reason": "not_clean", "check_id": None}
    _at(monkeypatch, minutes=10)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "resume"


@pytest.mark.parametrize(
    "entry",
    [
        {"state": "left", "reason": "tried_this_run", "remaining": 1},
        {"state": "rejected"},
        {"state": "done", "failed": 1},
        {"state": "done", "remaining": 3},
        {"state": "done", "remaining": None},  # 件数不明（#246）
        {"state": "halted"},
        {"state": "pending"},
        {"state": "running"},
        None,  # 対象が空
    ],
)
def test_238_ac3_a_done_run_with_leftovers_does_not_settle_the_check(tmp_path, monkeypatch, children, entry):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    targets = {} if entry is None else {"work": patrol_all._fresh() | entry}
    last = {"run_id": "r", "outcome": "done", "targets": targets}
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-all") as log:
        patrol_all._settle_check(tmp_path, log, last, check_id)
    assert "settled_by" not in _check(tmp_path)
    assert _settles(tmp_path)[-1] == {"settled": False, "reason": "not_clean", "check_id": check_id}
    _at(monkeypatch, minutes=5)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "changed"


@pytest.mark.parametrize(
    "entry",
    [
        {"state": "done"},
        {"state": "done", "failed": 0},
        {"state": "done", "failed": 0, "remaining": None},
        {"state": "done", "failed": 0, "remaining": False},
        {"state": "done", "failed": 0, "remaining": ""},
        {"state": "done", "failed": 0, "remaining": 1},
        {"state": "done", "remaining": 0},
        {"state": "done", "remaining": 0, "failed": None},
        {"state": "done", "remaining": 0, "failed": False},
        {"state": "done", "remaining": 0, "failed": ""},
        {"state": "done", "remaining": 0, "failed": 1},
    ],
)
def test_246_ac1_unknown_counts_are_not_clean(entry):
    # 初期値を合成せず、対象の辞書をそのまま渡す（欠落を再現する）
    clean = {"state": "done", "failed": 0, "remaining": 0}
    assert patrol_all._clean({"outcome": "done", "targets": {"work": clean}}) is True
    for targets in ({"work": entry}, {"minutes": clean, "work": entry}):  # 正常な対象と混在しても同じ
        assert patrol_all._clean({"outcome": "done", "targets": targets}) is False


def test_246_ac3_a_clean_work_only_run_holds_the_check_for_the_hour(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    children.clear()
    code, payload = _auto(tmp_path, check_id)
    assert code == 0 and payload["outcome"] == "done"
    targets = _ledger(tmp_path)["targets"]
    assert list(targets) == ["work"]  # 他の対象は実行記録に無い
    entry = targets["work"]
    assert (entry["state"], entry["failed"], entry["remaining"]) == ("done", 0, 0)
    assert _check(tmp_path)["settled_by"] == payload["run_id"]
    scans = _scans(monkeypatch)
    _at(monkeypatch, minutes=59, seconds=59)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked" and scans == []
    _at(monkeypatch, minutes=60)
    assert _invoke(tmp_path, "--due")[1]["reason"] != "recently_checked" and scans


@pytest.mark.parametrize(
    "document",
    [
        {"format": 1, "checked_at": _ago(minutes=5), "reason": "changed", "settled_by": "r"},  # 識別子の無い旧記録
        {"format": 1, "checked_at": _ago(minutes=5), "reason": "changed", "check_id": 1, "settled_by": "r"},
        {"format": 1, "checked_at": _ago(minutes=5), "reason": "changed", "check_id": "a", "settled_by": None},
        {
            "format": 1,
            "checked_at": (_NOW + timedelta(minutes=1)).isoformat(),
            "reason": "changed",
            "check_id": "a",
            "settled_by": "r",
        },  # 未来  # fmt: skip
        {"format": 1, "checked_at": _ago(minutes=5), "reason": "skipped", "check_id": "a", "settled_by": "r"},
    ],
)
def test_238_ac3_broken_or_legacy_settled_records_are_not_trusted(tmp_path, monkeypatch, children, document):
    _indexed(tmp_path, monkeypatch)
    (tmp_path / _CHECK).write_text(json.dumps(document), "utf-8")
    scans = _scans(monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


def test_238_ac4_other_projects_and_manual_runs(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    other = tmp_path / "other"
    other_id = _changed_check(other, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    assert _auto(tmp_path, check_id)[1]["outcome"] == "done"
    # 別案件の確認には効かない（識別子も記録も案件ごと）
    assert _auto(other, check_id)[1]["outcome"] == "done"
    assert "settled_by" not in _check(other) and _settles(other)[-1]["reason"] == "check_mismatch"
    _at(monkeypatch, minutes=15)
    assert _invoke(other, "--due")[1]["reason"] == "not_yet"  # 調べ直した（変更は整備済み）
    assert other_id != check_id
    # 手動の --all は期限内でも実行でき、確認の時刻も片付けも変えない
    before = (tmp_path / _CHECK).read_bytes()
    _seed(tmp_path, data=1)
    children.clear()
    assert _invoke(tmp_path, "--all")[0] == 0 and "data" in children
    assert (tmp_path / _CHECK).read_bytes() == before
    # 手動にだけ識別子を渡すことはできない
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--all", "--check-id", check_id])
    assert result.exit_code == 2 and "--check-id" in result.output


def test_238_ac4_a_manual_success_alone_does_not_settle_a_changed_check(tmp_path, monkeypatch, children):
    _changed_check(tmp_path, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    assert _invoke(tmp_path, "--all")[1]["outcome"] == "done"
    assert "settled_by" not in _check(tmp_path)
    scans = _scans(monkeypatch)
    _at(monkeypatch, minutes=20)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


def test_238_ac5_disabled_stopped_and_busy_come_before_a_settled_check(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    assert _auto(tmp_path, check_id)[1]["outcome"] == "done"
    _at(monkeypatch, minutes=20)
    with patrol_all.acquire_patrol_lock(tmp_path):
        assert _invoke(tmp_path, "--due")[1]["reason"] == "running"
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    assert _invoke(tmp_path, "--due")[1]["reason"] == "disabled"
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    ledger = _ledger(tmp_path)
    _put_ledger(tmp_path, **(ledger | {"auto_stopped_at": _ago(minutes=-15)}))
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"


def test_238_ac6_logs_and_doctor_tell_why_a_scan_was_skipped(tmp_path, monkeypatch, children, capsys):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    _auto(tmp_path, check_id)
    assert _settles(tmp_path)[-1] == {"settled": True, "reason": None, "check_id": check_id}
    _at(monkeypatch, minutes=30)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    changed, skipped = (event["payload"] for event in _due_events(tmp_path)[-2:])
    assert (changed["reason"], changed["check_id"], changed["recorded"]) == ("changed", check_id, True)
    expected = {"reason": "recently_checked", "previous_reason": "changed", "previous_settled": True,
                "checked_age_s": 1800, "check_id": None}  # fmt: skip
    assert {key: skipped.get(key) for key in expected} == expected
    capsys.readouterr()
    run_doctor(str(tmp_path), limit=20, json_output=True)
    runs = json.loads(capsys.readouterr().out)["runs"]
    due = next(run for run in runs if run["run_kind"] == "patrol-due")
    [event] = [event for event in due["events"] if event["event"] == "patrol_due_checked"]
    assert (event["reason"], event["previous_settled"]) == ("recently_checked", True)
    settled = [e for run in runs for e in run["events"] if e["event"] == "patrol_check_settled"]
    assert settled and settled[0]["settled"] is True and settled[0]["check_id"] == check_id


def test_238_ac7_a_later_manual_run_keeps_the_settled_check_and_its_deadline(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    _at(monkeypatch, minutes=10)
    assert _auto(tmp_path, check_id)[1]["outcome"] == "done"
    _seed(tmp_path, data=1)
    _at(monkeypatch, minutes=20)
    assert _invoke(tmp_path, "--all")[1]["outcome"] == "done"
    scans = _scans(monkeypatch)
    _at(monkeypatch, minutes=30)  # CLI は毎回別のプロセスなので、再起動後と同じく記録だけで決まる
    payload = _invoke(tmp_path, "--due")[1]
    assert (payload["due"], payload["reason"], scans) == (False, "recently_checked", [])
    assert payload["last"]["trigger"] == "manual" and _check(tmp_path)["checked_at"] == _NOW.isoformat()
    _at(monkeypatch, minutes=60)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans
    # 手動の整備が途中で止まり再開する対象があれば、期限内でも再開を妨げない
    check_id = _changed_check(tmp_path / "again", monkeypatch, works=1)
    again = tmp_path / "again"
    _at(monkeypatch, minutes=10)
    assert _auto(again, check_id)[1]["outcome"] == "done"
    _seed(again, minutes=2)
    _use(_Fake(ok=0), monkeypatch)
    assert _invoke(again, "--all")[1]["outcome"] == "unfinished"
    _at(monkeypatch, minutes=20)
    assert _invoke(again, "--due")[1]["reason"] == "resume"


def test_238_ac8_only_the_latest_changed_check_with_its_own_id_is_settled(tmp_path, monkeypatch, children):
    first = _changed_check(tmp_path, monkeypatch, works=1)
    # 識別子なしの自動整備（旧 Desktop）は片付けにしない
    _at(monkeypatch, minutes=1)
    assert _auto(tmp_path, None)[1]["outcome"] == "done"
    assert "settled_by" not in _check(tmp_path) and _settles(tmp_path)[-1]["reason"] == "no_check_id"
    # 確認 A の後に確認 B が入ってから A の成功が届いても、B を片付けにしない
    _seed(tmp_path, data=1)
    _at(monkeypatch, minutes=2)
    second = _invoke(tmp_path, "--due")[1]["check_id"]
    assert second and second != first
    assert _auto(tmp_path, first)[1]["outcome"] == "done"
    assert "settled_by" not in _check(tmp_path) and _settles(tmp_path)[-1]["reason"] == "check_mismatch"
    _at(monkeypatch, minutes=3)
    scans = _scans(monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


def test_238_ac8_a_failed_write_does_not_settle_and_settling_scans_nothing(tmp_path, monkeypatch, children):
    check_id = _changed_check(tmp_path, monkeypatch, works=1)
    scans = _scans(monkeypatch)
    during: list[int] = []
    original = patrol_all._settle_check

    def counted(project, log, last, check_id):
        before = len(scans)
        original(project, log, last, check_id)
        during.append(len(scans) - before)

    monkeypatch.setattr(patrol_all, "_settle_check", counted)
    publish = patrol_all.pinned_files.publish_document

    def refuse(project, reldir, name, document):
        if name == patrol_all.CHECK_NAME:
            raise OSError("disk full")
        return publish(project, reldir, name, document)

    monkeypatch.setattr(patrol_all.pinned_files, "publish_document", refuse)
    _at(monkeypatch, minutes=10)
    assert _auto(tmp_path, check_id)[1]["outcome"] == "done"
    assert during == [0]
    assert "settled_by" not in _check(tmp_path) and _settles(tmp_path)[-1]["reason"] == "write_failed"
    monkeypatch.setattr(patrol_all.pinned_files, "publish_document", publish)
    _at(monkeypatch, minutes=20)
    scans.clear()
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet" and scans


# ---------------------------------------------------------------------------
# Issue #249・Issue #312: キーコンテクストの要否は案件に着いたときの確認（--due）が判定し、自動整備が反映する
# ---------------------------------------------------------------------------

_PROPOSALS = Path(".doggies/doberman/context-proposals.json")
_CHARTER = Path("0_KeyContext/charter.md")


def _bodies(monkeypatch) -> list[int]:
    """キーコンテクストの判定のために議事録の本文を読んだ回数（``minutes_ledger.current_bodies`` の呼び出し）。"""
    from doggies.commands.doberman import minutes_ledger

    calls: list[int] = []
    original = minutes_ledger.current_bodies

    def counted(project):
        calls.append(1)
        return original(project)

    monkeypatch.setattr(minutes_ledger, "current_bodies", counted)
    return calls


def _key_context(project: Path, chars: int) -> None:
    _write(project / _CHARTER, "あ" * chars)


def _proposals(project: Path) -> dict:
    return json.loads((project / _PROPOSALS).read_text(encoding="utf-8"))


def _reflector(monkeypatch, text: str | None = "# 既存\n- 反映した決定\n", error: Exception | None = None) -> list[str]:
    """自動反映の AI の代わり。``charter.md`` を ``text`` にする案を預ける（None なら「変更なし」）。"""
    from doggies.commands.doberman import context_reflect, digest
    from doggies.commands.doberman.context_mcp import DobermanTools

    prompts: list[str] = []

    async def digests(project, targets, **_):
        return digest.Digests("要点", list(targets), [])

    async def ask(project, backend_name, chat_key, prompt, log):
        prompts.append(prompt)
        if error is not None:
            raise error
        tools = DobermanTools(project, chat_key)
        if text is None:
            assert tools.call("context_file", {"command": "no_change"})["ok"]
            return
        version = tools.call("context_file", {"command": "read", "path": "charter.md"})["version"]
        staged = {"command": "propose", "path": "charter.md", "expected": version, "text": text}
        assert tools.call("context_file", staged)["ok"]

    monkeypatch.setattr(digest, "write_digests", digests)
    monkeypatch.setattr(context_reflect, "_ask", ask)
    return prompts


def _reflect_events(project: Path) -> list[tuple[str, str | None]]:
    """自動整備の host が残した ``patrol_context_reflect`` を、実行の順に。"""

    def order(run: Path) -> tuple[str, int]:
        match = doctor._RUN.fullmatch(run.name)
        assert match
        return match[1], int(match[3] or 1)

    runs = sorted((project_logs(project) / "doberman").glob("*-patrol-all*"), key=order)
    return [
        (event["payload"]["outcome"], event["payload"]["reason"])
        for run in runs
        for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if '"patrol_context_reflect"' in line
        for event in [json.loads(line)]
    ]


def test_249_ac1_recent_revisit_reads_no_minutes_for_key_context(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    first = _invoke(tmp_path, "--due")[1]
    assert first["reason"] == "not_yet" and first["context"]["status"] == "none"
    bodies = _bodies(monkeypatch)
    _seed(tmp_path, minutes=2)  # 60 分未満の新しい議事録は次の確認で拾う
    _at(monkeypatch, minutes=59, seconds=59)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "recently_checked" and "context" not in payload and bodies == []
    assert _due_events(tmp_path)[-1]["payload"]["context"] is None
    _at(monkeypatch, minutes=60)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "changed" and payload["context"]["status"] == "due" and bodies
    assert "chat_key" not in payload["context"]  # 会話は作らない（Issue #312）


def test_312_auto_reflects_new_minutes_after_the_folder_targets(tmp_path, monkeypatch, children):
    """Issue #312 AC-1・AC-5: 自動整備は、対象のフォルダを片付けた後に確定事項を反映する。会話も返事待ちも作らない。"""
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["context"]["status"] == "none"
    prompts = _reflector(monkeypatch)
    _seed(tmp_path, minutes=2)
    _at(monkeypatch, minutes=60)
    payload = _invoke(tmp_path, "--due")[1]
    assert (payload["due"], payload["context"]["status"]) == (True, "due")
    assert payload["context"]["waiting"] == []
    children.clear()
    assert _invoke(tmp_path, "--auto", "--check-id", payload["check_id"])[0] == 0
    assert children == ["minutes", "context"]
    assert (tmp_path / _CHARTER).read_text(encoding="utf-8") == "# 既存\n- 反映した決定\n"
    assert len(prompts) == 1 and "新たに判断する議事録（1 件）" in prompts[0]  # 2 件目は 1 件目と同じ本文ではない
    assert _reflect_events(tmp_path)[-1] == ("ran", None)
    assert not (tmp_path / ".doggies/doberman/chats").exists()
    assert _proposals(tmp_path)["chats"] == {} and "reflect" not in _proposals(tmp_path)["arrivals"]

    # 反映した後は要らない。60 分以内の再訪は読まず、60 分後も議事録が同じなら AI を呼ばない
    _at(monkeypatch, minutes=120)
    payload = _invoke(tmp_path, "--due")[1]
    assert (payload["due"], payload["context"]["status"]) == (False, "none")
    children.clear()
    assert _invoke(tmp_path, "--auto")[0] == 0 and children == [] and len(prompts) == 1
    assert _reflect_events(tmp_path)[-1] == ("not_due", None)


def test_312_context_alone_starts_the_reflection(tmp_path, monkeypatch, children):
    """Issue #312 AC-1: フォルダの整備が要らなくても、空の文書があれば判定が ``due`` を返し、自動整備が反映する。"""
    _indexed(tmp_path, monkeypatch)
    _reflector(monkeypatch, "# 目的\n- 議事録から作成\n")
    _write(tmp_path / _CHARTER, "\n")
    payload = _invoke(tmp_path, "--due")[1]
    assert (payload["due"], payload["reason"], payload["context"]["status"]) == (False, "not_yet", "due")
    from doggies.commands.doberman import context_proposals

    assert context_proposals.unlaunched(tmp_path) == ["reflect"]
    children.clear()
    code, result = _invoke(tmp_path, "--auto")
    assert (code, result["reason"]) == (0, "not_yet") and children == ["context"]
    assert (tmp_path / _CHARTER).read_text(encoding="utf-8") == "# 目的\n- 議事録から作成\n"
    assert context_proposals.unlaunched(tmp_path) == []


def test_312_manual_patrol_does_not_reflect(tmp_path, monkeypatch, children):
    """Issue #312 AC-5: 手動の一括整備は、キーコンテクストを自動では書かない。"""
    _indexed(tmp_path, monkeypatch)
    prompts = _reflector(monkeypatch)
    _write(tmp_path / _CHARTER, "")
    children.clear()
    assert _invoke(tmp_path, "--all")[0] == 0
    assert "context" not in children and prompts == []
    assert (tmp_path / _CHARTER).read_text(encoding="utf-8") == ""
    assert _reflect_events(tmp_path) == [("not_due", None)]  # _indexed の自動整備の分だけ


def test_312_failed_reflection_keeps_the_patrol_result_and_retries_at_the_next_check(tmp_path, monkeypatch, children):
    """Issue #312 AC-4: 自動反映の失敗は整備の結果を変えず、既存を保ち、次の確認（60 分後）がやり直す。"""
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["context"]["status"] == "none"
    prompts = _reflector(monkeypatch, error=RuntimeError("provider"))
    _seed(tmp_path, minutes=2)
    _at(monkeypatch, minutes=60)
    payload = _invoke(tmp_path, "--due")[1]
    code, result = _invoke(tmp_path, "--auto", "--check-id", payload["check_id"])
    assert (code, result["outcome"]) == (0, "done") and len(prompts) == 1
    assert (tmp_path / _CHARTER).read_text(encoding="utf-8") == "# 既存\n"
    assert _reflect_events(tmp_path)[-1] == ("ran", None)  # 子は起きた。結果は子の run（失敗）にある
    [child] = [
        run
        for run in (project_logs(tmp_path) / "doberman").glob("*-patrol-all*")
        if "context_reflect_failed" in (run / "events.jsonl").read_text(encoding="utf-8")
    ]
    assert doctor.inspect_run(tmp_path, child)["failures"]

    # 60 分以内は調べ直さない（失敗した反映は次の確認を待つ、#249 AC-7）
    _at(monkeypatch, minutes=90)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    _reflector(monkeypatch)
    _at(monkeypatch, minutes=120)
    payload = _invoke(tmp_path, "--due")[1]
    assert (payload["due"], payload["context"]["status"]) == (False, "due")
    assert _invoke(tmp_path, "--auto")[0] == 0
    assert (tmp_path / _CHARTER).read_text(encoding="utf-8") == "# 既存\n- 反映した決定\n"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("child_failed", ("warning", "ran", None, 1)),
        ("reflected", ("info", "ran", None, 0)),
        ("not_due", ("info", "not_due", None, None)),
        ("check_error", ("error", "failed", "OSError", None)),
        ("launch_error", ("error", "failed", "OSError", None)),
    ],
)
def test_508_reflection_failure_is_a_warning_in_the_host_log(tmp_path, monkeypatch, children, case, expected):
    """Issue #508: 反映できなかった回を親のログのレベルで見分ける。整備の結果と、後の索引の判定は変えない。"""
    from doggies.commands.doberman import context_proposals

    def busy(*_args, **_kwargs):
        raise OSError("busy")

    _indexed(tmp_path, monkeypatch)
    if case != "not_due":
        _write(tmp_path / _CHARTER, "")
    _reflector(monkeypatch, error=RuntimeError("provider") if case == "child_failed" else None)
    if case == "check_error":
        monkeypatch.setattr(context_proposals, "reflect_due", busy)
    if case == "launch_error":
        monkeypatch.setattr(confinement, "reexec_confined", busy)
    refreshed: list[Path] = []
    monkeypatch.setattr(patrol_all.index_refresh, "automatic", lambda project, *_: refreshed.append(project))
    logs = tmp_path / ".doggies/logs/doberman"
    before = set(logs.iterdir())
    code, result = _invoke(tmp_path, "--auto")
    events = [
        json.loads(line)
        for run in set(logs.iterdir()) - before
        for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    [event] = [event for event in events if event["event"] == "patrol_context_reflect"]
    payload = event["payload"]
    assert (event["level"], payload["outcome"], payload["reason"], payload["rc"]) == expected
    assert (code, result["outcome"]) == (0, "done") and len(refreshed) == 1


def test_312_stop_during_the_reflection_is_a_stop_for_the_day(tmp_path, monkeypatch, children):
    """Issue #312: フォルダの対象を終えた後の自動反映の途中で止めても、当日は自動で始めない。"""
    from doggies.commands.doberman import context_proposals

    _indexed(tmp_path, monkeypatch)
    _write(tmp_path / _CHARTER, "")
    assert _invoke(tmp_path, "--due")[1]["context"]["status"] == "due"
    context_proposals.begin(tmp_path, "run")  # 反映の途中で、利用者が止めた
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": True}
    assert _ledger(tmp_path)["auto_stopped_at"] and _ledger(tmp_path)["outcome"] == "done"
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "stopped_today" and "context" not in payload
    assert _invoke(tmp_path, "--stopped")[1] == {"recorded": False}


def test_249_ac2_key_context_edits_are_checked_for_tidy(tmp_path, monkeypatch, children):
    """キーコンテクストだけを上限超えに編集した: 他の対象に変更が無くても整理を判定する。"""
    from doggies.commands.doberman import context_proposals

    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["context"]["status"] == "none"
    _key_context(tmp_path, 6000)
    _at(monkeypatch, minutes=120)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "not_yet" and payload["context"]["status"] == "none"
    tidy = payload["context"]["tidy_start"]["chat_key"]
    # 同じ入力（同じ版）に出し終えたら、次の確認で重ねて提案しない
    context_proposals.tidy_turn(tmp_path, tidy)
    context_proposals.tidy_proposed(tmp_path, tidy)
    _at(monkeypatch, minutes=180)
    payload = _invoke(tmp_path, "--due")[1]
    assert "tidy_start" not in payload["context"]
    assert [row["chat_key"] for row in payload["context"]["waiting"]] == [tidy]


def test_249_ac3_disabled_stopped_and_running_start_no_key_context_check(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    _key_context(tmp_path, 6000)
    prompts = _reflector(monkeypatch)
    bodies = _bodies(monkeypatch)
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "false"])
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "disabled" and "context" not in payload
    assert _invoke(tmp_path, "--auto")[0] == 0  # 無効なら、自動反映もしない
    CliRunner().invoke(cli, ["project", "settings", "set", str(tmp_path), "doberman.auto_patrol", "true"])
    _put_ledger(tmp_path, outcome="stopped_by_user", stopped_at=_ago(minutes=5), auto_stopped_at=_ago(minutes=5))
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "stopped_today" and "context" not in payload
    assert _invoke(tmp_path, "--auto")[0] == 0  # 当日停止でも同じ
    with patrol_all.acquire_patrol_lock(tmp_path):
        payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "running" and "context" not in payload
    assert bodies == [] and prompts == [] and not (tmp_path / _PROPOSALS).exists()


def test_249_ac6_failed_or_unlaunched_checks_are_checked_again(tmp_path, monkeypatch, children):
    from doggies.commands.doberman import context_proposals

    _indexed(tmp_path, monkeypatch)
    # 判定そのものが失敗した: 確認を記録しないので、60 分を待たずに調べ直す
    original = context_proposals.plan
    monkeypatch.setattr(context_proposals, "plan", lambda project: (_ for _ in ()).throw(OSError("busy")))
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "not_yet" and payload["context"] == {"status": "failed", "reason": "OSError"}
    assert not (tmp_path / _CHECK).exists()
    monkeypatch.setattr(context_proposals, "plan", original)
    _at(monkeypatch, minutes=1)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "not_yet" and payload["context"]["status"] == "none"

    # 要ると判定したが、自動整備が始まらなかった: 60 分以内でも調べ直す
    _write(tmp_path / _CHARTER, "")
    _at(monkeypatch, minutes=61)
    assert _invoke(tmp_path, "--due")[1]["context"]["status"] == "due"
    _at(monkeypatch, minutes=62)
    retry = _invoke(tmp_path, "--due")[1]
    assert retry["reason"] == "not_yet" and retry["context"]["status"] == "due"
    assert _due_events(tmp_path)[-1]["payload"]["unlaunched"] == ["reflect"]
    entry = doctor._vocabulary_entry("patrol_due_checked", _due_events(tmp_path)[-1]["payload"])
    assert (entry["context"], entry["unlaunched"]) == ("due", ["reflect"])
    failed = doctor._vocabulary_entry("context_check_failed", {"reason": "OSError"})
    assert failed["reason"] == "OSError"


def test_249_unlaunched_records_do_not_keep_forcing_rechecks(tmp_path, monkeypatch, children):
    from doggies.commands.doberman import context_proposals

    _indexed(tmp_path, monkeypatch)
    _key_context(tmp_path, 6000)
    assert _invoke(tmp_path, "--due")[1]["context"]["tidy_start"]  # 割り当てたが起動しなかった
    _key_context(tmp_path, 100)  # 上限以下に戻した
    _at(monkeypatch, minutes=5)
    payload = _invoke(tmp_path, "--due")[1]
    assert payload["reason"] == "not_yet" and "tidy_start" not in payload["context"]
    assert context_proposals.unlaunched(tmp_path) == []
    _at(monkeypatch, minutes=10)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"


def test_425_personal_catalog_follows_shared_check(tmp_path, monkeypatch, children):
    from doggies.commands.index import database, files

    owner = "a@local"
    monkeypatch.setattr(files, "owner_name", lambda: owner)
    monkeypatch.setattr(files, "device_id", lambda: "b" * 32)
    _indexed(tmp_path, monkeypatch)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "not_yet"
    a = files.published(tmp_path, owner)
    assert a
    owner = "b@local"
    assert files.published(tmp_path, owner) is None
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    b = files.published(tmp_path, owner)
    assert b and files.published(tmp_path, "a@local") == a
    assert database.read(b, owner, "query", "select count(*) from _objects")["rows"] == [(1,)]
    owner = "a@local"
    _at(monkeypatch, minutes=61)
    _seed(tmp_path, minutes=2)
    due = _invoke(tmp_path, "--due")[1]
    assert due["due"]
    assert _invoke(tmp_path, "--auto", "--check-id", due["check_id"])[0] == 0
    owner = "b@local"
    missing = next((tmp_path / _MINUTES).rglob("*001.md"))
    data = missing.read_bytes()
    missing.unlink()
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"
    assert files.published(tmp_path, owner) == b
    missing.write_bytes(data)
    _invoke(tmp_path, "--due")
    updated = files.published(tmp_path, owner)
    assert database.read(updated, owner, "query", "select count(*) from _objects")["rows"] == [(2,)]
    _invoke(tmp_path, "--due")
    assert files.published(tmp_path, owner) == updated


def test_425_personal_catalog_honors_disabled_and_stopped(tmp_path, monkeypatch, children):
    from doggies.commands.index import files

    monkeypatch.setattr(files, "owner_name", lambda: "a@local")
    _indexed(tmp_path, monkeypatch)
    _invoke(tmp_path, "--due")
    monkeypatch.setattr(files, "owner_name", lambda: "b@local")
    with monkeypatch.context() as patch:
        patch.setattr(patrol_all, "_enabled", lambda project: False)
        assert _invoke(tmp_path, "--due")[1]["reason"] == "disabled"
    _put_ledger(tmp_path, outcome="stopped_by_user", auto_stopped_at=_NOW.isoformat())
    assert _invoke(tmp_path, "--due")[1]["reason"] == "stopped_today"
    assert files.published(tmp_path, "b@local") is None


# --- Issue #506: 自動反映の直後に、反映した後の版で整理の会話を割り当てて知らせる ---


def _auto_lines(project: Path, *args: str) -> list[dict]:
    code, lines = _invoke_lines(project, *(args or ("--auto",)))
    assert code == 0
    return lines


def _assigned(lines: list[dict]) -> list[dict]:
    return [line["payload"] for line in lines if line["event"] == "context_tidy_assigned"]


def _tidy_checks(project: Path) -> list[tuple[str, int]]:
    """反映の直後の判定（``trigger`` が ``reflected``）の結果と字数を、``doctor`` が読む形から。"""
    root = project_logs(project) / "doberman"
    return [
        (entry["outcome"], entry["total"])
        for run in sorted(root.glob("*-patrol-all*"))
        for entry in doctor.inspect_run(project, run)["events"]
        if entry["event"] == "context_tidy_check" and entry["trigger"] == "reflected"
    ]


def _new_minutes_due(project: Path, monkeypatch, chars: int) -> str | None:
    """整備済みの案件に新しい議事録を 1 件足し、60 分後に着く。反映前の判定では整理を割り当てない。"""
    _indexed(project, monkeypatch)
    assert _invoke(project, "--due")[1]["context"]["status"] == "none"  # いまある議事録を基準にする
    _write(project / "0_KeyContext" / "stakeholders.md", "関")
    _key_context(project, chars - 1)
    _seed(project, minutes=2)
    _at(monkeypatch, minutes=60)
    payload = _invoke(project, "--due")[1]
    assert payload["context"]["status"] == "due" and "tidy_start" not in payload["context"]
    return payload.get("check_id")


@pytest.mark.parametrize(("before", "after"), [(100, 5000), (100, 5001), (5901, 6986)])
def test_506_ac1_ac2_reflected_version_is_judged_at_once(tmp_path, monkeypatch, children, before, after):
    from doggies.commands.doberman import context_proposals

    check_id = _new_minutes_due(tmp_path, monkeypatch, before)
    _reflector(monkeypatch, "い" * (after - 1))
    lines = _auto_lines(tmp_path, "--auto", "--check-id", str(check_id))
    tidy = _proposals(tmp_path)["arrivals"].get("tidy")
    if after <= 5000:
        assert _assigned(lines) == [] and tidy is None
        assert _tidy_checks(tmp_path) == [("within", after)]
        return
    [assigned] = _assigned(lines)
    assert assigned["text"] == context_proposals.TIDY_PROMPT and tidy["chat_key"] == assigned["chat_key"]
    assert tidy["key"] == context_proposals._key_context(tmp_path)[1]  # 反映した後の版
    assert _tidy_checks(tmp_path) == [("assigned", after)]

    # AC-11: 会話が始まっていれば、60 分以内の再訪は調べ直さない。始まっていなければ調べ直し、同じ会話を答える
    _at(monkeypatch, minutes=61)
    assert _invoke(tmp_path, "--due")[1]["context"]["tidy_start"]["chat_key"] == assigned["chat_key"]
    context_proposals.tidy_turn(tmp_path, assigned["chat_key"])
    context_proposals.tidy_proposed(tmp_path, assigned["chat_key"])
    _at(monkeypatch, minutes=62)
    assert _invoke(tmp_path, "--due")[1]["reason"] == "recently_checked"


def test_506_ac6_no_change_also_assigns(tmp_path, monkeypatch, children):
    _new_minutes_due(tmp_path, monkeypatch, 5901)
    _reflector(monkeypatch, None)
    assert len(_assigned(_auto_lines(tmp_path))) == 1
    assert _tidy_checks(tmp_path) == [("assigned", 5901)]


def test_506_ac7_failed_reflection_assigns_nothing(tmp_path, monkeypatch, children):
    _new_minutes_due(tmp_path, monkeypatch, 5901)
    _reflector(monkeypatch, error=RuntimeError("provider"))
    before = _proposals(tmp_path)["arrivals"].get("tidy")
    assert _assigned(_auto_lines(tmp_path)) == []
    assert _tidy_checks(tmp_path) == [("reflect_failed", 5901)]
    assert _proposals(tmp_path)["arrivals"].get("tidy") == before


def test_506_ac7_minutes_left_after_the_reflection_assign_nothing(tmp_path, monkeypatch, children):
    from doggies.commands.doberman import context_reflect

    _new_minutes_due(tmp_path, monkeypatch, 5901)
    _reflector(monkeypatch, None)
    original = context_reflect.run_child

    def then_more_minutes(*args, **kwargs):
        code = original(*args, **kwargs)
        _seed(tmp_path, minutes=3)  # 反映の後に届いた
        return code

    monkeypatch.setattr(context_reflect, "run_child", then_more_minutes)
    assert _assigned(_auto_lines(tmp_path)) == []
    assert _tidy_checks(tmp_path) == [("reflect_due", 5901)]
    assert "reflect" not in _proposals(tmp_path)["arrivals"]  # 60 分の省略を解かない（AC-11）


def test_506_ac9_the_notice_comes_before_the_personal_index(tmp_path, monkeypatch, children):
    from doggies.commands.doberman import event_handlers

    check_id = _new_minutes_due(tmp_path, monkeypatch, 5901)
    _reflector(monkeypatch, None)
    order: list[str] = []
    write = event_handlers.write_jsonl_line
    monkeypatch.setattr(
        event_handlers, "write_jsonl_line", lambda out, record: (order.append(record["event"]), write(out, record))[1]
    )
    monkeypatch.setattr(patrol_all.index_refresh, "automatic", lambda *_: order.append("index"))
    _auto_lines(tmp_path, "--auto", "--check-id", str(check_id))
    assert order == ["patrol_all_completed", "context_tidy_assigned", "index"]


def test_506_ac10_manual_and_unneeded_reflection_judge_nothing(tmp_path, monkeypatch, children):
    _indexed(tmp_path, monkeypatch)
    _key_context(tmp_path, 6000)
    assert _assigned(_auto_lines(tmp_path, "--auto")) == []  # 反映することが無い
    _seed(tmp_path, minutes=2)
    assert _assigned(_auto_lines(tmp_path, "--all")) == []
    assert _tidy_checks(tmp_path) == []


def test_506_failed_judgement_keeps_the_patrol_result_and_is_a_failure_in_doctor(tmp_path, monkeypatch, children):
    from doggies.commands.doberman import context_proposals

    _new_minutes_due(tmp_path, monkeypatch, 5901)
    _reflector(monkeypatch, None)

    def busy(*_args, **_kwargs):
        raise OSError("busy")

    monkeypatch.setattr(context_proposals, "tidy_after_reflect", busy)
    lines = _auto_lines(tmp_path)
    assert _assigned(lines) == [] and lines[-1]["payload"]["outcome"] == "done"
    [event] = _events_named(tmp_path, "patrol_context_tidy_failed")
    assert event["reason"] == "OSError"
    assert doctor._vocabulary_entry("patrol_context_tidy_failed", event)["reason"] == "OSError"
