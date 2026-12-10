"""push する前に、公開リポジトリに載せるべきでないもの（秘密情報・顧客名）を止める（#110）。

``scripts/pre-push.sh`` が git の pre-push の引数（``<remote 名> <URL>``）と標準入力（``<local ref>
<local sha> <remote ref> <remote sha>`` の行）をそのまま渡す。push 先のリモートにまだ無いコミットを
検査し、見つかれば exit 1 で push を止める。

- 範囲は「push する先端から辿れて、push 先に今あるブランチ・タグの先端（``git ls-remote`` で
  push する URL に聞く）からは辿れないコミット」。ほかのリモート（非公開の repo など）に載っている
  だけのコミットも検査する。初めてのリモートや、push 先に聞けなかったときは履歴全体を検査する。
- 利用者の git の設定（色・root コミットの差分・出力の文字コードなど）で git log の出力が変わり、
  検査が黙って外れないよう、子プロセスでは ``FORCED_GIT_CONFIG`` に固定する。
- 見るのは、各コミットの差分（merge コミットは ``--remerge-diff`` で、競合の解決などで足した行も）、
  作者とコミッターの名前・メールアドレス、追加・変更したファイルのパス（merge で足したものも）、
  コミットメッセージ。
- 見ないもの: タグのメッセージと ref 名（#118）。git がバイナリとみなすファイル（画像・UTF-16 の
  テキスト・Office 文書など）の中身と、gitleaks の既定の除外パス（lock ファイル・``.svg`` など）の
  中身。``useDefault = true`` で既定の除外が外のルールにも掛かるため。
- 秘密情報は gitleaks の既定のルールで見る。
- 顧客名は、公開リポジトリの外に置いた gitleaks の追加ルール（TOML）で見る。置き場は
  ``git config doggies.leakRules <パス>`` で指す。TOML には ``[extend] useDefault = true``
  を必ず書く（書かないと既定のルールが置き換わり、秘密情報の検査が黙って外れるので、
  書いていなければ止める）。指していなければ既定のルールだけで検査し、警告を出す。
- 設定は常に ``--config`` で渡し、環境変数（``GITLEAKS_CONFIG``・``GITLEAKS_CONFIG_TOML``）と
  repo の ``.gitleaks.toml`` には頼らない。これらが既定のルールを黙って置き換えるのを防ぐ。
- 行内の ``gitleaks:allow`` は効かせない（``--ignore-gitleaks-allow``）。除外は ``.gitleaksignore``
  だけ。効くのは作業ツリーにある ``.gitleaksignore``（コミットしていない変更も効く）。
- gitleaks が無い・エラーで終わった・stderr に何か出した（git の失敗を exit 0 で返すことがある）・
  レポートを読めないときも止める。検査できなかったものを黙って通さない。
- 表示するのはコミット・ファイル・行・ルール名・指紋だけで、見つけた値そのものは出さない
  （``--redact`` も付ける）。誤検出は指紋を ``.gitleaksignore`` に書いて除外する。

``run_gitleaks`` と ``format_findings`` は、Issue・PR の本文の検査（#112）からも
``gitleaks dir`` で使う。
"""

from __future__ import annotations

import json
import secrets
import string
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
META_LABELS = {
    "author": "(作者)",
    "committer": "(コミッター)",
    "path": "(ファイルのパス)",
    "message": "(コミットメッセージ)",
}
CANARY_FILE = "canary.txt"
# 差分の取り出し方。merge コミットは競合の解決などで足した行も見る。textconv を通すと、利用者の
# 設定した変換で中身が落ちた差分を見ることになる。#111 の Claude の確認も同じものを読む
DIFF_LOG_OPTS = ("--remerge-diff", "--no-textconv")


class LeakCheckError(Exception):
    """検査できなかった（設定の誤り・gitleaks の失敗）。push は止める。"""


@dataclass(frozen=True)
class Finding:
    commit: str
    file: str
    line: int
    rule: str
    fingerprint: str


