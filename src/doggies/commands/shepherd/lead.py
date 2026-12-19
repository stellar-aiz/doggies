"""``doggies shepherd lead`` コマンド実装（#764）。

直近 client meeting + 以降の internal meetings + 0_KeyContext を入力に、
``1_Communication/LEADER.md`` を上書き生成する one-shot CLI。

shepherd の listen/join は永続セッションだが lead は別 lifecycle の one-shot。
よって本ファイルは command + その port 具体実装 (StageContext / AgentGateway)
を自己完結で持ち、shepherd の listen/correct 用 ``adapters.py`` には混ぜない。

設計方針（#434 由来）:
- 「どれが直近 client meeting か」「以降の internal meetings はどれか」は
  ファイル名規約に依存する判定であり、Python 側ヒューリスティクスでは
  脆い。よって本ファイルは **入力候補の母集合（Minutes/ 全件 + 0_KeyContext/）
  をプロジェクトディレクトリごと渡すだけ** に留め、判定はスキル側
  (`lead` skill の SKILL.md) で行う。
- 議事録読み込みユーティリティは services に切り出さず本ファイル内に閉じる
  （YAGNI、CLAUDE.md 規約準拠）。
"""

from __future__ import annotations

import os
import asyncio
import dataclasses
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from rich.console import Console

from doggies.assets import effective_project_type, install_user_skills, resolve_project_type, sweep_project_skills
from doggies.commands.console_encoding import DASH, MARK_NG, MARK_OK, MARK_WARN
from doggies.commands.shepherd.prompt_context import chat_minutes_to_exclude
from doggies.commands.shepherd.stages import SHEPHERD_LEAD
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, TurnResult, current_effort_hint
from doggies.domain.shepherd.lead import (
    LeadData,
    LeadOptions,
    LeadResult,
    lead_output_schema,
    parse_lead,
    render_leader_md,
    render_slack_text,
    run_lead_session,
)
from doggies.models.settings import Settings
from doggies.services import confinement
from doggies.services.llm.effort import effort_cli_args
from doggies.services.config import find_org_settings
from doggies.services.llm.factory import resolve
from doggies.services.llm.ports import StageSpec
from doggies.services.runlog import RunLog
from doggies.services.notifications import Block, Card
from doggies.services.notifications.resolve import resolve_notification_plan

console = Console(highlight=False)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# StageContext implementation (lead 用)
# ---------------------------------------------------------------------------


class _LeadStageContext:
    """Per-call ``StageContext`` for the resolved backend.

    lead is shepherd の単一 one-shot stage。``model_hint`` は SDK 既定に委ね
    (``LeadOptions`` は model knob を持たない、#434 意思決定事項 8)、persona body は
    ``SHEPHERD_LEAD`` (= core/dogs/shepherd/lead.md) を読んだ StageSpec から来る。
    """

    def __init__(
        self,
        *,
        cwd: Path,
        opts: LeadOptions,
        spec: StageSpec,
        backend_name: str = "claude",
    ) -> None:
        self._cwd = cwd
        self._opts = opts
        self._spec = spec
        self._backend_name = backend_name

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

    def memory_access(self) -> str:
        return "read"

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        # #770 / #1347: shepherd_lead schema を渡す。stage body への埋め込みは撤去済みなので、
        # これがモデルに形を伝える唯一の手段。CLI は制約付きデコーディングではなく事後検証と再試行で
        # 形を守らせる（#2307）。lead の欄は短いので崩れない。
        return lead_output_schema()

    def env(self) -> dict[str, str]:
        return dict(os.environ)


# ---------------------------------------------------------------------------
# Port 実装
# ---------------------------------------------------------------------------


# `lead` skill の SKILL.md の Step 1 ガードが探すマーカー。
# 両者が一致しないと CLI override が黙って効かなくなるため、SKILL.md 側を
# 編集する際は本定数も同期すること。
_OVERRIDE_HEADER = "## 明示指定"


# LEADER.md の決定論 sidecar（#913 S1a）。検証済み LeadData を JSON で残し、whole-dog-in-container
# 経路で host が egress するときに再 parse（lossy）でなく確定値として読む。LEADER.md と同じ
# 1_Communication/ に co-locate するので、container（/work mount）と host（dir mount 元）の両方から
# 同一ファイルを指す。
def _lead_sidecar_path(dir_path: Path) -> Path:
    return dir_path / "1_Communication" / "lead.json"


