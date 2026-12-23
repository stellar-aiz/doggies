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

ROOT = Path(__file__).resolve().parent
CASES = ("main", "child", "retry", "navigate", "broken", "silent", "declined", "cancel")
CANDIDATES = ("baseline", "direct", "pydoll", "cdp-use")
LENGTHS = {1: 4800, 2: 4800, 3: 137}


@contextmanager
def origin(content):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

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


def expected(case):
    if case in ("declined", "cancel"):
        return {"events": ["lobby", "cancel"] if case == "cancel" else [case], "audio": []}
    audio = [] if case in ("silent", "broken") else [1, 2, 3]
    return {
        "events": ["joined", "left"],
        "audio": audio,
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


async def measure(adapter, provider, case, origin_url, out):
    key = f"{provider}-{case}"
    work = out / key
    work.mkdir()
    goal = expected(case)
    row = {"id": key, "expected": goal, "actual": {}, "evidence": key}
    try:
        async with asyncio.timeout(40):
            actual = await adapter.run(provider, case, f"{origin_url}/?provider={provider}&case={case}", work)
        row["actual"] = actual
        actual["audio"], issues = inspect_audio((work / "audio.f32").read_bytes(), goal["audio"])
        issues.extend(k for k in goal if actual.get(k) != goal[k])
        row.update(status="失敗" if issues else "成功", reasons=issues)
    except (NotImplementedError, InterruptedError) as error:
        status = "対象外" if isinstance(error, NotImplementedError) else "未実施"
        row.update(status=status if str(error).strip() else "失敗", reasons=[str(error) or "理由なし"])
    except Exception as error:
        row.update(status="失敗", reasons=[type(error).__name__])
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
    with origin(html) as child, origin(html.replace(b"CHILD_ORIGIN", child.encode())) as url:
        for provider in ("teams", "google_meet"):
            for case in CASES:
                row = await measure(adapter, provider, case, url, args.out)
                report["tests"].append(row)
                print(row["id"], row["status"], row["reasons"], flush=True)
    (args.out / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return int(any(row["status"] != "成功" for row in report["tests"]))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
