"""push する前に、照合では拾えない内部の情報を Claude に読ませて指摘させる（#111）。

``scripts/pre-push.sh`` が、gitleaks の照合（``scripts/check_push_leaks.py``）を通ったあとに、
同じ引数（``<remote 名> <URL>``）と標準入力（push する ref の行）で呼ぶ。

- 範囲と差分の取り出し方は gitleaks の照合と同じ（``check_push_leaks.push_range`` と ``DIFF_LOG_OPTS``）。
  push 先に聞くのは照合と合わせて 2 回になる（``git ls-remote`` 1 回分、遅くなる）。
- Claude に渡すのは、各コミットのメッセージと、追加した行（新しい行番号つき）だけ。削除した行、
  git がバイナリとみなすファイルの中身、push 先に既にあるコミットは渡さない。
- 呼び方は ``claude -p``。開発者の既存のログインを使い、API キーは扱わない。ツールも MCP も
  持たせず、セッションも残さない。cwd は一時ディレクトリにして、repo の CLAUDE.md を読ませない。
- 指示文はこのファイルの ``INSTRUCTIONS``（一般的な観点だけ）。社内固有の手がかり（非公開の
  repo 名など）は公開リポジトリの外のファイルに置き、``git config doggies.leakReviewContext
  <パス>`` で指したときだけ足す。
- 指摘が 0 件なら通す。指摘があるとき、または確認できなかったとき（時間切れ・``claude`` の失敗・
  読めない応答・入力が大きすぎる・手がかりのファイルを読めない）は、内容を表示して端末で
  y/N を 2 回聞き、2 回とも y なら通す（誤検出か正しい指摘かは人が決める）。端末を開けない
  （AI のセッションなど）ときは止める。黙って通さない。
- ``claude`` が無い端末では、この検査を飛ばしたことを表示して通す。
- 結果は毎回同じとは限らない。照合の代わりではなく、照合の補助として置く。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_push_leaks import DIFF_LOG_OPTS, _git, push_range, push_revs  # noqa: E402

CONTEXT_CONFIG_KEY = "doggies.leakReviewContext"
CLAUDE_TIMEOUT = 300
MAX_INPUT_CHARS = 200_000
MESSAGE_LABEL = "(コミットメッセージ)"
INPUT_MARKER = "=== push する変更 ==="
INSTRUCTIONS = f"""\
あなたは公開リポジトリ（オープンソース）に push される前の変更を確かめる係です。
この指示のあとの「{INPUT_MARKER}」の行より下に、push するコミットごとのコミットメッセージと、
追加した行（`L<行番号>: <内容>`）があります。
公開に向かない記述だけを指摘してください。観点:

- 非公開のリポジトリ・社内のツールや文書・社内の Issue や PR への参照（このリポジトリ自身の Issue 番号は問題ありません）
- 社内の事情、意思決定の経緯、特定の人の発言の引用
- 実在の個人名やメールアドレス（著作権表示・ライセンス・公開の作者情報など、公開を前提としたものは除く）
- 顧客や取引先を推測できる書き方（業種・規模・地域・案件の組み合わせなど）

