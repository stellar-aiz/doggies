"""push する前に、公開リポジトリに載せるべきでないもの（秘密情報・顧客名）を止める（#110）。

``scripts/pre-push.sh`` が git の pre-push の標準入力（``<local ref> <local sha> <remote ref>
<remote sha>`` の行）をそのまま渡す。どのリモートにもまだ無いコミットの差分だけを、1 回の
gitleaks で検査し、見つかれば exit 1 で push を止める。

- 秘密情報は gitleaks の既定のルールで見る。
- 顧客名は、公開リポジトリの外に置いた gitleaks の追加ルール（TOML）で見る。置き場は
  ``git config doggies.leakRules <パス>`` で指す。TOML には ``[extend] useDefault = true``
  を必ず書く（書かないと既定のルールが置き換わり、秘密情報の検査が黙って外れるので、
  書いていなければ止める）。指していなければ既定のルールだけで検査し、警告を出す。
- gitleaks が無い・エラーで終わった・レポートを読めないときも止める。検査できなかったものを
  黙って通さない。
- 表示するのはコミット・ファイル・行・ルール名・指紋だけで、見つけた値そのものは出さない
  （``--redact`` も付ける）。誤検出は指紋を ``.gitleaksignore`` に書いて除外する。

``run_gitleaks`` と ``format_findings`` は、Issue・PR の本文の検査（#112）からも
``gitleaks dir`` で使う。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

ZERO_SHA = "0" * 40
RULES_CONFIG_KEY = "doggies.leakRules"
INSTALL_HINT = (
    "gitleaks を入れてください: macOS は `brew install gitleaks`、"
    "Windows は `winget install gitleaks`（https://github.com/gitleaks/gitleaks）。"
)


class LeakCheckError(Exception):
    """検査できなかった（設定の誤り・gitleaks の失敗）。push は止める。"""


@dataclass(frozen=True)
class Finding:
    commit: str
    file: str
    line: int
    rule: str
    fingerprint: str


def push_log_opts(stdin_text: str, *, commit_exists) -> str | None:
    """pre-push の標準入力から、gitleaks の ``--log-opts`` を 1 つ作る。検査が要らなければ None。

    push する先端から辿れて、どのリモート追跡ブランチにも無いコミットを検査する（公開済みの
    ものは見ない）。リモート側の先端も、手元にあれば除外に足す。ブランチ削除は検査しない。
    """
    tips: list[str] = []
    known: list[str] = []
    for raw in stdin_text.splitlines():
        parts = raw.split()
        if len(parts) != 4 or parts[1] == ZERO_SHA:
            continue
        tips.append(parts[1])
        if parts[3] != ZERO_SHA and commit_exists(parts[3]):
            known.append(parts[3])
    if not tips:
        return None
    return " ".join([*tips, "--not", *known, "--remotes"])


def resolve_rules(configured: str | None) -> Path | None:
    """追加ルールの置き場を決める。未設定なら None。使えないファイルは ``LeakCheckError``。"""
    if not configured:
        return None
    path = Path(configured).expanduser()
    try:
        extend = tomllib.loads(path.read_text(encoding="utf-8")).get("extend", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise LeakCheckError(f"`{RULES_CONFIG_KEY}` が指すファイルを読めません: {path}（{exc}）") from exc
    if extend.get("useDefault") is not True:
        raise LeakCheckError(
            f"{path} に `[extend] useDefault = true` がありません。書かないと既定のルール（秘密情報）が外れます。"
        )
    return path


def run_gitleaks(gitleaks: str, target: list[str], rules: Path | None, cwd: Path) -> list[Finding]:
    """gitleaks を 1 回呼び、見つかったものを返す。失敗は ``LeakCheckError``。"""
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [gitleaks, *target, "--redact", "--no-banner", "--log-level", "error"]
        cmd += ["--report-format", "json", "--report-path", str(report), "--exit-code", "1"]
        if rules is not None:
            cmd += ["--config", str(rules)]
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
        if proc.returncode not in (0, 1):
            detail = (proc.stderr or proc.stdout).strip()
            raise LeakCheckError(f"gitleaks が失敗しました（exit {proc.returncode}）: {detail}")
        try:
            raw = json.loads(report.read_text(encoding="utf-8") or "[]")
        except (OSError, json.JSONDecodeError) as exc:
            raise LeakCheckError(f"gitleaks のレポートを読めませんでした: {exc}") from exc
    if proc.returncode == 1 and not raw:
        raise LeakCheckError("gitleaks が検出を報告しましたが、レポートが空でした。")
    return [
        Finding(
            commit=str(item.get("Commit", ""))[:10],
            file=str(item.get("File", "")),
            line=int(item.get("StartLine", 0)),
            rule=str(item.get("RuleID", "")),
            fingerprint=str(item.get("Fingerprint", "")),
        )
        for item in raw
    ]


def format_findings(findings: list[Finding]) -> str:
    lines = [f"公開リポジトリに載せるべきでないものが {len(findings)} 件見つかりました:"]
    for f in findings:
        lines.append(f"  - {f.commit} {f.file}:{f.line}  ルール: {f.rule}".replace("-  ", "- "))
        lines.append(f"    指紋: {f.fingerprint}")
    lines.append(
        "該当する行を消し、まだ push していないコミットなら履歴から消してから push し直してください。"
        "誤検出なら、指紋を .gitleaksignore に 1 行で足してください。"
    )
    return "\n".join(lines)


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def main(stdin_text: str) -> int:
    started = time.monotonic()
    root = Path.cwd()  # git は hook を作業ツリーの root で起動する

    def commit_exists(sha: str) -> bool:
        return _git(["cat-file", "-e", f"{sha}^{{commit}}"], root).returncode == 0

    log_opts = push_log_opts(stdin_text, commit_exists=commit_exists)
    if log_opts is None:
        return 0

    gitleaks = shutil.which("gitleaks")
    if gitleaks is None:
        print(f"check_push_leaks: gitleaks が見つからないため push を止めました。{INSTALL_HINT}", file=sys.stderr)
        return 1

    try:
        rules = resolve_rules(_git(["config", "--get", RULES_CONFIG_KEY], root).stdout.strip() or None)
        if rules is None:
            print(
                f"check_push_leaks: 警告: 顧客名は検査していません（`git config {RULES_CONFIG_KEY} <TOML のパス>` "
                "が未設定）。秘密情報だけを gitleaks の既定のルールで検査します。",
                file=sys.stderr,
            )
        findings = run_gitleaks(gitleaks, ["git", "--log-opts", log_opts, "."], rules, root)
    except LeakCheckError as exc:
        print(f"check_push_leaks: 検査できなかったため push を止めました: {exc}", file=sys.stderr)
        return 1

    elapsed = time.monotonic() - started
    if findings:
        print(format_findings(findings), file=sys.stderr)
        print(f"check_push_leaks: push を止めました（{elapsed:.1f} 秒）。", file=sys.stderr)
        return 1
    print(f"check_push_leaks: 問題は見つかりませんでした（{elapsed:.1f} 秒）。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    # git が渡す引数（<remote 名> <URL>）は使わない。範囲は全リモートを基準に決める。
    sys.exit(main(sys.stdin.read()))
