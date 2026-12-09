"""push する前に、公開リポジトリに載せるべきでないもの（秘密情報・顧客名）を止める（#110）。

``scripts/pre-push.sh`` が git の pre-push の引数（``<remote 名> <URL>``）と標準入力（``<local ref>
<local sha> <remote ref> <remote sha>`` の行）をそのまま渡す。push 先のリモートにまだ無いコミットを
検査し、見つかれば exit 1 で push を止める。

- 範囲は「push する先端から辿れて、push 先のリモートの追跡ブランチにも、push 先の今の先端にも
  無いコミット」。ほかのリモート（非公開の repo など）に載っているだけのコミットも検査する。
  初めてのリモートへの push では履歴全体を検査する。
- 見るのは、各コミットの差分（merge コミットは ``--remerge-diff`` で、競合の解決などで足した行も）
  とコミットメッセージ。タグのメッセージと ref 名は見ない。
- 秘密情報は gitleaks の既定のルールで見る。
- 顧客名は、公開リポジトリの外に置いた gitleaks の追加ルール（TOML）で見る。置き場は
  ``git config doggies.leakRules <パス>`` で指す。TOML には ``[extend] useDefault = true``
  を必ず書く（書かないと既定のルールが置き換わり、秘密情報の検査が黙って外れるので、
  書いていなければ止める）。指していなければ既定のルールだけで検査し、警告を出す。
- 設定は常に ``--config`` で渡し、環境変数（``GITLEAKS_CONFIG``・``GITLEAKS_CONFIG_TOML``）と
  repo の ``.gitleaks.toml`` には頼らない。これらが既定のルールを黙って置き換えるのを防ぐ。
- 行内の ``gitleaks:allow`` は効かせない（``--ignore-gitleaks-allow``）。除外はレビューできる
  ``.gitleaksignore`` だけ。
- gitleaks が無い・エラーで終わった・stderr に何か出した（git の失敗を exit 0 で返すことがある）・
  レポートを読めないときも止める。検査できなかったものを黙って通さない。
- 表示するのはコミット・ファイル・行・ルール名・指紋だけで、見つけた値そのものは出さない
  （``--redact`` も付ける）。誤検出は指紋を ``.gitleaksignore`` に書いて除外する。

``run_gitleaks`` と ``format_findings`` は、Issue・PR の本文の検査（#112）からも
``gitleaks dir`` で使う。
"""

from __future__ import annotations

import json
import os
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
DEFAULT_RULES_TOML = "[extend]\nuseDefault = true\n"
# gitleaks が --config より後の優先順で設定を拾う環境変数。子に渡さない。
CONFIG_ENV_VARS = ("GITLEAKS_CONFIG", "GITLEAKS_CONFIG_TOML")
MESSAGE_FILE = "(コミットメッセージ)"


class LeakCheckError(Exception):
    """検査できなかった（設定の誤り・gitleaks の失敗）。push は止める。"""


@dataclass(frozen=True)
class Finding:
    commit: str
    file: str
    line: int
    rule: str
    fingerprint: str


