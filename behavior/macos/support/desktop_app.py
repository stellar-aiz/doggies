"""macOS で desktop の開発用ビルドを起動・終了する部品（#3454）。

`npm run tauri -- dev --features webdriver` で、埋め込みの WebDriver の窓口つきの desktop を起動する。
dev server（vite）の port と試験用の HOME（fixture HOME）は、env provisioner（`scripts/env-provision provision <id>`）が
払い出すものを使う（`make desktop-dev` と同じ）。

- **fixture HOME は dev server に渡す。** 画面側は ``VITE_DOGGIES_FIXTURE_HOME`` を vite の起動時に読む。渡し忘れると
  利用者の実際のプロジェクトの一覧が出る（#3454 の spike で観測）。fixture HOME が確かめられなければ起動しない
- **終了は起動したプロセスグループごと止める。** 名前で探して止める方法は、起動の仕方によって漏れた（同 spike）
- 起動の出力は結果フォルダの ``desktop.log`` に残す（憲章 5）
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from behavior.support import webdriver
from doggies.paths import user_config_dir

#: 窓口が応答するまでの上限。初回は desktop の Rust のコンパイルを含むので長めに取る
READY_TIMEOUT_S = 900
#: 止めるときに SIGTERM の後で待つ時間。過ぎたら SIGKILL
STOP_GRACE_S = 10
_PROVISION_TIMEOUT_S = 600


@dataclass(frozen=True)
class LaunchPlan:
    """起動に使うコマンド・env・置き場。``describe()`` は結果に残す（env の中身は残さない）。"""

    argv: list[str]
    cwd: Path
    env: dict[str, str] = field(repr=False)
    dev_url: str
    webdriver_port: int
    fixture_home: Path

    def describe(self) -> dict[str, Any]:
        return {
            "argv": self.argv,
            "cwd": str(self.cwd),
            "dev_url": self.dev_url,
            "webdriver_port": self.webdriver_port,
            "fixture_home": str(self.fixture_home),
        }


def precondition_problem(repo: Path) -> str | None:
    """desktop を起動できない理由（取得の案内つき）。起動できるなら ``None``。"""
    if sys.platform != "darwin":
        return f"macOS 以外（{sys.platform}）では、この起動の仕方を使わない"
    if shutil.which("npm") is None:
        return "npm が見つからない（desktop の開発には Node.js 20+ と npm が要る）"
    if shutil.which("cargo") is None:
        return "cargo が見つからない（desktop の開発には Rust のツールチェインが要る）"
    if not (repo / "desktop" / "node_modules").is_dir():
        return "desktop/node_modules が無い（`cd desktop && npm install` を先に流す）"
    if not (repo / "desktop" / "src-tauri" / "binaries" / "doggies").is_dir():
        return "desktop に同梱する doggies core が無い（`make desktop-sidecar-check` の案内に従って用意する）"
    return None


def provision(repo: Path) -> dict[str, Any]:
    """env provisioner で dev server の port と fixture HOME を払い出す（id は checkout のフォルダ名）。"""
    proc = subprocess.run(  # noqa: S603
        [str(repo / "scripts" / "env-provision"), "provision", repo.name],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_PROVISION_TIMEOUT_S,
        check=False,
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    if proc.returncode != 0 or not lines:
        raise RuntimeError(f"env-provision provision が失敗した（returncode={proc.returncode}）: {proc.stderr[-400:]}")
    found = json.loads(lines[-1])
    if not found.get("ready"):
        raise RuntimeError(f"env-provision provision が ready にならなかった: {found.get('diagnostics')}")
    return found


def fixture_home_problem(fixture_home: str | None) -> str | None:
    """fixture HOME を dev server に渡せない理由。渡せるなら ``None``（利用者の実際の一覧を出さないための確認）。"""
    if not fixture_home:
        return (
            "env provisioner が fixture HOME（desktop_home）を返さなかった。"
            "利用者の実際のプロジェクトを出さないため起動しない"
        )
    registry = user_config_dir(Path(fixture_home)) / "projects.json"
    if not registry.is_file():
        return (
            f"fixture HOME にプロジェクトの登録（{registry}）が無い。利用者の実際のプロジェクトを出さないため起動しない"
        )
    return None


def free_port() -> int:
    """127.0.0.1 で空いているポート。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def plan(repo: Path, provisioned: dict[str, Any], webdriver_port: int) -> LaunchPlan:
    """`make desktop-dev` と同じ dev server の指定に、feature ``webdriver`` と窓口のポートを足した起動。

    dev server の指定（``devUrl``・``--strictPort``・``VITE_DOGGIES_FIXTURE_HOME``）は、``Makefile`` の
    ``desktop-dev`` の worktree の分岐と同じ形にしてある。あちらを変えたら、ここも合わせる。
    """
    dev_url = provisioned["endpoints"]["desktop_dev"]
    port = urlparse(dev_url).port
    fixture_home = provisioned["fixtures"]["desktop_home"]["path"]
    config = json.dumps(
        {"build": {"devUrl": dev_url, "beforeDevCommand": f"npm run dev -- --port {port} --strictPort"}}
    )
    env = {**os.environ, "TAURI_WEBDRIVER_PORT": str(webdriver_port), "VITE_DOGGIES_FIXTURE_HOME": fixture_home}
    return LaunchPlan(
        argv=["npm", "run", "tauri", "--", "dev", "--features", "webdriver", "--config", config],
        cwd=repo / "desktop",
        env=env,
        dev_url=dev_url,
        webdriver_port=webdriver_port,
        fixture_home=Path(fixture_home),
    )


class DesktopApp:
    """起動した desktop（npm・vite・desktop の実行ファイルを含むプロセスグループ）。"""

    def __init__(self, launch: LaunchPlan, log_path: Path) -> None:
        self.plan = launch
        self.log_path = log_path
        self._proc: subprocess.Popen[bytes] | None = None
        self.ready_s: float | None = None
        self.transport = webdriver.http_transport(f"http://127.0.0.1:{launch.webdriver_port}")

    def start(self, *, timeout: float = READY_TIMEOUT_S) -> None:
        """起動し、窓口が応答するまで待つ。途中で終わったり時間切れになったら止めてから例外を出す。"""
        started = time.monotonic()
        with self.log_path.open("ab") as log:
            self._proc = subprocess.Popen(  # noqa: S603
                self.plan.argv,
                cwd=self.plan.cwd,
                env=self.plan.env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # 止めるときにグループごと止める
            )
        try:
            self._wait_ready(started, timeout)
        except BaseException:
            self.stop()
            raise
        self.ready_s = round(time.monotonic() - started, 1)

    def _wait_ready(self, started: float, timeout: float) -> None:
        assert self._proc is not None
        while True:
            if self._proc.poll() is not None:
                raise RuntimeError(
                    f"desktop が窓口の準備の前に終わった（returncode={self._proc.returncode}）。{self.log_path} を見る"
                )
            try:
                if webdriver.status(self.transport).get("ready"):
                    return
            except OSError:
                pass  # まだ待ち受けていない
            if time.monotonic() - started > timeout:
                raise TimeoutError(f"desktop の窓口が {timeout} 秒以内に応答しなかった。{self.log_path} を見る")
            time.sleep(0.25)

    def stop(self) -> None:
        """プロセスグループに SIGTERM を送り、待っても終わらなければ SIGKILL を送る。"""
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=STOP_GRACE_S)
        except ProcessLookupError:
            pass
