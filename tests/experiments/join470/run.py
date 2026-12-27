"""#470 の各候補を同一の模擬会議と音声で検査する。共通部分は標準ライブラリのみ。"""

import argparse
import asyncio
import hashlib
import importlib.metadata
import importlib.util
import json
import platform
import struct
import subprocess
import threading
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CASES = ("main", "child", "retry", "navigate", "broken", "silent", "declined", "cancel")
CANDIDATES = ("baseline", "direct", "pydoll", "cdp-use")
LENGTHS = {1: 4800, 2: 4800, 3: 137}


@contextmanager
def origin(content: bytes, role, trace, *, worker: bytes | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if worker is not None and self.path == "/worker.js":
                body, mime = worker, "text/javascript"
            else:
                body, mime = content, "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            # 送信元のサーバーと文書の読み込み時のパスを、候補の返却値とは独立に記録する。
            path = urlsplit(self.path).path
            if path not in ("/", "/first", "/second") or self.headers.get("Content-Length") not in ("1", "3", "5"):
                self.send_error(400)
                return
            ids = self.rfile.read(int(self.headers["Content-Length"]))
            if ids not in (b"1", b"2,3", b"1,2,3"):
                self.send_error(400)
                return
            trace.append(f"{role}{path} {ids.decode()}")
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class Scenario:
    """各候補はブラウザ操作だけを渡す。入力順序と受理前の障害は全方式で共通。"""

    def __init__(self, case):
        self.case = case
        self.cancel_on_lobby = case == "cancel"
        self.received = asyncio.Event()
        self.attempts = 0
        self.rejected = 0

    def wrap(self, accept):
        async def deliver(payload):
            self.attempts += 1
            if self.case == "broken" or (self.case == "retry" and self.attempts == 1):
                self.rejected += 1
                raise RuntimeError("模擬送信失敗")
            await accept(payload)
            self.received.set()

        return deliver

    async def play(self, feed, navigate):
        if self.case == "navigate":
            await feed("child", [1])
            await self.received.wait()
            await navigate("/second")
            await feed("child", [2, 3])
        elif self.case not in ("silent", "declined", "cancel"):
            await feed("main" if self.case == "main" else "child", [1, 2, 3])


def expected(case):
    trace = {
        "main": ["main/ 1,2,3"],
        "navigate": ["child/first 1", "child/second 2,3"],
        "silent": [],
    }
    if case in ("declined", "cancel"):
        return {"events": ["lobby", "cancel"] if case == "cancel" else [case], "audio": [], "trace": [], "fault": False}
    audio = [] if case in ("silent", "broken") else [1, 2, 3]
    return {
        "events": ["joined", "left"],
        "audio": audio,
        "trace": trace.get(case, ["child/first 1,2,3"]),
        "fault": case in ("retry", "broken"),
        "incomplete": case == "broken",
        "reported": case == "broken",
        "recovered": case == "retry",
    }


def inspect_audio(raw, wanted):
    """保存した PCM の全サンプルを検査し、アダプターの自己申告には頼らない。"""
    ids = []
    offset = 0
    while offset < len(raw):
        sample = raw[offset : offset + 4]
        number = next((i for i in LENGTHS if sample == struct.pack("<f", i / 8)), None)
        if number is None or not raw.startswith(sample * LENGTHS[number], offset):
            return ids, ["破損または途中で切れた音声"]
        ids.append(number)
        offset += LENGTHS[number] * 4
    issues = []
    if Counter(wanted) - Counter(ids):
        issues.append("欠落")
    if Counter(ids) - Counter(wanted):
        issues.append("重複または余分な音声")
    if not issues and ids != wanted:
        issues.append("順序違い")
    return ids, issues


def load(name):
    path = ROOT / name / "adapter.py"
    if not path.is_file():
        raise SystemExit(f"{name} の adapter.py がありません")
    spec = importlib.util.spec_from_file_location("candidate", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{name} を読み込めません")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def measure(adapter, provider, case, html, out):
    key = f"{provider}-{case}"
    work = out / key
    work.mkdir()
    goal = expected(case)
    row = {"id": key, "expected": goal, "actual": {}, "evidence": key}
    scenario = Scenario(case)
    trace = []
    try:
        with (
            origin(html, "child", trace) as child,
            origin(html.replace(b"CHILD_ORIGIN", child.encode()), "main", trace) as url,
        ):
            async with asyncio.timeout(40):
                actual = await adapter.run(provider, scenario, f"{url}/?provider={provider}&case={case}", work)
        row["actual"] = actual
        actual.update(trace=trace, attempts=scenario.attempts, fault=scenario.rejected > 0)
        actual["audio"], issues = inspect_audio((work / "audio.f32").read_bytes(), goal["audio"])
        if goal["audio"] and not scenario.received.is_set():
            issues.append("受信経路の記録なし")
        issues.extend(k for k in goal if actual.get(k) != goal[k])
        row.update(status="失敗" if issues else "成功", reasons=issues)
    except (NotImplementedError, InterruptedError) as error:
        status = "対象外" if isinstance(error, NotImplementedError) else "未実施"
        row.update(status=status if str(error).strip() else "失敗", reasons=[str(error) or "理由なし"])
    except Exception as error:
        row.update(status="失敗", reasons=[type(error).__name__])
    row["actual"].setdefault("trace", trace)
    return row


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True, choices=CANDIDATES)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("出力先には新規ディレクトリを指定してください")
    adapter = load(args.candidate)
    args.out.mkdir(parents=True, exist_ok=False)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    report = {
        "candidate": args.candidate,
        "commit": commit,
        "baseline": subprocess.check_output(
            ["git", "log", "-1", "--format=%H", "--", "run.py", "meeting.html", "baseline"], cwd=ROOT, text=True
        ).strip()
        or commit,
        "platform": platform.system(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "dependencies": {d.name: d.version for d in importlib.metadata.distributions()},
        "reproduce": f"python tests/experiments/join470/run.py --candidate {args.candidate} --out NEW_DIR",
        "tests": [],
    }
    html = (ROOT / "meeting.html").read_bytes()
    report["fixture_sha256"] = hashlib.sha256(html).hexdigest()
    for provider in ("teams", "google_meet"):
        for case in CASES:
            row = await measure(adapter, provider, case, html, args.out)
            report["tests"].append(row)
            print(row["id"], row["status"], row["reasons"], flush=True)
    (args.out / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return int(any(row["status"] != "成功" for row in report["tests"]))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
