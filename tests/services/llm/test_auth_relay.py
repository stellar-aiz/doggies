"""通常ログイン配送の骨格（#2876 AC-8）。同じ 1 組のテストを Claude と Codex の provider で通す。

provider ごとに残るのは正本の読み方・写しの作り方・更新器・写しの判定だけで、それぞれの
テストは ``test_claude_credentials.py`` / ``test_codex_credentials.py`` が持つ。実資格情報は使わない。
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from doggies.services.llm import auth_relay, claude_credentials, codex_credentials
from doggies.services.runlog import RunLog
from tests.services.llm.test_codex_credentials import _jwt


def _claude(label: str, exp_in: float) -> str:
    oauth = {
        "accessToken": f"access-{label}",
        "refreshToken": "R1",
        "expiresAt": (time.time() + exp_in) * 1000,
        "scopes": ["user:inference"],
    }
    return json.dumps({"claudeAiOauth": oauth, "otherSecret": "must-not-copy"})


def _codex(label: str, exp_in: float) -> str:
    token = _jwt(label, time.time() + exp_in)
    tokens = {"id_token": token, "access_token": token, "refresh_token": "R1", "account_id": "acct"}
    return json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": tokens, "last_refresh": None})


def _claude_label(data: dict) -> str:
    return data["claudeAiOauth"]["accessToken"].removeprefix("access-")


def _codex_label(data: dict) -> str:
    payload = data["tokens"]["access_token"].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["label"]


@dataclasses.dataclass
class Case:
    provider: auth_relay.Provider
    make: object  # (label, exp_in) -> 正本の文字列
    label: object  # 写しの dict -> label

    def credentials(self, label: str = "A", exp_in: float = 3600) -> str:
        return self.make(label, exp_in)  # type: ignore[operator]


CASES = {
    "claude": Case(claude_credentials.PROVIDER, _claude, _claude_label),
    "codex": Case(codex_credentials.PROVIDER, _codex, _codex_label),
}


class _Store:
    def __init__(self, raw: str | None):
        self.raw = raw

    def __call__(self) -> str | None:
        return self.raw


@pytest.fixture(params=sorted(CASES))
def case(request) -> Case:
    return CASES[request.param]


@pytest.fixture
def home(tmp_path) -> Path:
    path = tmp_path / "config"
    path.mkdir()
    return path


def _relay(home: Path, case: Case, store: _Store, refresher=None) -> auth_relay.CredentialRelay:
    provider = dataclasses.replace(case.provider, read=store)
    return auth_relay.CredentialRelay(home, provider, refresher or (lambda *_: pytest.fail("期限前は更新しない")))


def _copy(home: Path, case: Case) -> dict:
    return json.loads((home / case.provider.filename).read_text(encoding="utf-8"))


def test_delivers_a_copy_without_refresh_token_and_follows_host_rotation(home, case):
    store = _Store(case.credentials("A"))
    relay = _relay(home, case, store)
    try:
        relay.tick()
        text = (home / case.provider.filename).read_text(encoding="utf-8")
        assert "R1" not in text and "must-not-copy" not in text
        assert case.label(_copy(home, case)) == "A"  # type: ignore[operator]
        assert case.provider.is_copy(_copy(home, case))
        relay.tick()  # 同じ世代は書き直さない
        store.raw = case.credentials("B")  # 利用者自身の CLI が更新した
        relay.tick()
        assert case.label(_copy(home, case)) == "B"  # type: ignore[operator]
    finally:
        relay.close()


def test_refreshes_near_expiry_and_delivers_the_saved_generation(home, case):
    store = _Store(case.credentials("A", exp_in=60))
    calls = []

    def refresher(provider, before, stop):
        calls.append(before)
        store.raw = case.credentials("B")
        return "saved"

    relay = _relay(home, case, store, refresher)
    try:
        relay.tick()
        assert len(calls) == 1 and "R1" not in calls[0]  # 子へ渡す写しを基準に呼ぶ
        assert case.label(_copy(home, case)) == "B"  # type: ignore[operator]
    finally:
        relay.close()


def test_three_attempts_per_generation_then_withdraws_when_expired(home, case):
    store = _Store(case.credentials("A", exp_in=60))
    attempts = []
    relay = _relay(home, case, store, lambda *_: attempts.append(1) or "save_unconfirmed")
    try:
        for _ in range(5):
            relay.next_refresh = 0.0
            relay.tick()
        assert len(attempts) == auth_relay.REFRESH_MAX_ATTEMPTS
        assert relay.last_status == "refresh_exhausted"
        assert case.label(_copy(home, case)) == "A"  # 期限前の世代は配り続ける
        store.raw = case.credentials("B", exp_in=60)  # 新しい世代では回数を数え直す
        relay.next_refresh = 0.0
        relay.tick()
        assert len(attempts) == auth_relay.REFRESH_MAX_ATTEMPTS + 1
        store.raw = case.credentials("B", exp_in=-1)
        relay.next_refresh = time.monotonic() + 60
        relay.tick()
        assert not (home / case.provider.filename).exists()
        assert relay.last_status == "expired_reauthenticate"
    finally:
        relay.close()


def test_backoff_between_attempts(home, case):
    attempts = []
    relay = _relay(home, case, _Store(case.credentials("A", exp_in=60)), lambda *_: attempts.append(1) or "x")
    try:
        relay.tick()
        relay.tick()
        assert len(attempts) == 1  # RETRY_SECONDS の間は即時に更新し直さない
    finally:
        relay.close()


def test_host_logout_withdraws_the_copy(home, case):
    store = _Store(case.credentials("A"))
    relay = _relay(home, case, store)
    try:
        relay.tick()
        store.raw = None
        relay.tick()
        assert not (home / case.provider.filename).exists()
        assert relay.last_status == "credentials_missing"
    finally:
        relay.close()


def test_start_raises_without_starting_the_watch(home, case):
    relay = _relay(home, case, _Store("{"))
    with pytest.raises(auth_relay.CredentialError, match="invalid_credentials"):
        relay.start()
    assert relay.thread is None
    assert not (home / case.provider.filename).exists()


def test_events_use_one_name_with_provider_and_no_values(home, case, tmp_path):
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        relay = _relay(home, case, _Store(case.credentials("A")))
        relay.start()
        relay.close()
    text = log.events_path.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert [row["payload"] for row in rows if row["event"] == auth_relay.EVENT] == [
        {"provider": case.provider.name, "outcome": "delivered", "route": "host_subscription"},
        {"provider": case.provider.name, "outcome": "stopped", "route": "host_subscription"},
    ]
    assert not any(row["event"].endswith(("claude_auth_relay", "codex_auth_relay")) for row in rows)
    assert "R1" not in text and "access-A" not in text


def test_close_joins_the_watch_thread(home, case, monkeypatch):
    monkeypatch.setattr(auth_relay, "POLL_SECONDS", 0.01)
    relay = _relay(home, case, _Store(case.credentials("A")))
    relay.start()
    relay.close()
    assert relay.thread is not None and not relay.thread.is_alive()


def test_watch_reports_delivery_failure_without_claiming_success(home, case, monkeypatch):
    store = _Store(case.credentials("A"))
    relay = _relay(home, case, store)
    events = []
    monkeypatch.setattr(auth_relay, "POLL_SECONDS", 0.01)
    relay.start()
    try:
        monkeypatch.setattr(relay, "event", lambda outcome, **kw: events.append(outcome))

        def fail(value):
            raise OSError("dummy failure")

        monkeypatch.setattr(relay.delivery, "write", fail)
        store.raw = case.credentials("B")
        deadline = time.monotonic() + 1
        while not events and time.monotonic() < deadline:
            time.sleep(0.01)
        assert events and set(events) == {"delivery_failed"}
        assert case.label(_copy(home, case)) == "A"  # type: ignore[operator]
    finally:
        relay.close()


def test_child_side_check_recognises_only_the_delivered_copy(home, case):
    """#2876 意思決定 #7: 子は自分の認証ファイルが写しかを見て、再試行の対象かを決める。"""
    path = home / case.provider.filename
    assert not auth_relay.delivered_copy(case.provider, home)  # 無い
    path.write_text(case.credentials("A"), encoding="utf-8")  # refresh token を持つ正本
    assert not auth_relay.delivered_copy(case.provider, home)
    path.write_text("{", encoding="utf-8")
    assert not auth_relay.delivered_copy(case.provider, home)
    path.write_text(case.provider.project(case.credentials("A"))[0], encoding="utf-8")
    assert auth_relay.delivered_copy(case.provider, home)