def _read_lead_sidecar(dir_path: Path) -> LeadData | None:
    """sidecar lead.json を ``LeadData`` に読み戻す（無効・欠損なら ``None``）。"""
    path = _lead_sidecar_path(dir_path)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return LeadData(**raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


class _CliLeadGateway:
    """``AgentGateway`` の CLI 実装。

    lead は ``async with backend as be: await be.turn(prompt)`` で one-shot 実行する。
    入力候補の絞り込み（どれが直近 client meeting か等）はスキル側で行わせるため、
    プロンプトには判定済みのファイル名を埋め込まず、スコープのみを示す。
    """

    def __init__(
        self,
        cwd: Path,
        opts: LeadOptions,
        backend_name: str = "claude",
    ) -> None:
        self._cwd = cwd
        self._opts = opts
        self._backend_name = backend_name

    async def lead(self, last_client_meeting: str | None = None) -> TurnResult:
        from doggies.services.project_memory import discovery

        memory = discovery(self._cwd)
        # SKILL.md の Step 1 ガードと文字列一致させる必要があるためここで一元管理する
        # （`lead` skill の SKILL.md を更新するときは必ずこの定数も同期）。
        override_section = (
            f"\n{_OVERRIDE_HEADER}\n"
            f"- `last_client_meeting` = `{last_client_meeting}` （CLI で指定済み。"
            "SKILL.md の Step 1 判定はスキップし、このファイルを直接使うこと）\n"
            if last_client_meeting
            else ""
        )
        # チャットから作った議事録にはクライアントの発言者も載るので、名前や参加者では会議と見分けられない（#161）。
        chat = sorted(path.relative_to(self._cwd).as_posix() for path in chat_minutes_to_exclude(self._cwd))
        chat_section = (
            "\n## チャットから作った議事録\n"
            "次のファイルは会議ではない。`last_client_meeting` に選ばず、internal として扱うこと。\n"
            + "".join(f"- `{path}`\n" for path in chat)
            if chat
            else ""
        )
        prompt = (
            "`lead` スキルを実行してください。\n"
            "プロジェクトルート: . (cwd)\n"
            "出力: ファイルは書かず、shepherd_lead schema 準拠の JSON を最終メッセージ"
            "として返すこと（.md / Slack への描画は Python が決定論的に行う）。\n\n"
            "## 入力スコープ\n"
            "- `0_KeyContext/` 直下の .md と、`.doggies/memories/` の関連する記憶だけ。\n"
            "  対象 client（企業名・関係者）はここから特定すること（CLI からは渡されない）。\n"
            "- `1_Communication/Minutes/` とその下位フォルダの .md から（ドットで始まるフォルダは除く）、\n"
            "  SKILL.md のルールに従って\n"
            "  「直近の client meeting」と「その以降の internal meetings」を\n"
            "  あなた自身が特定して読むこと。\n" + chat_section + override_section
        )
        return await self._run_one_shot("\n\n".join(filter(None, (memory, prompt))), SHEPHERD_LEAD)

    async def _run_one_shot(self, prompt: str, spec: StageSpec) -> TurnResult:
        ctx = _LeadStageContext(
            cwd=self._cwd,
            opts=self._opts,
            spec=spec,
            backend_name=self._backend_name,
        )
        backend = resolve(spec, ctx=ctx, backend_name=self._backend_name)
        async with backend as be:
            return await be.turn(prompt)


# ---------------------------------------------------------------------------
# Command entrypoint
# ---------------------------------------------------------------------------


def _resolve_last_client_meeting(raw: str | None, dir_path: Path) -> str | None:
    """CLI ``--last-client-meeting-minutes`` を ``dir_path`` 相対 POSIX 文字列に正規化する。

    存在チェックは click 側 (``type=click.Path(exists=True)``) で済んでいる前提。
    ``dir_path`` 配下に無い場合は ``sys.exit(1)``。POSIX 形式に揃えるのは、プロンプトに
    埋め込まれて OneDrive (NFD) など別 FS 上の Claude に解釈される可能性があるため
    （`services/claude._rel_posix` と同じ理由）。
    """
    if not raw:
        return None
    cand = Path(raw).expanduser().resolve()
    try:
        return cand.relative_to(dir_path).as_posix()
    except ValueError:
        console.print(f"[red]last client meeting must live under {dir_path}: {cand}[/]")
        sys.exit(1)


def _lead_card(data: LeadData) -> Card:
    """検証済み ``LeadData`` を一方向リッチ表示 ``Card`` に組む（Block Kit 描画は services/slack）。

    犬は Slack wire format を知らず、汎用語彙 (`Card` / `Block`) を組むだけ。fallback は通知
    バナー / モバイルプレビュー用の plain text（``render_slack_text``）。
    """
    return Card(
        blocks=(
            Block(kind="header", text=f"{data.client} — 次回ミーティング準備"),
            Block(kind="section", label="前回打ち合わせの内容"),
            Block(kind="bullets", items=tuple(data.previous_discussion)),
            Block(kind="section", label="今回打ち合わせで議論したいこと"),
            Block(kind="bullets", items=tuple(data.next_topics)),
        ),
        fallback=render_slack_text(data),
    )


def _post_notification(project: Path, data: LeadData) -> bool:
    """host が解決した通知先へ検証済みの結果を投稿する。"""
    plan = resolve_notification_plan(project)
    for notice in plan.notices:
        console.print(f"[yellow]{MARK_WARN} {notice}[/]")
    channel = plan.notifications
    if channel is None:
        return False
    channel.post_card(_lead_card(data))
    failures = channel.take_failures()
    if failures:
        console.print(f"[yellow]{MARK_WARN} 通知の一部が失敗: {'; '.join(failures)}[/]")
    return True


def _run_lead_and_write(
    dir_path: Path,
    *,
    project_type: str,
    last_client_meeting: str | None,
    backend_name: str,
    verbose: bool,
    runlog: RunLog,
) -> tuple[LeadData | None, LeadResult]:
    """lead one-shot session を回し、結果を ``1_Communication/LEADER.md`` に書く中核。

    skill を user scope へ install してから session を実行し、``parse_lead`` で検証する。検証成功なら
    ``render_leader_md`` で LEADER.md を生成し ``(LeadData, LeadResult)`` を返す。検証失敗（soft-fail）なら
    生テキストを LEADER.md に退避して ``lead_invalid`` を RunLog し ``(None, LeadResult)`` を返す（壊れた内容を
    Slack へ投げないのは呼び出し側の責務）。Slack 投稿は host の ``_post_notification`` が担う。
    """
    opts = LeadOptions(verbose=verbose)
    # confined 実行では no-op（#1565）。host が spawn 前に install 済み（``_run_lead_in_container``）。
    install_user_skills("shepherd-lead", project_type, backend_name=backend_name)
    sweep_project_skills(dir_path, "shepherd-lead", project_type, backend_name=backend_name)
    gateway = _CliLeadGateway(dir_path, opts, backend_name=backend_name)
    result = asyncio.run(run_lead_session(gateway, last_client_meeting=last_client_meeting))

    leader_path = dir_path / "1_Communication" / "LEADER.md"
    leader_path.parent.mkdir(parents=True, exist_ok=True)
    data = parse_lead(result)
    if data is None:
        # soft-fail: 生テキストを退避し、壊れた内容を共有チャンネルに投げない。
        leader_path.write_text(result.result, encoding="utf-8")
        runlog.event_sync("lead_invalid", stage="lead", level="warning", session_id=result.session_id)
        return None, result
    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    leader_path.write_text(render_leader_md(data, updated_at=updated_at), encoding="utf-8")
    # 決定論 sidecar（#913 S1a）: whole-dog-in-container 経路で host が egress するとき、markdown を
    # 再 parse（lossy）せず確定 LeadData を読めるよう JSON を残す。in-process 経路でも常に書く
    # （host/コンテナで分岐させず単一の書き出しに揃える）。
    _lead_sidecar_path(dir_path).write_text(
        json.dumps(dataclasses.asdict(data), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return data, result


def _container_lead_argv(*, backend_name: str, last_rel: str | None) -> list[str]:
    """コンテナ内 ``doggies`` ENTRYPOINT へ渡す ``shepherd lead`` の argv（#913 S1a）。

    ``DIR`` は **位置引数**（``shepherd join`` は ``--dir`` を持つが ``shepherd lead`` は
    ``@click.argument("dir")``。両者を取り違えると in-container で "No such option: --dir"
    になる）。コンテナは常に ``--quiet``（egress = host invariant）で artifact だけ書く。
    """
    argv = ["shepherd", "lead", "/work", "--quiet", "--backend", backend_name, *effort_cli_args()]
    if last_rel:
        # コンテナ内のパスは /work mount 起点。host 相対 POSIX を /work 配下へ読み替える。
        argv += ["--last-client-meeting-minutes", f"/work/{last_rel}"]
    return argv


def _run_lead_in_container(
    dir_path: Path,
    *,
    settings: Settings | None,
    last_rel: str | None,
    backend_name: str,
    quiet: bool,
) -> None:
    """host から compute コンテナで lead を回し、artifact を読んで host が egress する（#913 S1a）。

    コンテナは project だけを mount して走るため、物理的に sibling の client フォルダを読めず
    #869 の漏洩が構造的に不可能になる。コンテナは ``--quiet`` で artifact（LEADER.md + lead.json）
    を書くだけで Slack へは post しない（egress = host invariant）。host はコンテナ exit(0) 後に
    決定論 sidecar ``1_Communication/lead.json`` を読み戻して Slack へ投稿する。

    ユーザー向けの進捗・完了表示もここ（host）が一元的に出す（#1359）: confined 子の
    stdout/stderr は親端末へ継承されるため、子が成功バナーを出すと host のバナーと二重に
    見える（seatbelt は ``/work`` を実パスへ読み替えるため区別も付かない）。

    spawn 直前に host が user scope skills を install する（#1565）。lead の install は
    ``_run_lead_compute``（＝ confined 子の中でしか走らない）にあり、そこでは guard により
    no-op になるため、ここを通さないと lead は skills を一度も install しない。子に skill を
    見せる効果は無い（#1518）— 担保するのは host 側 user scope の正しさである。
    """
    # project_type は呼び出し元が解決済みの ``settings`` から導く（設定ファイルを二度読まない）。
    install_user_skills(
        "shepherd-lead", effective_project_type(settings.project if settings else None), backend_name=backend_name
    )
    argv = _container_lead_argv(backend_name=backend_name, last_rel=last_rel)
    suffix = f" / last_client_meeting={last_rel}" if last_rel else ""
    console.print(f"[dim]shepherd lead {DASH} dir={dir_path}{suffix}[/]")
    # Live spinner は使わない: confined 子は stdio を継承しており、失敗時に子が stderr へ流す
    # エラー（#1332）が spinner の再描画と衝突して壊れる。走行中は静的 1 行で示す。
    console.print(f"[dim]{dir_path.name} の shepherd lead を実行中...[/]")
    rc = confinement.run_confined(
        argv,
        project_dir=dir_path,
        backend_name=backend_name,
        hydrate_globs=("0_KeyContext/**/*.md", "1_Communication/Minutes/**/*.md"),
    )
    if rc != 0:
        # container 内プロセスの実 stderr（＝失敗理由）は既に端末へ流れている（#1332 で
        # 生 traceback ではなく意味あるメッセージに整形済み）。host 側はそれに doctor 導線を
        # 添えて非ゼロ exit する。
        console.print(f"[red]{MARK_NG} container での shepherd lead が失敗しました (exit {rc})[/]")
        console.print("[yellow]詳しくは `doggies doctor shepherd` で原因を診断できます。[/]")
        sys.exit(rc)

    data = _read_lead_sidecar(dir_path)
    leader_path = dir_path / "1_Communication" / "LEADER.md"
    if data is None:
        # コンテナ側が soft-fail（検証失敗）したケース: lead.json が無い / 壊れている。
        # LEADER.md には生テキストが退避済み。Slack へは投げない。
        console.print(
            f"[yellow]{MARK_WARN} コンテナ出力の検証 sidecar が読めませんでした。通知先への投稿はスキップします"
            f"（LEADER.md は {leader_path}）[/]"
        )
        return

    # enforcement（seatbelt/bwrap/windows）は container とは限らないため中立な文言で出す（#1359）。
    console.print(f"{MARK_OK} shepherd lead 完了")
    console.print(f"   出力先: {leader_path}")
    if quiet:
        console.print("[dim]--quiet: 通知先への投稿はスキップ[/]")
        return
    try:
        posted = _post_notification(dir_path, data)
        console.print("通知先に投稿しました" if posted else "[dim]有効な通知先が無いため投稿なし[/]")
    except Exception as exc:  # noqa: BLE001 — 投稿失敗で .md まで失わせない
        console.print(f"[yellow]{MARK_WARN} 通知先への投稿に失敗: {exc}[/]")


def run_lead(
    dir: str = ".",
    verbose: bool = False,
    *,
    last_client_meeting: str | None = None,
    backend_name: str = "claude",
    quiet: bool = False,
) -> None:
    """shepherd lead one-shot 実行。

    agent は shepherd_lead schema 準拠の JSON を返し、Python が決定論的に
    ``1_Communication/LEADER.md`` を生成し、channel 設定済みなら Slack へ投稿する（#770）。
    対象 client は skill が ``0_KeyContext/`` から特定するため CLI 引数では受け取らない
    （#769）。

    whole-dog-in-container（#913 S1a）: host から呼ばれた場合（``DOGGIES_IN_CONTAINER`` なし）は
    project だけを mount した compute コンテナ内で agent を走らせ、host は artifact（LEADER.md +
    lead.json）を読んで egress する。コンテナ内で再帰呼出された場合（``DOGGIES_IN_CONTAINER=1``）は
    in-process パスで artifact を書く（egress もユーザー向け表示もしない＝いずれも host の責務。
    #1359）。

    Args:
        dir: プロジェクトディレクトリ（デフォルト カレント）
        verbose: Claude subprocess の詳細ログを出力するか
        last_client_meeting: 直近 client meeting 議事録のパス（明示指定）。
            指定時は skill 側の判定をスキップする。``dir`` 配下にある必要がある。
        quiet: Slack 投稿を抑止し LEADER.md 生成のみ行う。
    """
    dir_path = Path(dir).resolve()
    if not dir_path.is_dir():
        console.print(f"[red]directory not found: {dir}[/]")
        sys.exit(1)

    last_rel = _resolve_last_client_meeting(last_client_meeting, dir_path)

    settings = find_org_settings(dir_path)

    # host 経路: agent をコンテナ内で丸ごと走らせ、host が artifact を読んで egress する（#913 S1a）。
    # コンテナ内（DOGGIES_IN_CONTAINER=1）では下の in-process パスに落ち、artifact を書く。
    if not confinement.is_confined():
        with RunLog(cwd=dir_path, dog="shepherd", run_kind="lead"):
            _run_lead_in_container(
                dir_path,
                settings=settings,
                last_rel=last_rel,
                backend_name=backend_name,
                quiet=quiet,
            )
        return

    _run_lead_compute(
        dir_path,
        last_rel=last_rel,
        backend_name=backend_name,
        verbose=verbose,
    )


def _run_lead_compute(
    dir_path: Path,
    *,
    last_rel: str | None,
    backend_name: str,
    verbose: bool,
) -> None:
    """confined 子（``DOGGIES_IN_CONTAINER=1``）の compute 経路: artifact + RunLog だけを書く。

    post-meeting の S1d（display/egress を剥いだ container 専用パス）と同型（#1359）。
    ユーザー向け表示も Slack 投稿（egress）も host（``_run_lead_in_container``）が一元所有
    するため、この関数は display ``console`` を参照しない（参照しないことが構造的ガード。
    背景は ``_run_lead_in_container`` docstring 参照）。soft-fail は退避のみ行い、表示は
    host が sidecar 欠如から検知して出す。失敗時の例外は従来どおり raise して stderr へ
    流す（#1332）。
    """
    project_type = resolve_project_type(dir_path)
    with RunLog(cwd=dir_path, dog="shepherd", run_kind="lead") as runlog:
        try:
            extra = {"last_client_meeting": last_rel} if last_rel else {}
            runlog.event_sync("lead_start", stage="lead", backend=backend_name, **extra)

            data, result = _run_lead_and_write(
                dir_path,
                project_type=project_type,
                last_client_meeting=last_rel,
                backend_name=backend_name,
                verbose=verbose,
                runlog=runlog,
            )

            if data is None:
                runlog.write_summary(
                    check_type="lead", session_id=result.session_id, status="invalid_response", backend=backend_name
                )
                return

            runlog.event_sync(
                "lead_end",
                stage="lead",
                session_id=result.session_id,
                result_chars=len(result.result or ""),
                slack_posted=False,
            )
            runlog.write_summary(
                check_type="lead",
                session_id=result.session_id,
                client=data.client,
                status="completed",
                backend=backend_name,
                slack_posted=False,
            )
        except Exception as exc:
            runlog.event_sync("error", stage="lead", level="error", kind=type(exc).__name__, message=str(exc))
            runlog.write_summary(check_type="lead", status="failed", error=str(exc), backend=backend_name)
            raise


__all__ = ["run_lead"]