秘密情報（鍵・トークン）は別の検査が見るので、指摘しなくてかまいません。
迷うものは指摘してください。人が確かめます。問題が無ければ findings を空にしてください。
commit はコミットの見出しの値、file はファイルのパス（コミットメッセージなら "{MESSAGE_LABEL}"）、
line は行番号（コミットメッセージなら 1 から数えた行）、reason は日本語で短く書いてください。
"""
SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "commit": {"type": "string"},
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["commit", "file", "line", "reason"],
            },
        }
    },
    "required": ["findings"],
}


class ReviewError(Exception):
    """確認できなかった。人に判断を返す（対話できなければ止める）。"""


@dataclass(frozen=True)
class Review:
    commit: str
    file: str
    line: int
    reason: str


def build_payload(revs: list[str], root: Path) -> str:
    """範囲の各コミットのメッセージと追加した行を、Claude に渡す文字列にする。"""
    proc = _git(
        ["log", "-p", "-U0", *DIFF_LOG_OPTS, "--no-ext-diff", "--format=%x00%H%x1f%B%x1e", *revs],
        root,
    )
    if proc.returncode != 0:
        raise ReviewError(f"コミットの内容を取り出せませんでした: {proc.stderr.strip()}")
    out: list[str] = []
    for entry in filter(None, proc.stdout.split("\0")):
        head, _, diff = entry.partition("\x1e")
        sha, _, message = head.partition("\x1f")
        out.append(f"=== commit {sha[:10]}")
        out.append(f"--- {MESSAGE_LABEL}")
        out.extend(f"L{i}: {text}" for i, text in enumerate(message.strip("\n").splitlines(), 1))
        out.extend(_added_lines(diff))
    return "\n".join(out) + "\n" if out else ""


def _added_lines(diff: str) -> list[str]:
    """``git log -p -U0`` の差分から、追加した行を ``--- <パス>`` と ``L<新しい行番号>: <内容>`` で返す。"""
    out: list[str] = []
    in_header = False
    path: str | None = None
    lineno = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            in_header, path = True, None
            continue
        if in_header:
            if raw.startswith("+++ "):
                target = raw[4:]
                path = None if target == "/dev/null" else target.removeprefix("b/")
                if path:
                    out.append(f"--- {path}")
            if not raw.startswith("@@"):
                continue  # 見出しの行（追加行に見える "+++ " もここで読み飛ばす）
            in_header = False
        if raw.startswith("@@"):
            # @@ -a,b +c,d @@ の c が、続く追加行の最初の行番号
            new = raw.split("+", 1)[1].split(" ", 1)[0]
            lineno = int(new.split(",", 1)[0])
        elif raw.startswith("+") and path:
            out.append(f"L{lineno}: {raw[1:]}")
            lineno += 1
    return out


def read_context(configured: str) -> str:
    if not configured:
        return ""
    path = Path(configured).expanduser()
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReviewError(f"`{CONTEXT_CONFIG_KEY}` が指すファイルを読めません: {path}（{exc}）") from exc


def run_claude(claude: str, payload: str, context: str, timeout: float) -> list[Review]:
    """``claude -p`` に読ませて指摘を返す。失敗・時間切れ・読めない応答は ``ReviewError``。"""
    prompt = INSTRUCTIONS
    if context:
        prompt += "\n次は、このリポジトリを持つ組織に固有の手がかりです（公開しないでください）:\n" + context
    # 指示文も標準入力で渡す。Windows の claude.cmd は cmd.exe 経由で起動され、複数行の引数が切れるため。
    cmd = [claude, "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence"]
    cmd += ["--output-format", "json", "--json-schema", json.dumps(SCHEMA, separators=(",", ":"))]
    with tempfile.TemporaryDirectory() as tmp:
        try:
            proc = subprocess.run(
                cmd,
                cwd=tmp,
                input=f"{prompt}\n{INPUT_MARKER}\n{payload}",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ReviewError(f"claude が {timeout:g} 秒で終わりませんでした") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
        raise ReviewError(f"claude が失敗しました（exit {proc.returncode}）: {detail[0]}")
    try:
        result = json.loads(proc.stdout)
        if result.get("is_error"):
            raise ReviewError(f"claude がエラーを返しました: {result.get('subtype')} {result.get('result', '')}"[:300])
        items = result["structured_output"]["findings"]
        return [
            Review(commit=str(i["commit"]), file=str(i["file"]), line=int(i["line"]), reason=str(i["reason"]))
            for i in items
        ]
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ReviewError(f"claude の応答を読めませんでした: {exc!r}") from exc


def format_reviews(reviews: list[Review]) -> str:
    lines = [f"公開に向かないかもしれない記述を、Claude が {len(reviews)} 件指摘しました:"]
    lines += [f"  - {r.commit} {r.file}:{r.line}  {r.reason}" for r in reviews]
    return "\n".join(lines)


# 端末の入力と出力。stellar:debt(test) Windows の CONIN$/CONOUT$ は実機で確かめていない。upgrade: Windows 実機の確認
TTY = ("CONIN$", "CONOUT$") if os.name == "nt" else ("/dev/tty", "/dev/tty")
CONFIRM_QUESTIONS = (
    "このまま push しますか？ [y/N] ",
    "公開リポジトリに出ると取り消せません。本当に push しますか？ [y/N] ",
)


def ask_tty(questions: tuple[str, ...]) -> bool | None:
    """端末で y/N を順に聞く。すべて y なら True、どれかが y 以外なら False。端末を開けなければ None（非対話）。"""
    try:
        with open(TTY[0], encoding="utf-8", errors="replace") as fin, open(TTY[1], "w", encoding="utf-8") as fout:
            for question in questions:
                fout.write(question)
                fout.flush()
                if fin.readline().strip().lower() not in ("y", "yes"):
                    return False
    except OSError:
        return None
    return True


def confirm() -> int:
    """指摘や失敗を表示したあとに呼ぶ。端末で 2 回とも y なら 0、それ以外と非対話は 1。"""
    answer = ask_tty(CONFIRM_QUESTIONS)
    if answer is None:
        print(
            "review_push_context: 端末で確認できないため push を止めました。"
            "内容を確かめ、端末から push し直してください。",
            file=sys.stderr,
        )
        return 1
    if not answer:
        print("review_push_context: push を止めました。", file=sys.stderr)
        return 1
    return 0


def main(stdin_text: str, argv: list[str]) -> int:
    started = time.monotonic()
    root = Path.cwd()  # git は hook を作業ツリーの root で起動する
    if push_revs(stdin_text, [], commit_exists=lambda _s: False) is None:
        return 0  # ブランチ削除だけの push
    claude = shutil.which("claude")
    if claude is None:
        print("review_push_context: claude が見つからないため、内部の情報の確認を飛ばしました。", file=sys.stderr)
        return 0
    revs, reason = push_range(stdin_text, argv, root)
    if revs is None:
        return 0
    if reason:
        print(
            f"review_push_context: push 先の今の状態を取得できなかったため（{reason}）、"
            "push する ref の push 先の先端だけを除いて、辿れる履歴をすべて読ませます。",
            file=sys.stderr,
        )

    print("review_push_context: push する変更を Claude に読ませています…", file=sys.stderr)
    try:
        context = read_context(_git(["config", "--get", CONTEXT_CONFIG_KEY], root).stdout.strip())
        payload = build_payload(revs, root)
        if not payload:
            print("review_push_context: push 先に無い変更が無いため、確認を飛ばしました。", file=sys.stderr)
            return 0
        if len(payload) > MAX_INPUT_CHARS:
            raise ReviewError(f"変更が大きすぎて読ませませんでした（{len(payload)} 字、上限 {MAX_INPUT_CHARS} 字）")
        reviews = run_claude(claude, payload, context, CLAUDE_TIMEOUT)
    except ReviewError as exc:
        problem = f"review_push_context: 内部の情報が含まれていないかを確認できませんでした: {exc}"
    else:
        elapsed = time.monotonic() - started
        if not reviews:
            print(f"review_push_context: 指摘はありませんでした（{elapsed:.1f} 秒）。", file=sys.stderr)
            return 0
        problem = format_reviews(reviews)

    print(problem, file=sys.stderr)
    return confirm()


if __name__ == "__main__":
    sys.exit(main(sys.stdin.read(), sys.argv[1:]))
