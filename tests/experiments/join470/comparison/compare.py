"""#477 の測定セットを照合する。生ログ、任意の例外文、実行パスは出力しない。"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from tests.experiments.join470 import run

COMMITS = {
    "baseline": "add1719a740616351f93bed627760817efccb9ca",
    "direct": "3dcdcd63d3d460fcff9865b7d0d1c71c1a3680ae",
    "pydoll": "98fbd17eeebcfc96add866da3839ab3ea8fefe0e",
    "cdp-use": "f5c59637d53fcf716d5114ff73cfa86d99245437",
}
BASE = "159942781eec2e35984659c78cf6842feb75d082"
CASES = {f"{provider}-{case}": case for provider in ("teams", "google_meet") for case in run.CASES}
VERSIONS = {
    "baseline": {"playwright": "1.60.0"},
    "direct": {"websockets": "15.0.1"},
    "pydoll": {"pydoll-python": "3.0.1", "websockets": "16.1.1"},
    "cdp-use": {"cdp-use": "1.4.5", "websockets": "17.4"},
}
STATES = ("成功", "失敗", "未実施", "対象外")


def inspect_row(folder: Path, key: str, row: dict) -> str:
    expected = run.expected(CASES[key])
    if row["expected"] != expected or row["status"] not in STATES:
        raise ValueError(f"{key} の期待値または判定区分が不一致")
    if row["status"] != "成功":
        if not any(str(reason).strip() for reason in row["reasons"]):
            raise ValueError(f"{key} の理由なし")
        return row["status"]
    actual = row["actual"]
    raw = (folder / key / "audio.f32").read_bytes()
    _, errors = run.inspect_audio(raw, expected["audio"])
    if errors or row["reasons"] or any(actual.get(k) != v for k, v in expected.items()):
        raise ValueError(f"{key} の実測と成功判定が矛盾")
    return "成功"


def compare(root: Path, *, resolved: bool = False) -> dict:
    fixture = hashlib.sha256((run.ROOT / "meeting.html").read_bytes()).hexdigest()
    result = {}
    for name, commit in COMMITS.items():
        folder = root / name
        path = folder / "result.json"
        if not path.exists():
            result[name] = {"未測定": "結果なし。環境不足・打ち切りの別は要確認"}
            continue
        report = json.loads(path.read_text(encoding="utf-8"))
        if (report["candidate"], report["commit"], report["baseline"], report["fixture_sha256"]) != (
            name,
            commit,
            BASE,
            fixture,
        ):
            raise ValueError(f"{name} の方式・コミット・共通基準・入力のいずれかが不一致")
        versions = VERSIONS[name].copy()
        if resolved and name != "baseline":
            versions["websockets"] = "16.0"
        deps = report["dependencies"]
        if any(deps.get(k) != v for k, v in versions.items()) or (name != "baseline" and "playwright" in deps):
            raise ValueError(f"{name} の主要依存が測定条件と不一致")
        rows = {row["id"]: row for row in report["tests"]}
        if rows.keys() != CASES.keys() or len(rows) != len(report["tests"]):
            raise ValueError(f"{name} の試験 ID に過不足・重複あり")
        states = {key: inspect_row(folder, key, rows[key]) for key in CASES}
        counts = Counter(states.values())
        browsers = {row["actual"].get("browser") for row in rows.values()}
        result[name] = {
            "試験": states,
            "集計": {s: counts[s] for s in STATES},
            "環境": [report[k] for k in ("platform", "arch", "python")],
            "ブラウザ": sorted(b for b in browsers if b),
            "依存": {
                k: v
                for k, v in report["dependencies"].items()
                if k in ("playwright", "websockets", "cdp-use", "pydoll-python")
            },
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--resolved", action="store_true", help="既存ロックの版での追加試験")
    args = parser.parse_args()
    summary = compare(args.root, resolved=args.resolved)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    raise SystemExit(int(any(r.get("集計", {}).get("成功") != len(CASES) for r in summary.values())))