def push_revs(stdin_text: str, remote_tips: list[str], *, commit_exists) -> list[str] | None:
    """pre-push の標準入力から、検査する範囲の rev の列（``git log`` に渡す形）を作る。要らなければ None。

    push する先端から辿れて、push 先に今あるブランチ・タグの先端（``remote_tips``。手元にあるもの
    だけ）にも、push する ref の push 先の今の先端（手元にあるとき）にも無いコミット。ブランチ削除は
    検査しない。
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
    excludes = list(dict.fromkeys([*known, *remote_tips]))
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


# 利用者の git の設定で、gitleaks や自分が読む git log の出力が変わらないよう固定する。色が付くと
# gitleaks は差分を 1 行も検出せず、root コミットの差分を出さない設定では root の中身を見ず、
# 出力の文字コードを変える設定では和文が読めなくなる（どれも黙って通る）。
FORCED_GIT_CONFIG = (
    ("color.ui", "never"),
    ("color.diff", "never"),
    ("log.showRoot", "true"),
    ("log.showSignature", "false"),
    ("i18n.logOutputEncoding", "UTF-8"),
    ("core.quotepath", "false"),
    ("format.pretty", "medium"),
)


def git_env() -> dict[str, str]:
    """子プロセス（git・gitleaks）に渡す env。gitleaks の設定の環境変数を外し、git の設定を固定する。

    固定は ``GIT_CONFIG_PARAMETERS`` の末尾に足す。git はこれを設定ファイルと ``GIT_CONFIG_COUNT`` の
    後に読むので、``git -c ... push`` で渡された値（これも ``GIT_CONFIG_PARAMETERS`` で届く）にも勝つ。
    """
    env = {k: v for k, v in os.environ.items() if k not in CONFIG_ENV_VARS}
    forced = " ".join(f"'{key}'='{value}'" for key, value in FORCED_GIT_CONFIG)
    existing = env.get("GIT_CONFIG_PARAMETERS", "").strip()
    env["GIT_CONFIG_PARAMETERS"] = f"{existing} {forced}" if existing else forced
    return env


def run_gitleaks(gitleaks: str, target: list[str], rules: Path | None, cwd: Path) -> list[Finding]:
    """gitleaks を 1 回呼び、見つかったものを返す。失敗は ``LeakCheckError``。

    ``rules`` が None なら、既定のルールだけの設定を一時ファイルで渡す（設定を gitleaks に探させない）。
    """
    env = git_env()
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


def _canary() -> str:
    """既定のルール（github-pat）に必ず当たる、実行ごとに違う偽の鍵。"""
    alphabet = string.ascii_letters + string.digits
    return "ghp" + "_" + "".join(secrets.choice(alphabet) for _ in range(36))


def scan_commit_meta(gitleaks: str, revs: list[str], rules: Path | None, root: Path) -> list[Finding]:
    """範囲の各コミットの作者・コミッター・ファイルのパス・メッセージを検査する。

    1 コミット 1 ファイルに書き出して ``gitleaks dir`` に掛ける。先頭は固定の行にする（先頭が
    ``%PDF`` などだと gitleaks がアーカイブとみなして飛ばすため）。必ず当たるカナリアのファイルを
    混ぜ、それが報告されなければ「検査できなかった」として止める（一時ディレクトリの場所が
    gitleaks の除外パスに当たった場合など）。
    """
    fmt = "%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B"
    meta = _git(["log", "-z", f"--format={fmt}", *revs], root)
    # merge コミットで足したパスも見る（--diff-merges=remerge）。消したパスは見ない（公開済みの名前を
    # 消すコミットで止まらないように）
    paths = _git(
        ["log", "--no-renames", "--diff-merges=remerge", "--diff-filter=d", "--name-only", "--format=%x00%H", *revs],
        root,
    )
    for proc in (meta, paths):
        if proc.returncode != 0:
            raise LeakCheckError(f"コミットの情報を取り出せませんでした: {proc.stderr.strip()}")
    changed: dict[str, list[str]] = {}
    for entry in filter(None, paths.stdout.split("\0")):
        sha, *names = entry.split("\n")
        changed[sha.strip()] = [n for n in names if n]
    # 行番号 → 区分。1 行目は固定の見出し、2 行目が作者、3 行目がコミッター、続いてパス、最後にメッセージ
    sections: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for entry in filter(None, meta.stdout.split("\0")):
            sha, author, committer, body = entry.split("\x1f", 3)
            names = changed.get(sha, [])
            lines = [f"commit {sha}", author, committer, *names, *body.splitlines()]
            kinds = ["header", "author", "committer", *["path"] * len(names)]
            sections[sha] = kinds + ["message"] * (len(lines) - len(kinds))
            (Path(tmp) / sha).write_text("\n".join(lines) + "\n", encoding="utf-8")
        canary = Path(tmp) / CANARY_FILE
        canary.write_text(f"token = {_canary()}\n", encoding="utf-8")
        found = run_gitleaks(gitleaks, ["dir", tmp], rules, root)
    if not any(Path(f.file).name == CANARY_FILE for f in found):
        raise LeakCheckError("コミットの情報の検査で、必ず当たるはずの確認用の値が検出されませんでした。")
    results = []
    for f in found:
        sha = Path(f.file).name
        if sha == CANARY_FILE:
            continue
        kinds = sections.get(sha, [])
        kind = kinds[f.line - 1] if 0 < f.line <= len(kinds) else "message"
        results.append(
            Finding(
                commit=sha[:10],
                file=META_LABELS.get(kind, "(コミットの情報)"),
                line=f.line,
                rule=f.rule,
                fingerprint="",
            )
        )
    return results


def format_findings(findings: list[Finding]) -> str:
    lines = [f"公開リポジトリに載せるべきでないものが {len(findings)} 件見つかりました:"]
    for f in findings:
        lines.append(f"  - {f.commit} {f.file}:{f.line}  ルール: {f.rule}".replace("-  ", "- "))
        if f.fingerprint:
            lines.append(f"    指紋: {f.fingerprint}")
    lines.append(
        "該当する行を消し、まだ push していないコミットなら履歴から消してから push し直してください"
        "（作者・パス・メッセージなら、コミットを作り直してください）。"
    )
    if any(f.fingerprint for f in findings):
        lines.append("指紋のあるものが誤検出なら、指紋を .gitleaksignore に 1 行で足してください。")
    return "\n".join(lines)


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


LS_REMOTE_TIMEOUT = 60


def push_remote_tips(argv: list[str], root: Path, *, commit_exists) -> tuple[list[str] | None, str]:
    """push 先に今あるブランチとタグの先端のうち、手元にあるもの。push 先に聞けなければ (None, 理由)。

    git が hook に渡す 2 番目の引数（実際に push する URL）に ``git ls-remote`` で聞く。追跡ブランチは
    使わない（取得元と push 先が違う、URL を付け替えた、などで push 先の状態を映していないことがある）。
    """
    if len(argv) < 2:
        return None, "push 先の URL が渡されませんでした"
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--heads", "--tags", argv[1]],
            cwd=root,
            env=git_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LS_REMOTE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"git ls-remote が {LS_REMOTE_TIMEOUT} 秒で終わりませんでした"
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-1:] or [""]
        return None, f"git ls-remote が失敗しました（exit {proc.returncode}）: {detail[0]}"
    shas = dict.fromkeys(line.split()[0] for line in proc.stdout.splitlines() if line.strip())
    return [sha for sha in shas if commit_exists(sha)], ""


def push_range(stdin_text: str, argv: list[str], root: Path) -> tuple[list[str] | None, str]:
    """pre-push の引数と標準入力から、検査する範囲の rev の列を決める。要らなければ (None, "")。

    push 先に聞けなかったときは、push する ref の push 先の先端だけを除いた範囲と、その理由を返す。
    #111 の Claude の確認も、この関数で同じ範囲を読む。
    """

    def commit_exists(sha: str) -> bool:
        return _git(["cat-file", "-e", f"{sha}^{{commit}}"], root).returncode == 0

    if push_revs(stdin_text, [], commit_exists=lambda _s: False) is None:
        return None, ""  # ブランチ削除だけの push。push 先に聞くまでもない
    remote_tips, reason = push_remote_tips(argv, root, commit_exists=commit_exists)
    return push_revs(stdin_text, remote_tips or [], commit_exists=commit_exists), reason


def main(stdin_text: str, argv: list[str]) -> int:
    started = time.monotonic()
    root = Path.cwd()  # git は hook を作業ツリーの root で起動する
    revs, reason = push_range(stdin_text, argv, root)
    if revs is None:
        return 0
    if reason:
        print(
            f"check_push_leaks: push 先の今の状態を取得できなかったため（{reason}）、"
            "push する ref の push 先の先端だけを除いて、辿れる履歴をすべて検査します。",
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
        log_opts = " ".join([*DIFF_LOG_OPTS, *revs])
        findings = run_gitleaks(gitleaks, ["git", "--log-opts", log_opts, "."], rules, root)
        findings += scan_commit_meta(gitleaks, revs, rules, root)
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