def test_start_relay_does_nothing_when_the_host_is_not_logged_in(home, case):
    provider = dataclasses.replace(case.provider, read=_Store(None))
    assert auth_relay.start_relay(home, provider) is None
    assert not (home / case.provider.filename).exists()


@pytest.mark.parametrize(("raw", "outcome"), [("{", "invalid_credentials"), ("expired", "expired_reauthenticate")])
def test_start_relay_names_why_it_cannot_deliver(home, case, tmp_path, monkeypatch, raw, outcome):
    if raw == "expired":
        raw = case.credentials("A", exp_in=-10)
        monkeypatch.setattr(auth_relay, "refresh", lambda *_: "save_unconfirmed")
    provider = dataclasses.replace(case.provider, read=_Store(raw))
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        with pytest.raises(auth_relay.CredentialError, match=outcome):
            auth_relay.start_relay(home, provider)
    rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
    outcomes = [row["payload"]["outcome"] for row in rows if row["event"] == auth_relay.EVENT]
    assert outcome in outcomes
    assert all(row["payload"]["provider"] == case.provider.name for row in rows if row["event"] == auth_relay.EVENT)
    assert not (home / case.provider.filename).exists()


def _dummy_updater(script: str):
    def updater(work: Path) -> auth_relay.Updater:
        return auth_relay.Updater([sys.executable, "-c", script], {"PATH": os.environ.get("PATH", "")}, b"{}\n")

    return updater


