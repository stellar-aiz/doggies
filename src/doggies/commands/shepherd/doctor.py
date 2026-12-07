"""``doggies doctor shepherd`` コマンド実装。

「shepherd listen / join がうまく動かない」という申告のトラブルシュートを楽にするため、
その端末に残った RunLog（`.doggies/logs/shepherd/`）を **LLM エージェントに読ませて
診断させる** one-shot コマンド。ハードコードのルール判定ではなく、`shepherd lead` と同じ
``resolve(spec, ctx) → async with backend as be: be.turn(prompt)`` のワンショット LLM
パターンで Claude（または codex）を起動する。

診断の手順と報告の形は ``core/dogs/shepherd/doctor.md``。指示文に載せた索引をもとに、
LLM が必要な節だけを ``core/doctor/`` から読む。Shepherd の節と共有の節は別の置き場に置く。
本ファイルは command + その port 具体実装（StageContext / 起動）に閉じ、listen/correct 用
``adapters.py`` には混ぜない（lead と同じ自己完結方針）。

診断（LLM）は ``permission_policy: read_only`` でログを読むだけ。エージェントは何も変更しない。
唯一の mutation は Python 層のオプション動作: 診断が **doggies 側の不具合**を疑い（報告末尾の
``起票候補:`` シグナル）、かつ ``git remote`` + ``gh`` が揃った**対話実行**のときだけ、**人間の y/N
同意の後に** ``gh issue create`` で起票する。consent ゲートを通らない限り何も書かない。
"""

from __future__ import annotations

import os
import asyncio
import dataclasses
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import click
from rich.console import Console
from rich.markdown import Markdown

from doggies.assets import DOCTOR_DIR
from doggies.commands.console_encoding import DASH, MARK_WARN
from doggies.commands.shepherd.doctor_guides import GUIDE_ID, GuideReader
from doggies.commands.shepherd.stages import SHEPHERD_DOCTOR, SHEPHERD_DOCTOR_GITHUB_ISSUE
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, TurnResult, current_effort_hint
from doggies.domain.common.telemetry import record_turn_metrics
from doggies.paths import LOGS_DIR
from doggies.services.llm.factory import resolve
from doggies.services.llm.ports import ExternalTool, InProcessTool, StageSpec
from doggies.services.runlog import RunLog
from doggies.services.swift_binaries import find_stale_swift_binaries

console = Console(highlight=False)

# cwd（= project）相対の shepherd ログ置き場。RunLog が書き出す ``LOGS_DIR/{dog}`` と同じ
# path 契約を共有する（doctor はその読み手）。doctor 自身もここに run_kind="doctor" で残る。
LOGS_REL = LOGS_DIR / "shepherd"
# plugin の host 道具の呼び出し（``doggies tool <plugin>:<name>``、#2441 / #2451）の RunLog。語彙は
# 共有の手引き（core/doctor/common.md）に揃っているが読み先が shepherd 固定だったので、ここも診断対象に含める（#2453）。
TOOL_LOGS_REL = LOGS_DIR / "tool"
# doctor が読む RunLog の置き場（cwd 相対）。件数の短絡と prompt の対象の両方がこの 1 つから出る。
LOG_TARGETS: tuple[Path, ...] = (LOGS_REL, TOOL_LOGS_REL)
SHARED_INDEX = DOCTOR_DIR / "common.md"
_GUIDE_LINK = re.compile(rf"^[-] \[.*?\]\(({GUIDE_ID})\)$", re.MULTILINE)


# ---------------------------------------------------------------------------
# StageContext implementation (doctor 用)
# ---------------------------------------------------------------------------