def push_revs(stdin_text: str, remote: str | None, *, commit_exists) -> list[str] | None:
    """pre-push の標準入力から、検査する範囲の rev の列（``git log`` に渡す形）を作る。要らなければ None。

    push する先端から辿れて、push 先のリモートの追跡ブランチ（``remote`` が設定済みのリモート名の
    ときだけ）にも、push 先の今の先端（手元にあるとき）にも無いコミット。ブランチ削除は検査しない。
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
    excludes = [*known]
    if remote is not None:
        excludes.append(f"--remotes={remote}")
    return [*tips, "--not", *excludes] if excludes else tips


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
    """gitleaks を 1 回呼び、見つかったものを返す。失敗は ``LeakCheckError``。

    ``rules`` が None なら、既定のルールだけの設定を一時ファイルで渡す（設定を gitleaks に探させない）。
    """
    env = {k: v for k, v in os.environ.items() if k not in CONFIG_ENV_VARS}
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        if rules is None:
            rules = Path(tmp) / "default.toml"
            rules.write_text(DEFAULT_RULES_TOML, encoding="utf-8")
        cmd = [gitleaks, *target, "--redact", "--no-banner", "--log-level", "error", "--ignore-gitleaks-allow"]
        cmd += ["--report-format", "json", "--report-path", str(report), "--exit-code", "1"]
        cmd += ["--config", str(rules)]
        proc = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
        )
        if proc.returncode not in (0, 1) or proc.stderr.strip():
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
            fingerprint=f"{item.get('File', '')}:{item.get('RuleID', '')}:{item.get('StartLine', 0)}",
        )
        for item in raw
    ]


def scan_messages(gitleaks: str, revs: list[str], rules: Path | None, root: Path) -> list[Finding]:
    """範囲のコミットメッセージを、1 コミット 1 ファイルに書き出して ``gitleaks dir`` で検査する。"""
    proc = _git(["log", "-z", "--format=%H%n%B", *revs], root)
    if proc.returncode != 0:
        raise LeakCheckError(f"コミットメッセージを取り出せませんでした: {proc.stderr.strip()}")
    with tempfile.TemporaryDirectory() as tmp:
        for entry in filter(None, proc.stdout.split("\0")):
            sha, _, body = entry.partition("\n")
            (Path(tmp) / sha).write_text(body, encoding="utf-8")
        found = run_gitleaks(gitleaks, ["dir", tmp], rules, root)
    return [
        Finding(commit=Path(f.file).name[:10], file=MESSAGE_FILE, line=f.line, rule=f.rule, fingerprint="")
        for f in found
    ]


def format_findings(findings: list[Finding]) -> str:
    lines = [f"公開リポジトリに載せるべきでないものが {len(findings)} 件見つかりました:"]
    for f in findings:
        lines.append(f"  - {f.commit} {f.file}:{f.line}  ルール: {f.rule}".replace("-  ", "- "))
        if f.fingerprint:
            lines.append(f"    指紋: {f.fingerprint}")
    lines.append(
        "該当する行を消し、まだ push していないコミットなら履歴から消してから push し直してください"
        "（コミットメッセージなら書き直してください）。"
        "誤検出なら、指紋を .gitleaksignore に 1 行で足してください。"
    )
    return "\n".join(lines)


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    )


def push_remote(argv: list[str], root: Path) -> str | None:
    """push 先が設定済みのリモート名ならその名前。URL を直接指定した push などでは None。"""
    if not argv:
        return None
    name = argv[0]
    remotes = _git(["remote"], root).stdout.split()
    if name not in remotes or any(ch in name for ch in "*?["):
        return None
    return name


def main(stdin_text: str, argv: list[str]) -> int:
    started = time.monotonic()
    root = Path.cwd()  # git は hook を作業ツリーの root で起動する

    def commit_exists(sha: str) -> bool:
        return _git(["cat-file", "-e", f"{sha}^{{commit}}"], root).returncode == 0

    remote = push_remote(argv, root)
    revs = push_revs(stdin_text, remote, commit_exists=commit_exists)
    if revs is None:
        return 0
    if remote is None:
        print(
            "check_push_leaks: push 先が設定済みのリモートではないため、"
            "push する先端から辿れる履歴をすべて検査します。",
            file=sys.stderr,
        )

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
        log_opts = " ".join(["--remerge-diff", *revs])
        findings = run_gitleaks(gitleaks, ["git", "--log-opts", log_opts, "."], rules, root)
        findings += scan_messages(gitleaks, revs, rules, root)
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
    # git が渡す引数は <remote 名> <URL>。範囲は push 先のリモートを基準に決める。
    sys.exit(main(sys.stdin.read(), sys.argv[1:]))