def test_refresh_waits_for_the_store_not_the_updater_reply(case, monkeypatch):
    """更新器が応答しても、正本に新しい世代が保存されなければ成功ではない。"""
    script = "import sys,time\nsys.stdin.readline()\nprint('{}', flush=True)\ntime.sleep(5)\n"
    before_raw = case.credentials("A", exp_in=10)
    provider = dataclasses.replace(case.provider, read=_Store(before_raw), updater=_dummy_updater(script))
    monkeypatch.setattr(auth_relay, "REFRESH_TIMEOUT", 0.3)
    before = provider.project(before_raw)[0]
    assert auth_relay.refresh(provider, before, threading.Event()) == "save_unconfirmed"


def test_refresh_reports_saved_from_the_store(case):
    store = _Store(case.credentials("A", exp_in=10))
    before = case.provider.project(store.raw)[0]  # type: ignore[arg-type]
    script = "import sys,time\nsys.stdin.readline()\ntime.sleep(5)\n"
    provider = dataclasses.replace(case.provider, read=store, updater=_dummy_updater(script))
    timer = threading.Timer(0.3, lambda: setattr(store, "raw", case.credentials("B")))
    timer.start()
    try:
        assert auth_relay.refresh(provider, before, threading.Event()) == "saved"
    finally:
        timer.join()


def test_refresh_cancellation_stops_the_updater(case, tmp_path):
    pidfile = tmp_path / "pid"
    script = (
        f"import os,time\nfrom pathlib import Path\nPath({str(pidfile)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(10)\n"
    )
    raw = case.credentials("A", exp_in=10)
    provider = dataclasses.replace(case.provider, read=_Store(raw), updater=_dummy_updater(script))
    stop = threading.Event()
    timer = threading.Timer(0.5, stop.set)
    timer.start()
    try:
        assert auth_relay.refresh(provider, provider.project(raw)[0], stop) == "cancelled"
        if pidfile.exists() and os.name != "nt":
            with pytest.raises(ProcessLookupError):
                os.kill(int(pidfile.read_text()), 0)
    finally:
        timer.join()


def _relay_events(log: RunLog) -> list[dict]:
    if not log.events_path.exists():
        return []
    rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
    return [row["payload"] for row in rows if row["event"] == auth_relay.EVENT]