class _DoctorStageContext:
    """Per-call ``StageContext`` for the resolved backend.

    doctor は shepherd の単一 one-shot stage。persona body・tools・permission・model は
    すべて渡された StageSpec から来る。診断の stage には ``doctor_spec`` が共有の索引を加える。
    model は backend が spec の ``models.{claude,codex}`` から引く（CLI に ``--model``
    knob は持たない。``models.claude`` を返すと codex に ``opus`` が渡る #2379）。
    """

    def __init__(self, *, cwd: Path, spec: StageSpec, guides: GuideReader | None = None) -> None:
        self._cwd = cwd
        self._spec = spec
        self._guides = guides

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        return None

    def custom_tools(self) -> tuple[InProcessTool, ...]:
        return (self._guides.in_process_tool(),) if self._guides is not None else ()

    def external_tool(self) -> ExternalTool | None:
        return self._guides.external_tool(self._cwd) if self._guides is not None else None

    def env(self) -> dict[str, str]:
        return dict(os.environ)


# ---------------------------------------------------------------------------
# Prompt + 起動
# ---------------------------------------------------------------------------


def _build_prompt(limit: int, facts: str = "") -> str:
    # 手順・索引・報告フォーマットは persona が正典。
    # runtime prompt は可変の入力（対象パスと件数）と起動だけを伝え、playbook を二重化しない。
    prompt = (
        "shepherd の直近の挙動に問題が無かったかを診断してください。\n"
        f"対象は cwd 相対の `{LOGS_REL}/` 配下（shepherd の run）と `{TOOL_LOGS_REL}/` 配下"
        f"（plugin の host 道具の呼び出し）。それぞれ新しい順に直近 最大 {limit} 件の run。\n"
        "system prompt の手順・失敗シグネチャ表・報告フォーマットに従って診断してください。"
    )
    if facts:
        # host が決まった計算で出した集計（#2954）。檻の中から読めない desktop の applog と git を含む。
        prompt += (
            "\n\n以下は host が RunLog・desktop の applog・git から機械的に集計した値です。"
            "数値はこれを正として使ってください。\n\n" + facts
        )
    return prompt


def _post_meeting_facts(dir_path: Path, limit: int) -> str:
    """会議後の処理の集計（#2954）。LLM を使わないので、診断の LLM が動かなくても出せる。"""
    from doggies.commands.shepherd import doctor_facts
    from doggies.services.desktop_applog import probe_lifecycle

    try:
        applog = probe_lifecycle()
    except OSError as exc:
        applog = {"checked": False, "error": type(exc).__name__}
    return doctor_facts.render(dir_path, limit=limit, applog=applog, repo=doctor_facts.doggies_repo())


async def _turn(
    cwd: Path, spec: StageSpec, prompt: str, *, backend_name: str, guides: GuideReader | None = None
) -> TurnResult:
    """1 stage の one-shot LLM ターン（ctx 構築 → resolve → turn）。lead.``_run_one_shot`` と同型。"""
    ctx = _DoctorStageContext(cwd=cwd, spec=spec, guides=guides)
    backend = resolve(spec, ctx=ctx, backend_name=backend_name)
    async with backend as be:
        return await be.turn(prompt)


def doctor_spec() -> StageSpec:
    """診断の初期指示に Shepherd と共有の索引を載せる。節本文は読まない。"""
    shared_index = SHARED_INDEX.read_text(encoding="utf-8").strip()
    if not _GUIDE_LINK.search(shared_index):
        raise ValueError(f"missing guide links: {SHARED_INDEX}")
    system_prompt = SHEPHERD_DOCTOR.system_prompt.rstrip() + "\n\n" + shared_index
    return dataclasses.replace(SHEPHERD_DOCTOR, system_prompt=system_prompt)


async def _run(
    cwd: Path, *, backend_name: str, limit: int, spec: StageSpec, guides: GuideReader, facts: str = ""
) -> TurnResult:
    return await _turn(cwd, spec, _build_prompt(limit, facts), backend_name=backend_name, guides=guides)


# ---------------------------------------------------------------------------
# GitHub Issue へのエスカレーション（診断 context を引き継いで起票）
# ---------------------------------------------------------------------------