def test_refresh_retries_removing_a_work_directory_still_held(case, tmp_path, monkeypatch):
    """#576: 更新器を止めた直後に Windows が作業ディレクトリを掴んでいても、やり直して消す。例外にしない。"""
    works: list[Path] = []
    real_rmtree = auth_relay.shutil.rmtree

    def held_twice(path):
        works.append(Path(path))
        if len(works) <= 2:
            raise PermissionError(32, "being used by another process", str(path))
        real_rmtree(path)

    monkeypatch.setattr(auth_relay.shutil, "rmtree", held_twice)
    monkeypatch.setattr(auth_relay, "CLEANUP_INTERVAL_SECONDS", 0)
    provider = dataclasses.replace(case.provider, updater=lambda work: None)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        assert auth_relay.refresh(provider, "", threading.Event()) == "cli_missing"
    assert len(works) == 3 and not works[0].exists()
    assert _relay_events(log) == []


def test_refresh_keeps_its_outcome_and_names_a_work_directory_it_cannot_remove(case, tmp_path, monkeypatch):
    """#576: やり直しても消せなければ、更新の outcome は変えずに ``work_cleanup_failed`` を残す。"""
    works: list[Path] = []

    def held(path):
        works.append(Path(path))
        raise PermissionError(32, "being used by another process", str(path))

    monkeypatch.setattr(auth_relay.shutil, "rmtree", held)
    monkeypatch.setattr(auth_relay, "CLEANUP_INTERVAL_SECONDS", 0)
    provider = dataclasses.replace(case.provider, updater=lambda work: None)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        assert auth_relay.refresh(provider, "", threading.Event()) == "cli_missing"
    monkeypatch.undo()
    assert len(works) == auth_relay.CLEANUP_ATTEMPTS
    works[0].rmdir()
    assert _relay_events(log) == [
        {"provider": case.provider.name, "outcome": "work_cleanup_failed", "route": "host_subscription"}
    ]


def test_watch_thread_records_into_the_callers_runlog(home, case, tmp_path, monkeypatch):
    """#576: 見張りのスレッドで呼ぶ更新（後片付けの記録）も、呼び出し側の RunLog に残る。"""
    store = _Store(case.credentials("A"))
    refreshed = threading.Event()

    def refresher(provider, before, stop):
        auth_relay.emit(provider.name, "work_cleanup_failed")
        refreshed.set()
        return "cancelled"

    monkeypatch.setattr(auth_relay, "POLL_SECONDS", 0.01)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        relay = _relay(home, case, store, refresher)
        relay.start()
        store.raw = case.credentials("A", exp_in=10)
        try:
            assert refreshed.wait(30)
        finally:
            relay.close()
    assert {"provider": case.provider.name, "outcome": "work_cleanup_failed", "route": "host_subscription"} in (
        _relay_events(log)
    )


def test_refresh_without_cli(case):
    provider = dataclasses.replace(case.provider, updater=lambda work: None)
    assert auth_relay.refresh(provider, "", threading.Event()) == "cli_missing"


@pytest.mark.parametrize("kind", ["pinned", "checked"])
def test_delivery_writes_atomically_and_refuses_a_swapped_home(tmp_path, kind):
    """OS の差し込み口。POSIX の dir fd 版と Windows の検査版を、どちらも POSIX で回す。"""
    if kind == "pinned" and os.name == "nt":
        pytest.skip("dir fd は POSIX のみ")
    cls = auth_relay.PinnedDelivery if kind == "pinned" else auth_relay.CheckedDelivery
    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("unchanged")
    if os.name != "nt":
        (home / "f.json").symlink_to(outside)
    delivery = cls(home, "f.json")
    try:
        delivery.write("first")
        delivery.write("second")
        assert outside.read_text() == "unchanged"
        assert (home / "f.json").read_text(encoding="utf-8") == "second"
        assert [p.name for p in home.iterdir()] == ["f.json"]
        if os.name != "nt":
            assert (home / "f.json").stat().st_mode & 0o777 == 0o600
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            home.rename(tmp_path / "moved")
            home.symlink_to(elsewhere, target_is_directory=True)
            with pytest.raises(OSError, match="replaced"):
                delivery.write("third")
            assert not (elsewhere / "f.json").exists()
    finally:
        delivery.close()


def test_delivery_refuses_a_symlinked_home(tmp_path):
    if os.name == "nt":
        pytest.skip("symlink の作成に権限が要る")
    home = tmp_path / "home"
    home.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        auth_relay.Delivery(home, "f.json")