# doctor が doggies 側の不具合を疑ったときだけ報告末尾に出す 1 行（playbook 規約）。CLI はこれを
# 検知し、git remote + gh が揃った対話実行なら y/N で起票を申し出る。healthy 診断では出ない＝prompt も出ない。
# このマーカー文字列は core/dogs/shepherd/doctor.md の emit 側・本 regex・test の 3 者で一致させる契約。
# doctor.md 側の文言を変えると一致しなくなり gate が黙って効かなくなるので、編集時は本 regex も同期すること。
_ISSUE_TITLE_RE = re.compile(r"^\s*起票候補[:：]\s*(.+?)\s*$", re.MULTILINE)


def _extract_issue_title(report: str) -> str | None:
    """報告から ``起票候補: <title>`` を拾う。無ければ None（起票は申し出ない）。"""
    m = _ISSUE_TITLE_RE.search(report)
    return m.group(1).strip() if m else None


def _resolve_repo(dir_path: Path) -> str | None:
    """``gh`` が在り cwd の git remote を gh が解決できれば ``owner/name`` を返す。

    「git remote が存在し、なおかつ gh が在る」ゲートを 1 回の ``gh repo view`` で満たす
    （gh 不在・remote 不在・未認証はすべて None に畳む）。
    """
    if shutil.which("gh") is None:
        return None
    try:
        out = subprocess.run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=dir_path,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return None
    repo = out.stdout.strip()
    return repo if out.returncode == 0 and repo else None


def _parse_issue(markdown: str, *, fallback_title: str) -> tuple[str, str]:
    """stage2 が emit した Issue markdown を ``(title, body)`` に割る。

    1 行目が ``# <title>`` ならそれをタイトル・以降を本文にする。H1 が無ければ
    ``fallback_title``（doctor の起票候補）をタイトルに、全文を本文にする。
    """
    text = markdown.strip()
    first, _, rest = text.partition("\n")
    if first.startswith("# "):
        return first[2:].strip(), rest.strip()
    return fallback_title, text


async def _run_issue_stage(dir_path: Path, *, report: str, repo: str, backend_name: str) -> TurnResult:
    """stage2（read-only）: 診断 context を引き継いで Issue 本文を emit する。gh は叩かない。"""
    prompt = (
        "次の shepherd doctor 診断から、doggies 側の不具合 1 件の GitHub Issue 本文を組み立ててください。\n"
        f"対象 repo: `{repo}`（起票は host が行う）。shepherd ログ: cwd 相対 `{LOGS_REL}/`、"
        f"plugin の host 道具のログ: `{TOOL_LOGS_REL}/`。\n"
        "出力規約（1 行目を `# <title>` とし Issue markdown のみ）に従ってください。\n\n"
        "## 診断レポート\n"
        f"{report}"
    )
    return await _turn(dir_path, SHEPHERD_DOCTOR_GITHUB_ISSUE, prompt, backend_name=backend_name)


def _create_issue(repo: str, title: str, body: str) -> str | None:
    """host が ``gh issue create`` で起票する（起票は agent でなく host）。URL を返す（失敗時 None）。"""
    try:
        out = subprocess.run(
            ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 — 起票失敗で doctor 全体を落とさない
        console.print(f"[yellow]{MARK_WARN} gh issue create に失敗しました: {exc}[/]")
        return None
    if out.returncode != 0:
        console.print(f"[yellow]{MARK_WARN} gh issue create に失敗しました: {out.stderr.strip()}[/]")
        return None
    return out.stdout.strip() or None


def _maybe_offer_issue(report: str, dir_path: Path, *, backend_name: str, runlog: RunLog) -> None:
    """診断が doggies 側不具合を疑い、対話実行で git remote + gh が揃うときだけ y/N で起票する。

    LLM は両 stage とも read-only。mutation（``gh issue create``）は host が、人間の y/N 同意の後に
    のみ行う。stage2 が診断 context を引き継いで Issue 本文を emit し、host がそれを起票する（#878）。
    """
    title = _extract_issue_title(report)
    if not title:
        return  # healthy / ユーザー環境問題 → 起票は申し出ない
    if not sys.stdin.isatty():
        # 非対話（Claude Code 配下 / パイプ）では prompt できない。導線だけ示す。
        console.print(f"\n[dim]起票候補: {title} {DASH} 対話実行か Claude Code の `/issue` で起票できます。[/]")
        return
    repo = _resolve_repo(dir_path)
    if repo is None:
        console.print(f"\n[dim]起票候補: {title} {DASH} git remote + gh があれば、ここで起票を申し出ます。[/]")
        return
    console.print()
    if not click.confirm(f"この診断から Issue を起票しますか? (repo: {repo})", default=False):
        runlog.event_sync("issue_create_declined", stage="doctor", repo=repo)
        return
    with console.status("[dim]診断を引き継いで Issue 本文を組み立てています...[/]"):
        drafted = asyncio.run(_run_issue_stage(dir_path, report=report, repo=repo, backend_name=backend_name))
    record_turn_metrics(runlog, stage="doctor-github-issue", metrics=drafted.metrics)
    issue_title, body = _parse_issue(drafted.text, fallback_title=title)
    url = _create_issue(repo, issue_title, body)
    if url:
        console.print(f"[green]起票しました:[/] {url}")
        runlog.event_sync("issue_created", stage="doctor", repo=repo, url=url)


def _warn_stale_swift_binaries() -> None:
    """swift バイナリがソースより古ければ、再ビルドを促す警告を表示する（#1265）。

    RunLog の有無・LLM 診断の成否に関係なく実行する deterministic なチェック。
    「今回の診断自体が `shepherd doctor` から始まっている」という実運用に合わせ、
    同じ入口（本コマンド）に検知を足す。stale が無ければ何も表示しない。
    """
    stale = find_stale_swift_binaries()
    if not stale:
        return
    console.print(f"[yellow]{MARK_WARN} swift バイナリがソースより古い可能性があります（再ビルドが必要）:[/]")
    for item in stale:
        binary_dt = datetime.fromtimestamp(item.binary_mtime).strftime("%Y-%m-%d %H:%M")
        source_dt = datetime.fromtimestamp(item.source_commit_ts).strftime("%Y-%m-%d %H:%M")
        console.print(
            f"[yellow]  - {item.name}: バイナリ {binary_dt} < ソース最終更新 {source_dt} "
            f"→ `{item.rebuild_cmd}`（または `make install`）を再実行してください[/]"
        )
    console.print()


def _setup_pack_facts(limit: int) -> str:
    """依存パックから入れた run の集計（#59）。``~/.doggies/logs/shepherd/`` は project の外で、診断の檻から
    読めないので、会議後の集計と同じく host が読んで渡す。"""
    from doggies.commands.shepherd import doctor_facts

    return doctor_facts.render_setup_pack(Path.home(), limit=limit)


def _count_runs(dir_path: Path) -> int:
    """``LOG_TARGETS`` 配下の run ディレクトリの合計。``limit`` 件の選択は置き場ごとに LLM が行う。"""
    total = 0
    for rel in LOG_TARGETS:
        logs_dir = dir_path / rel
        if logs_dir.is_dir():
            total += sum(1 for p in logs_dir.iterdir() if p.is_dir())
    return total


def run_doctor(dir: str, *, backend_name: str = "claude", limit: int = 5) -> int:
    """直近 ``limit`` 件の shepherd RunLog（と plugin の host 道具の RunLog）を LLM に診断させ、結果を表示する。

    終了コード: 正常終了 0 / ディレクトリ不在・診断の手引きが使えないときは 1。診断内容（問題の有無）自体は
    exit code に乗せない（LLM の所見はテキストで返す）。
    """
    dir_path = Path(dir).resolve()
    if not dir_path.is_dir():
        console.print(f"[red]directory not found: {dir}[/]")
        return 1

    _warn_stale_swift_binaries()

    # 件数だけ分かれば十分（newest-first の並べ替え + N 件選択は LLM 側が行う）。
    run_count = _count_runs(dir_path)
    pack_facts = _setup_pack_facts(limit)
    if run_count == 0 and not pack_facts:
        # LLM を起動する前に安価に短絡する（ログが無ければ診断対象が無い）。
        console.print(f"[yellow]{LOGS_REL}/ にも {TOOL_LOGS_REL}/ にも実行ログがありません。[/]")
        console.print(
            "まだ `doggies shepherd listen` / `doggies shepherd join` / `doggies tool <plugin>:<name>` を"
            "実行していない可能性があります。"
        )
        return 0

    console.print(
        f"[dim]shepherd doctor {DASH} dir={dir_path} / "
        f"直近 {min(limit, run_count)} 件を診断（backend={backend_name}）"
        + ("。依存パックから入れた run の集計も渡します" if pack_facts else "")
        + "[/]"
    )
    facts = "\n\n".join(part for part in (_post_meeting_facts(dir_path, limit), pack_facts) if part)
    if facts:
        console.print(Markdown(facts))
        console.print()
    with RunLog(cwd=dir_path, dog="shepherd", run_kind="doctor") as runlog:
        guide_path = SHARED_INDEX
        try:
            spec = doctor_spec()
            guide_ids = set(_GUIDE_LINK.findall(spec.system_prompt))
            for guide_id in sorted(guide_ids):
                guide_path = DOCTOR_DIR / guide_id
                metadata = guide_path.stat()
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size == 0:
                    raise ValueError(f"invalid guide file: {guide_path}")
        except (OSError, ValueError) as exc:
            error_type = type(exc).__name__
            runlog.mark_failed("doctor_guide_unavailable", path=str(guide_path), error_type=error_type)
            console.print(f"[red]診断の手引きを使えないので診断しません: {guide_path}（{error_type}）[/]")
            return 1
        runlog.event_sync(
            "doctor_start",
            stage="doctor",
            backend=backend_name,
            limit=limit,
            run_count=run_count,
            facts_chars=len(facts),
            system_prompt_chars=len(spec.system_prompt),
        )
        guides = GuideReader(guide_ids)
        with console.status(f"[dim]{dir_path.name} の shepherd doctor を実行中...[/]"):
            result = asyncio.run(
                _run(dir_path, backend_name=backend_name, limit=limit, spec=spec, guides=guides, facts=facts)
            )
        record_turn_metrics(runlog, stage="doctor", metrics=result.metrics)
        guides_read = list(guides.delivered)
        runlog.event_sync("doctor_guides_read", stage="doctor", guides=guides_read)
        console.print()
        # LLM の診断は markdown。生文字列で出すと ## / ** / コードフェンスがそのまま
        # 表示され、かつ ``[...]`` が rich markup として誤爆する。Markdown で描画して
        # 見出し・箇条書き・コードブロックを整形する。
        if result.text:
            guide_names = ", ".join(f"`{guide}`" for guide in guides_read) or "なし（取得を確認できた節）"
            console.print(Markdown(f"{result.text}\n\n参照した手引き: {guide_names}"))
            if result.session_id:
                console.print()
                console.print(f"[dim]session-id: {result.session_id}[/]")
                if result.resume_command:
                    console.print(f"[dim]  → {result.resume_command}[/]")
            _maybe_offer_issue(result.text, dir_path, backend_name=backend_name, runlog=runlog)
        else:
            console.print("[yellow]診断結果が空でした。[/]")
        runlog.write_summary(check_type="doctor", backend=backend_name, run_count=run_count)
    return 0
