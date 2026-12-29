"""post-meeting を通常コンソールで実行するためのヘルパ群。

``Live(screen=True)`` を抜けた後の alt screen では議事録が終了時に消えて
しまうため、post-meeting は ``console.status`` スピナー付きで通常コンソー
ルに出す。

議事録生成の LLM は、会議直後・作り直し・取り込みのどれでも confined 子
（``shepherd post-meeting-minutes``）で回す（#1438 / #3352）。host のプロセスの中で LLM を
回す経路は持たない。子の中で ``_CliAgentGateway.post_meeting_minutes`` が stage 用 backend を
``async with`` で開閉する。本モジュールは backend のライフサイクルを所有しない。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, TextIO

import click
from rich.console import Console

from doggies import display
from doggies.commands import usage
from doggies.assets import install_user_skills, resolve_project_type
from doggies.commands.console_encoding import MARK_WARN
from doggies.commands.shepherd.adapters import CliShepherdRuntime, _CliAgentGateway
from doggies.commands.shepherd.broadcast import _record_runlog, render_minutes_failure
from doggies.commands.shepherd.event_handlers import emit_wire_event, wire_emit
from doggies.commands.shepherd.post_meeting_child import minutes_run_sidecar_path, record_minutes_child
from doggies.commands.shepherd.post_meeting_diagram import generate_meeting_diagram_confined
from doggies.commands.shepherd.post_meeting_abort import HostAbortWatch
from doggies.commands.shepherd.stages import SHEPHERD_POST_MEETING
from doggies.services.llm.effort import effort_cli_args
from doggies.services import confinement
from doggies.services.shepherd_host_metrics import awake_clock
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.events import ShepherdEvent
from doggies.domain.shepherd.meeting_diagram import STEP as MEETING_DIAGRAM_STEP
from doggies.domain.shepherd.minutes import iter_minutes
from doggies.domain.shepherd.session import run_pdf_step, run_post_meeting_session
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.paths import SESSIONS_DIR, session_audio_path
from doggies.services.confinement.child_stderr import ChildSlot, child_slot
from doggies.services.runlog import current_runlog

if TYPE_CHECKING:
    from doggies.commands.shepherd.broadcast import ShepherdBroadcast
    from doggies.domain.shepherd.telemetry import ShepherdTelemetry

console = Console(highlight=False)


@dataclass(frozen=True)
class _Step:
    """post-meeting の 1 ステップの宣言（#2043）。

    以前は「表示ラベル」「gate の既定」「候補に出す条件」「前提 step」の 4 つの性質が
    ``_STEP_LABELS`` / ``_DEFAULT_ON`` / ``_available_steps`` / ``_enforce_minutes_dependency``
    の 4 箇所に分散しており、step を 1 つ足すたびに全箇所を lockstep で編集する必要があった
    （#2038 で ``pdf`` を足したときに実際にこれを踏んだ）。1 step の性質をこの dataclass 1 つに
    まとめ、4 つの導出関数（下記）がここから機械的に組み立てられるようにする。

    ``_STEPS`` タプルの **宣言順 = gate の表示順**（#567 / #2038 由来。開発チームの指定で
    ``pdf`` は ``slack`` の下に出る）。

    **宣言順は実行順ではない**（#2042 で変わった）。実行の順序は層で決まる:
    domain の成果物ステップ（``minutes`` → ``pdf``）がすべて終わってから、driver の egress
    （``slack``）が走る。``pdf`` を domain へ移した結果、実行は ``minutes`` → ``pdf`` → ``slack``
    になり、宣言順（``minutes`` → ``slack`` → ``pdf``）とは一致しなくなった。
    ``pdf`` は Slack 添付に使わないので順序差は観測できる挙動を変えない。
    """

    name: str
    label: str
    default_on: bool = False
    #: True なら slack_enabled が真のときだけ候補に出す（今のところ唯一の外部条件なので、
    #: 汎用の述語型ではなく専用フラグにする。増えたら述語型へ一般化する）。
    requires_slack_enabled: bool = False
    #: 前提 step（この step を選ぶと合わせて必須になる step）。推移的に解決される。
    requires: tuple[str, ...] = ()
    #: desktop の「会議後に作るもの」の選択に出すか（#2544）。議事録のあとに desktop が
    #: ``post-meeting-extras`` で作る追加の成果物だけが立てる。初期チェックは ``default_on``（#2572）。
    desktop_extra: bool = False
    #: soft-fail の端末文言（失敗理由 → 表示文字列）。``None`` なら汎用の 1 行。成果物ステップの
    #: soft-fail はどの層が実行する step でも ``PostMeetingStepFailed`` で届け、``_render_and_emit``
    #: を通って console と wire の 2 面へ出る（run の結末は反転させない。#2042 / #2072）。
    failure_text: Callable[[str], str] | None = None


# 会議後処理（C 成果物）のステップレジストリ（#567 / #2038 / #2043）。1 エントリ足すだけで
# 「候補に出る（_available_steps）・既定（_default_steps）・前提（_enforce_minutes_dependency）・
# gate の表示順（_STEP_LABELS の並び）」が揃う。**どの層が実行するかはここに書かない**
# （#2042 意思決定 3: 書くと domain がレジストリを知る必要が出て「domain は step 語彙を
# 知らない」= #2043 が守った性質を壊す）。
_STEPS: tuple[_Step, ...] = (
    _Step("minutes", label="議事録を作成", default_on=True),
    # Slack の失敗は設定起因が大半なので、#1365 の診断コマンド導線つき定型文で出す（#2072 意思決定 1）。
    _Step(
        "slack",
        label="通知先に投稿",
        default_on=True,
        requires_slack_enabled=True,
        requires=("minutes",),
        failure_text=render_minutes_failure,
    ),
    # 既定チェックに含めないのは、gate を出せない経路（非TTY 等）で PDF が黙って増えるのを
    # 避けるため（#2038）。requires_slack_enabled を立てないのは、前提が minutes だけで
    # 変換器（reportlab）が core dependency のため環境差が無いから。
    _Step("pdf", label="PDF 版も作成", requires=("minutes",), desktop_extra=True),
    # 既定に含めないのは pdf と同じ理由に加え、LLM を 1 回余計に回す（実測で 1 回あたり約 0.7〜1.7 USD・約 2 分）
    # から（#2536）。desktop の選択でも初めはチェックしない（#2572）。
    _Step("meeting_diagram", label="会議の図解を作成", requires=("minutes",), desktop_extra=True),
)

# 表示ラベル。順序 = gate の表示順 (#567 / #2038)。レジストリからの導出。
_STEP_LABELS: dict[str, str] = {step.name: step.label for step in _STEPS}
_STEPS_BY_NAME: dict[str, _Step] = {step.name: step for step in _STEPS}

#: 進行中ステップの行頭マーカー。元は ``▶``（U+25B6）だったが cp932 に無く、ja-JP Windows の
#: 議事録化が ``UnicodeEncodeError`` でプロセスごと落ちていた（#1996 の実機報告そのもの）。
#: 入口の ``console_encoding`` seam でも救えるが、そこで救うと ``?`` に化けるだけなので、
#: 本経路は最初から ASCII で書く（seam は他犬の装飾グリフのための保険として残る）。
_STEP_MARKER = ">"


#: 議事録生成が失敗した run に積む機械可読な理由（RunLog ``failed_reasons.reason`` と sidecar の
#: ``error_kind`` で同じ綴りを使う。doctor / desktop がこの 1 語で本件を拾えるようにする）。#1700。
POST_MEETING_FAILED_REASON = "post_meeting_minutes_failed"


# ---- 議事録 sidecar（.post-meeting-result.json）------------------------------
# session ディレクトリに置く「この録音は議事録化済み / その場所」の per-session 記録。
# 元々は container→host の IPC（whole-dog-in-container #913 S1d）だったが、local listen /
# regenerate も含めた全 post-meeting 経路の confined 子（`run_post_meeting_minutes`）が書くことで、「議事録済みか」の
# 単一正典になる（#1105: transcript あり & sidecar なし = 未議事録）。host（dir mount 元）と
# container（/work mount）の双方から同一ファイルを指すよう session ディレクトリ配下に置く。
def _minutes_sidecar_path(session_dir: Path) -> Path:
    # post-meeting 結果 sidecar は専用名にする（#913 S1d）。
    return session_dir / ".post-meeting-result.json"


@dataclass(frozen=True)
class PostMeetingResult:
    """post-meeting の結末（成功も失敗も同じ 1 つの契約で運ぶ）。#913 S1d / #1700。

    #1700 以前は「議事録パスと要約」しか運べず、失敗は confined 境界で ``None`` に潰れて
    **exit 0 / status completed へ反転**していた。失敗理由を同じ経路に乗せることで、子・親の
    どちらから見ても「議事録が無い」と「なぜ無いか」が同時に読める。

    ``error_kind`` は子が RunLog へ積む失敗理由と同じ機械可読ラベル（``failed_reasons.reason``
    と一致させる）。``minutes_path`` が ``None`` かつ ``error_kind`` が ``None`` は
    「そもそも議事録 turn が走っていない」（transcript 空・step 未選択）を意味する。
    """

    minutes_path: Path | None = None
    summary_text: str = ""
    error_kind: str | None = None
    error_message: str = ""
    #: 記録の指す先に議事録が無かったときの探し直しの結果（#3223）。``""`` = 探し直していない、
    #: ``moved`` = 同名の 1 件を使った、``ambiguous`` = 同名が複数で選ばなかった、``missing`` = 無かった。
    minutes_lookup: str = ""
    #: 探し直しで見つかった同名の議事録（project 相対）。
    minutes_candidates: tuple[str, ...] = ()

    @property
    def failed(self) -> bool:
        return self.error_kind is not None


def _write_minutes_sidecar(session_dir: Path, *, minutes_path: Path, abs_dir: Path, summary_text: str) -> None:
    """議事録生成成功を session ディレクトリの sidecar に刻む（#913 S1d / #1105）。

    ``minutes_rel`` は project 相対で書く（host は dir mount 元、container は /work mount で
    絶対パスが食い違うため）。読み戻しは ``_read_minutes_sidecar``（listen.py）。JSON キー
    （``minutes_rel`` / ``summary_text``）は cross-process 契約なので、書き手が分散しても
    ここに集約してドリフトを防ぐ。
    """
    try:
        minutes_rel = minutes_path.resolve().relative_to(abs_dir).as_posix()
    except ValueError:
        minutes_rel = str(minutes_path)
    _write_sidecar(session_dir, {"minutes_rel": minutes_rel, "summary_text": summary_text})


def _write_minutes_failure_sidecar(session_dir: Path, *, error_message: str) -> None:
    """議事録生成の**失敗**を同じ sidecar に刻む（#1700）。

    成功時と同じファイルへ書くのは、host が「sidecar が無い＝何も分からない」と
    「sidecar がある＝結末が分かる」を 1 回の読み取りで判別できるようにするため。
    ``minutes_rel`` は書かないので、``list-recordings`` は従来どおり「未議事録」と判定する
    （＝ ``regenerate-minutes`` の対象に残る）。ただし**既存の payload は消さない** — 同じ
    session_ts で 2 回目を回して失敗したとき、1 回目が刻んだ議事録パスまで消すと、``.md`` が
    ディスクに在るのに「未議事録」に化けてしまう。
    """
    payload = _read_sidecar_payload(session_dir)
    payload.update({"error_kind": POST_MEETING_FAILED_REASON, "error_message": error_message})
    _write_sidecar(session_dir, payload)


def _write_sidecar(session_dir: Path, payload: dict[str, str]) -> None:
    _minutes_sidecar_path(session_dir).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _read_sidecar_payload(session_dir: Path) -> dict[str, str]:
    """sidecar の生 JSON（無い / 壊れていれば空 dict）。読み戻しの入口をここ 1 つに保つ。"""
    path = _minutes_sidecar_path(session_dir)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def recorded_minutes_rel(session_dir: Path) -> str | None:
    """一度成功したときに記録した議事録の project 相対パス。成功の記録が無ければ None（#568）。

    「成功の記録」は空でない ``minutes_rel``。``_write_minutes_failure_sidecar`` は前の payload を
    消さないので、成功のあとに失敗が足されても値は残る。書き方と読み方をこのモジュールに揃えて
    置き、使う側（``list-recordings``）はキー名もこの規則も知らずに済むようにする。ファイルが今も
    あるかは確かめない（今の場所が要るときは ``_read_minutes_sidecar``）。
    """
    value = _read_sidecar_payload(session_dir).get("minutes_rel")
    return value if isinstance(value, str) and value else None


def _read_minutes_sidecar(session_dir: Path, abs_dir: Path) -> PostMeetingResult:
    """議事録 sidecar を ``PostMeetingResult`` に読み戻す（#913 S1d / #1700）。

    sidecar が無い / 壊れている / 議事録パスが project 外 or 実在しないファイルを指す場合は
    ``minutes_path=None``。会議直後の結果の読み取りが使う。``list-recordings`` の未議事録の判定は
    ファイルの実在を見ずに ``recorded_minutes_rel`` で行う（#568）。
    ``minutes_rel`` は project 相対なので ``abs_dir`` 起点で絶対パスへ復元する。

    指す先に無いときは ``Minutes/`` 以下を同じファイル名で探し直す（#3223。Doberman が議事録を
    月別フォルダへ移しても、Shepherd の記録は書き換えない）。1 件だけならそれを使い、0 件・複数なら
    使わない。結果は ``minutes_lookup`` で呼び出し元へ返し、残し方は呼び出し元が決める。
    """
    payload = _read_sidecar_payload(session_dir)
    minutes_rel = payload.get("minutes_rel", "")
    minutes_path = (abs_dir / minutes_rel).resolve() if minutes_rel else None
    lookup, candidates = "", ()
    if minutes_path is not None and not minutes_path.is_file():
        name = Path(minutes_rel).name
        found = sorted(path for path in iter_minutes(abs_dir) if path.name == name)
        candidates = tuple(path.relative_to(abs_dir).as_posix() for path in found)
        lookup = {0: "missing", 1: "moved"}.get(len(found), "ambiguous")
        minutes_path = found[0].resolve() if lookup == "moved" else None
    return PostMeetingResult(
        minutes_path=minutes_path,
        summary_text=payload.get("summary_text", "") or "",
        error_kind=payload.get("error_kind") or None,
        error_message=payload.get("error_message", "") or "",
        minutes_lookup=lookup,
        minutes_candidates=candidates,
    )


def _container_post_meeting_argv(*, session_ts: str, backend_name: str, agent: str = "shepherd") -> list[str]:
    """confined ``doggies`` へ渡す ``shepherd post-meeting-minutes`` の argv（#913 S1d）。

    ``DIR`` は位置引数（``shepherd join`` の ``--dir`` と取り違えると "No such option: --dir"）。transcript は
    ``{DIR}/.doggies/sessions/{session_ts}/transcript.txt`` を読むので ``--session-ts`` で渡す。
    ``agent`` は host の CLI オプションを伝播する。
    """
    argv = [
        "shepherd",
        "post-meeting-minutes",
        confinement.PROJECT_PLACEHOLDER,
        "--session-ts",
        session_ts,
        "--backend",
        backend_name,
        *effort_cli_args(),
        "--agent",
        agent,
    ]
    return argv


def post_meeting_progress(wire_out: "TextIO | None", marker: Path | None = None) -> Callable[..., None]:
    """会議後の処理の段階と進み具合を、RunLog と desktop（wire）へ出す受け口（#2954）。

    段階が変わったとき（``detail`` なし）は RunLog に ``post_meeting_stage`` を残す。止まったとき、
    最後に通った段階を doctor が答えるため。文字起こしの区間ごとの進み具合（``detail`` あり）は
    区間の event が RunLog に残っているので、wire にだけ出す。
    ``post_meeting_stage`` にはスリープを除く時計の読みも残し、停止確定（``listen_teardown_started``）
    からの区間にスリープが含まれたかを doctor が出せるようにする（#2986）。
    """

    latest: dict[str, object] = {}
    updated_at = 0.0

    def report(step: str, **detail: object) -> None:
        nonlocal updated_at
        if not detail:
            awake, clock = awake_clock()
            _record_runlog(
                "post_meeting_stage", stage="post_meeting", step=step, awake_clock_s=round(awake, 3), clock=clock
            )
        wire_emit(wire_out, "post_meeting_progress", {"step": step, **detail})
        if marker is not None:
            # 再接続時も同じ進捗を読めるようにする。議事録生成中も最終区間の失敗数を残す。
            latest.update(detail, step=step, pid=os.getpid())
            now = time.monotonic()
            if detail and now - updated_at < 3 and detail.get("done") != detail.get("total"):
                return
            updated_at = now
            try:
                with tempfile.NamedTemporaryFile(dir=marker.parent, delete_on_close=False) as tmp:
                    tmp.write(json.dumps(latest).encode())
                    tmp.close()
                    os.replace(tmp.name, marker)
            except OSError as exc:
                _record_runlog("post_marker_unwritable", stage="post_meeting", error_type=type(exc).__name__)

    return report


def _record_parent() -> None:
    """会議後の処理を起動した親（desktop か端末か）を残す（#2954）。desktop が先に消えたかを突き合わせる鍵。

    desktop は子に ``DOGGIES_DESKTOP_CHILD_ID``（applog の ``child_id`` と同じ値）を渡す。開発起動では
    ``DOGGIES_DESKTOP_INSTANCE`` も継がれる。渡されていなければ、その名前を ``unavailable`` に残す。
    """
    child_id = os.environ.get("DOGGIES_DESKTOP_CHILD_ID")
    instance = os.environ.get("DOGGIES_DESKTOP_INSTANCE")
    unavailable = [
        name for name, value in (("desktop_child_id", child_id), ("desktop_instance", instance)) if not value
    ]
    _record_runlog(
        "post_meeting_parent",
        stage="post_meeting",
        pid=os.getpid(),
        parent_pid=os.getppid(),
        desktop_child_id=child_id,
        desktop_instance=instance,
        unavailable=unavailable,
    )


async def generate_minutes_confined(
    abs_dir: Path,
    *,
    session_ts: str,
    agent: str,
    backend_name: str,
    progress: Callable[..., None] | None = None,
) -> tuple[int, PostMeetingResult]:
    """議事録生成 LLM を confined プロセスで回し、``(exit code, 結末)`` を返す。

    録音全体の文字起こしは、session の manifest に残した会議の言語で行う（#3098）。言語は文字起こしの
    側が session から読むので、ここでは運ばない。

    host 側 post-meeting の唯一の compute 入口（#1438）。全入口が ``_run_post_meeting_confined`` を経て
    ここを通るので（#3368）、argv・pre-hydrate
    対象・sidecar の読み戻しという「confined 子との契約」が 1 箇所に閉じる。egress はしない
    （呼び出し側が host で行う＝egress = host invariant）。

    spawn 直前に host が user scope skills を install する（#1565）。confined 子側の
    ``install_user_skills`` は guard で no-op になるため、ここを通さないと「誰も install しない」
    経路になる。**これは seatbelt/bwrap の子に skill を見せるものではない**（子は config home が
    session_tmp へ逃げており host の user scope を読まない = #1518）。ここで担保するのは host 側
    user scope が正しく保たれること（prune / hash refresh）で、#1518 の per-run 配送が入ったとき
    その配送元になる。
    """
    install_user_skills(SHEPHERD_POST_MEETING.agent_id, resolve_project_type(abs_dir), backend_name=backend_name)
    argv = _container_post_meeting_argv(session_ts=session_ts, backend_name=backend_name, agent=agent)
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    audio = session_audio_path(session_dir)
    if audio is not None:
        if progress is not None:
            progress("transcription")
        # 音声モデル・OS音声サービスはhostの資源。LLMの檻へ権限を足さない。
        from doggies.domain.shepherd.session import _final_transcript

        transcript_path = session_dir / "transcript.txt"
        fallback = transcript_path.read_text(encoding="utf-8") if transcript_path.is_file() else ""
        text = await _final_transcript(audio, fallback, asyncio.Queue(), progress=progress)
        (session_dir / ".post-meeting-input.txt").write_text(text, encoding="utf-8")
        argv.append("--prepared-input")
    if progress is not None:
        progress("minutes")
    # 前回の子の run_id を今回の子と取り違えないよう、spawn 前に消す（#2985）。
    with contextlib.suppress(OSError):
        minutes_run_sidecar_path(session_dir).unlink(missing_ok=True)
    exit_code: int | None = None
    try:
        rc = await asyncio.to_thread(
            confinement.run_confined,
            argv,
            project_dir=abs_dir,
            backend_name=backend_name,
            # OneDrive Files-On-Demand 対策の pre-hydrate（transcript と既存議事録）。
            hydrate_globs=(f"{SESSIONS_DIR}/{session_ts}/transcript.txt", "1_Communication/Minutes/**/*.md"),
        )
        exit_code = rc
    except click.ClickException as exc:
        # 檻を起動できなかった（方式の指定ミス・ログインを子に渡す準備の失敗など）。OS を問わず檻の外で
        # 生成し直さず、議事録の子の失敗と同じ結末にして呼び出し側に返す（#3352）。
        return 1, PostMeetingResult(error_message=f"confined プロセスを起動できませんでした: {exc.message}")
    finally:
        record_minutes_child(session_dir, exit_code)
    # sidecar は **rc に関わらず** 読む（#1700）。子は失敗時も理由を sidecar に残すので、
    # 非 0 で即 return すると「exit N」だけが残り真因（transport 断等）が親へ届かない。
    result = _read_minutes_sidecar(session_dir, abs_dir)
    if result.minutes_lookup:
        _record_runlog(
            "minutes_lookup",
            stage="post_meeting",
            outcome=result.minutes_lookup,
            session_ts=session_ts,
            candidates=list(result.minutes_candidates),
        )
    return rc, result


def extra_steps_catalog() -> list[dict[str, object]]:
    """追加の成果物の一覧（名前・表示名・desktop での初期チェック）。desktop はこれを読む（#2544 AC-10）。"""
    return [
        {"name": step.name, "label": step.label, "default": step.default_on} for step in _STEPS if step.desktop_extra
    ]


#: desktop が議事録のあとに作れる追加の成果物（``_STEPS`` の宣言順）。#2544。
EXTRA_STEPS: tuple[str, ...] = tuple(str(item["name"]) for item in extra_steps_catalog())


def _available_steps(slack_enabled: bool) -> list[str]:
    """gate に提示する候補。``_STEPS`` の宣言順のまま、条件を満たす step だけ残す
    (#567 / #2038 / #2043)。
    """
    return [step.name for step in _STEPS if not step.requires_slack_enabled or slack_enabled]


def _default_steps(available: list[str]) -> frozenset[str]:
    """既定チェック（＝gate を出さない経路の自動選択）。候補に無い step は落とす (#2038 / #2043)。"""
    return frozenset(step.name for step in _STEPS if step.name in available and step.default_on)


def _steps_without_gate(slack_enabled: bool, *, reason: str) -> frozenset[str]:
    """gate を出さずに既定チェックへ倒す。なぜ出さなかったかも残す (#2038)。

    非TTY / 非対話に加え、**gate を描けなかった場合**もここへ倒す（``reason`` で区別する）。
    """
    steps = _default_steps(_available_steps(slack_enabled))
    _record_runlog("post_meeting_gate_skipped", stage="post_meeting", reason=reason, steps=sorted(steps))
    return steps


def _enforce_minutes_dependency(selected: frozenset[str]) -> frozenset[str]:
    """選択された step の前提 step を必ず含める (#567 / #2038 / #2043)。

    ``_STEPS`` の ``requires`` を推移的に解決する（今は 1 段しか無いが、"slack / pdf は
    minutes を要求する" のようなリテラル集合をレジストリの追加のたびに書き足さずに済む）。
    """
    requires_by_name = {step.name: step.requires for step in _STEPS}
    resolved: set[str] = set()

    def _resolve(name: str) -> None:
        if name in resolved:
            return
        resolved.add(name)
        for required in requires_by_name.get(name, ()):
            _resolve(required)

    for name in selected:
        _resolve(name)
    return frozenset(resolved)


def _suspend_loop_sigint():
    """gate 表示中だけ asyncio の SIGINT handler を外し default SIGINT に戻す (#567)。

    listen フェーズが ``loop.add_signal_handler(SIGINT, stop.set)`` を貼っているため、
    そのままだと Ctrl+C が握られ gate を抜けられない。プロンプト中だけ default に戻し、
    Ctrl+C を ``KeyboardInterrupt`` として捕捉できるようにする。戻り値は復帰 callable。

    gate が textual App になった後（#2038）に残るのは **App が raw mode に入る前の窓** だけ
    である: raw mode 中の Ctrl+C は SIGINT にならずキーとして届き、App の priority binding が
    処理する（``ListenApp`` と同じ）。driver 起動中に Ctrl+C が来た場合だけがここの担当で、
    その時 ``run_async`` は ``KeyboardInterrupt`` を上げる。
    """
    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError, ValueError):
        loop.remove_signal_handler(signal.SIGINT)
    prev = signal.getsignal(signal.SIGINT)
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGINT, signal.default_int_handler)

    def restore() -> None:
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signal.SIGINT, prev)

    return restore


async def _select_post_meeting_outcome(*, slack_enabled: bool) -> tuple[frozenset[str], str]:
    """実行する会議後処理を決める gate (#567 → #2038 でチェックボックス化)。

    戻り値は ``(steps, reason)``。``reason`` は gate の結末（``GateOutcome.reason`` / gate を出さなかった
    理由）で、空の steps が「なぜ空なのか」を Slack 初投稿の書き換え理由に運ぶ（#2196）。

    - 非TTY（CI / pipe）→ 既定チェックを自動選択（gate を出さずハングさせない）
    - TTY → inline のチェックボックス TUI。↑↓/jk 移動・Space トグル・Enter 確定・q/Ctrl+C 中止
    - slack / pdf を選んだら minutes は必須（議事録 md を入力に使うため）

    gate を描けなかった場合（TERM 不明・driver 初期化失敗等）は**既定チェックへ倒す**。
    ここで空集合に倒すと、会議が終わった直後に議事録ごと失われる（#1700 と同じ損失）。
    非TTY 経路が既に同じ既定で自動実行しているので、挙動としても揃う。
    """
    available = _available_steps(slack_enabled)
    defaults = _default_steps(available)
    if not slack_enabled:
        console.print("[dim]・通知先への投稿: 有効な通知先が無いため候補外[/]")

    if not sys.stdin.isatty():
        steps = _steps_without_gate(slack_enabled, reason="not_a_tty")
        console.print(f"[dim]非対話環境のため会議後処理を既定のまま実行します: {sorted(steps)}[/]")
        return steps, "not_a_tty"

    # ``PostMeetingGateApp``/``GateOutcome``（textual App）の実体はここから先の TTY 経路でしか
    # 要らない。module 直下で import すると textual を非対話経路（list-recordings /
    # regenerate-minutes）にも読み込ませてしまうため、isatty 判定後に遅延 import する（#2044）。
    from doggies.tui.shepherd.post_meeting_gate import GateOutcome, PostMeetingGateApp

    app = PostMeetingGateApp(available=available, labels=_STEP_LABELS, defaults=defaults)
    restore = _suspend_loop_sigint()
    try:
        outcome = await app.run_async(inline=True, inline_no_clear=True)
    except KeyboardInterrupt:
        outcome = GateOutcome(frozenset(), "interrupt")
    except EOFError:
        outcome = GateOutcome(frozenset(), "eof")
    except Exception as exc:  # noqa: BLE001  (gate が描けなくても議事録を捨てない)
        console.print(f"[yellow]{MARK_WARN} 選択画面を出せませんでした（既定のまま実行します）: {exc}[/]")
        _record_runlog(
            "post_meeting_gate_failed",
            stage="post_meeting",
            level="warn",
            error_kind=type(exc).__name__,
            message=str(exc),
        )
        return _steps_without_gate(slack_enabled, reason="gate_render_failed"), "gate_render_failed"
    finally:
        restore()
    if outcome is None:  # App が結果を返さず終了した（cancel 等）。中止と同じ扱いにする。
        outcome = GateOutcome(frozenset(), "no_result")
    steps = _enforce_minutes_dependency(outcome.steps)
    _record_runlog("post_meeting_gate_selected", stage="post_meeting", reason=outcome.reason, steps=sorted(steps))
    return steps, outcome.reason


async def _abandon_thread(broadcast: "ShepherdBroadcast | None", reason: str) -> None:
    """Slack 初投稿を「途中中断」に書き換える（#2196）。broadcast が無い経路（regenerate 等）は no-op。"""
    if broadcast is not None:
        await broadcast.mark_abandoned(reason)


async def _begin_post_meeting(
    transcript,
    *,
    interactive: bool,
    slack_enabled: bool,
    wire_out: "TextIO | None",
    session_dir: "Path",
    broadcast: "ShepherdBroadcast | None" = None,
) -> frozenset[str] | None:
    """post-meeting の入口（入力ガード → ステップ確定 → 開始告知）。``None`` なら実行しない。

    会議直後と作り直し（``_run_post_meeting_confined``）でユーザー向け文言と wire event 名を
    一致させるため、どちらもこの 1 関数を通る。

    ガードは「transcript が空 **かつ** 録音も無い」で切る。``shepherd ingest`` で音声だけを
    取り込んだセッション（#1294）は transcript を持たず、録音のファイル転写（#1557）が入力に
    なるため、transcript の空だけで弾くと domain の転写経路へ一度も到達できない。
    """
    if not transcript.read_all().strip() and session_audio_path(session_dir) is None:
        console.print("\n[dim]transcript も録音も無いため会議後処理をスキップします。[/]")
        wire_emit(wire_out, "info", {"message": "transcript も録音も無いため会議後処理をスキップしました"})
        _record_runlog("post_meeting_skipped", stage="post_meeting", reason="no_transcript_and_no_audio")
        await _abandon_thread(broadcast, "no_transcript_and_no_audio")
        return None
    # ``interactive=False`` は ``--json`` / regenerate 等の非対話プロセス。gate で
    # ハングさせないため画面を出さず、既定チェック（``pdf`` を含まない）を自動選択する。
    if interactive:
        steps, reason = await _select_post_meeting_outcome(slack_enabled=slack_enabled)
    else:
        steps, reason = _steps_without_gate(slack_enabled, reason="non_interactive"), "non_interactive"
    if not steps:
        console.print("[yellow]会議後処理をスキップしました（何も選択されませんでした）。[/]")
        wire_emit(wire_out, "info", {"message": "会議後処理をスキップしました（何も選択されませんでした）"})
        # gate の空確定（「何もせず終了」/ q / Ctrl+C / 空 Enter / EOF / 結果なし）は中断と同じ扱い（#2196）。
        await _abandon_thread(broadcast, f"gate_{reason}")
        return None
    # gate でチェックした並びをそのまま控えとして返す（**実行順ではない**）。実行は層で決まり
    # domain の成果物 → driver の egress の順なので、直後に出る [>] マーカーの順とは一致しない
    # （#2042 で pdf が domain へ移った結果 minutes → pdf → slack になった）。順序を含意しない
    # 区切りにしてあるのはそのため（list の repr だと並びが順序に読める）。
    chosen = " / ".join(_STEP_LABELS[s] for s in _STEP_LABELS if s in steps)
    _record_parent()
    console.print(f"\n[dim]会議後処理: {chosen} を実行します[/]")
    # domain の PostMeetingStarted は post task 完了後の drain でしか届かないため、
    # 「議事録生成中」の liveness はここで eager に emit する（#1045）。
    # ``session_ts`` は desktop が議事録のあとに ``post-meeting-extras`` を起動するときに使う（#2544）。
    # ingest は session_ts を取り込み時に決めるので、desktop はここで初めて知る。
    wire_emit(wire_out, "post_meeting_started", {"steps": sorted(steps), "session_ts": session_dir.name})
    return steps


def _render_completed(e: ev.PostMeetingCompleted) -> None:
    display.print_post_meeting_timing(e.wall_ms, e.metrics)
    console.print(e.text)


def _render_step_failed(e: ev.PostMeetingStepFailed) -> None:
    """成果物ステップの soft-fail（#2042）。run は失敗にならないので「その成果物だけ落ちた」と出す。

    step 固有の文言はレジストリの ``_Step.failure_text`` が持つ（#2072）。
    """
    step = _STEPS_BY_NAME.get(e.step)
    if step is not None and step.failure_text is not None:
        console.print(step.failure_text(e.error))
        return
    label = _STEP_LABELS.get(e.step, e.step)
    console.print(f"[yellow]{MARK_WARN} {label}に失敗しました（議事録は保存済み）: {e.error}[/]")


_POST_MEETING_RENDERERS: dict = {
    ev.PostMeetingStepStarted: lambda e: console.print(f"[cyan]{_STEP_MARKER} {_STEP_LABELS.get(e.step, e.step)}[/]"),
    ev.PostMeetingStepFailed: _render_step_failed,
    ev.PostMeetingCompleted: _render_completed,
    ev.PostMeetingFailed: lambda e: print(f"{MARK_WARN} 会議後処理でエラーが発生しました: {e.error}", file=sys.stderr),
    ev.PostMeetingCancelled: lambda _e: console.print("\n[yellow]post-meeting cancelled by user[/]"),
}


def _drain_post_meeting_events(
    events_q: asyncio.Queue[ShepherdEvent],
    wire_out: "TextIO | None" = None,
    *,
    render: bool = True,
) -> PostMeetingResult:
    """Post-meeting 用のイベントキューを通常コンソールに流しつつ、結末を返す。

    返り値は後続の Slack アップロード（議事録パス・本文）と失敗伝播に使う。1 パスで拾うため
    呼び元での再走査は不要。``wire_out``（``--json``、#1045）設定時は同じ event を JSONL
    envelope としても書き出す（``minutes_written`` 等を desktop が受ける）。

    **``PostMeetingFailed`` を握り潰さない**（#1700）: 以前は完了 event だけを返していたため、
    失敗が呼び元では ``None``（＝「議事録が無い」）と区別できず、警告 1 行 + exit 0 に畳まれていた。

    結末は後勝ち。domain が ``PostMeetingFailed`` の直後に必ず return する（``_run_post_meeting``）
    ので、完了と失敗が 1 回の drain に同居することはない。
    """
    result = PostMeetingResult()
    while not events_q.empty():
        try:
            event = events_q.get_nowait()
        except asyncio.QueueEmpty:
            break
        if isinstance(event, ev.PostMeetingCompleted):
            result = PostMeetingResult(minutes_path=event.minutes_path, summary_text=event.text)
        elif isinstance(event, ev.PostMeetingFailed):
            result = PostMeetingResult(error_kind=POST_MEETING_FAILED_REASON, error_message=event.error)
        if render:
            _render_and_emit(event, wire_out)
        else:
            # confined 子（plumbing verb）は結末を sidecar で親へ渡すのが契約で、人間向けの
            # 描画は host が 1 回だけ行う。子側でも描くと、tool-gate / seatbelt の子 stdout が
            # 親コンソールへ素通りするため進捗ラベルと要約が二重に印字される（#1945 実測）。
            emit_wire_event(event, wire_out)
    return result


def _render_and_emit(event: ShepherdEvent, wire_out: "TextIO | None") -> None:
    """post-meeting event を端末（renderer があれば）と wire の両方へ出す唯一の点。

    confined 経路は domain の event queue を持たないが、**同じ event 型で同じ 2 面**に出す必要が
    ある（desktop が受ける envelope を経路ごとに手書きすると、片方だけ古い形のまま残る）。
    """
    renderer = _POST_MEETING_RENDERERS.get(type(event))
    if renderer is not None:
        renderer(event)
    emit_wire_event(event, wire_out)


@contextlib.contextmanager
def _abort_watch(session_dir: Path, *, slot: ChildSlot | None = None) -> Iterator[None]:
    """会議後処理の間、利用者の中断要求を見る（#2892）。RunLog が無い文脈（テスト等）では見ない。"""
    runlog = current_runlog()
    if runlog is None:
        yield
        return
    with HostAbortWatch(runlog, session_dir, slot=slot) as watch:
        watch.bind_loop(asyncio.get_running_loop())
        yield


async def _run_post_meeting_confined(
    config: ListenSessionConfig,
    *,
    broadcast: "ShepherdBroadcast | None",
    transcript,
    backend_name: str = "claude",
    interactive: bool = True,
    wire_out: "TextIO | None" = None,
    post_marker: Path | None = None,
) -> None:
    """会議後の post-meeting を **confined プロセス**で実行する、全入口共通の host 側の処理
    （#1438 / #3352 / #3368）。

    入口は会議直後（listen / join）、作り直し・取り込み。開始の通知・ステップ選択・
    失敗の伝え方・中断・Slack 投稿をここ 1 箇所が持つので、入口によって結末の伝わり方がずれない。

    議事録生成（``shepherd post-meeting-minutes``）を ``confinement.run_confined`` へ出し、host は
    生成結果（sidecar 経由の議事録パス + 要約）を読んで Slack へ egress する。議事録生成 LLM は project に
    閉じ込められ、#869 クラスの「兄弟クライアントを読める」経路が無い。

    confined 子は同期 one-shot なので 2 回目 SIGINT による cancel は持たない（1 回目の SIGINT で listen を
    抜けたあと post-meeting は完走させる）。
    """
    steps = await _begin_post_meeting(
        transcript,
        interactive=interactive,
        slack_enabled=config.slack_enabled,
        wire_out=wire_out,
        session_dir=config.abs_dir / SESSIONS_DIR / config.session_ts,
        broadcast=broadcast,
    )
    if steps is None:
        return
    session_dir = config.abs_dir / SESSIONS_DIR / config.session_ts
    # 利用者の中断要求（#2892）を別 thread で見る。子（議事録・図解）を止める受け口もここで用意する。
    with child_slot() as slot, _abort_watch(session_dir, slot=slot):
        console.print(f"[cyan]{_STEP_MARKER} {_STEP_LABELS['minutes']}[/]")

        with console.status("[yellow]post-meeting: 議事録を生成中...[/]"):
            rc, result = await generate_minutes_confined(
                config.abs_dir,
                session_ts=config.session_ts,
                agent=config.agent,
                backend_name=backend_name,
                progress=post_meeting_progress(wire_out, post_marker),
            )
        # 議事録が無い結末は **rc に関わらず失敗**（#1700）。以前は rc==0 なら
        # ``PostMeetingCompleted(minutes_path=None)`` を捏造しており、機械可読な最終 outcome が
        # 成功へ反転していた（Slack にも「会議後処理完了」が出た）。
        failed = rc != 0 or result.minutes_path is None
        usage.record(
            config.abs_dir, "shepherd", "result", artifact="minutes", outcome="failed" if failed else "completed"
        )
        if rc != 0 or result.minutes_path is None:
            message = confined_failure_message(config.abs_dir, session_ts=config.session_ts, rc=rc, result=result)
            _render_and_emit(ev.PostMeetingFailed(message), wire_out)
            _mark_post_meeting_failed(message)
            return

        # PDF 化（LLM を使わない純変換）は **親が回す**（#2042 意思決定 B）。檻から親へ返せるのは
        # exit code と sidecar だけで event は返せないため、子の中で回すと失敗が console / wire に
        # 出ない（RunLog にしか残らない）。実装は domain の ``run_pdf_step`` 1 箇所のままで、
        # ここは返った event を console と wire の 2 面へ流すだけ。
        for pdf_event in run_pdf_step(steps, result.minutes_path):
            _render_and_emit(pdf_event, wire_out)
        completed = ev.PostMeetingCompleted(text=result.summary_text, wall_ms=0, minutes_path=result.minutes_path)
        console.print(result.summary_text)
        emit_wire_event(completed, wire_out)
        await _broadcast_minutes(broadcast, result, steps, wire_out=wire_out)
        # 図解は議事録と Slack 投稿の後に回す。LLM をもう 1 回回すので数分かかり、先に回すと議事録の
        # 表示と Slack 投稿がその分遅れる。失敗しても run の結末は変えない（#2540）。
        if MEETING_DIAGRAM_STEP in steps:
            with console.status("[yellow]post-meeting: 会議の図解を作成中...[/]"):
                diagram_events = await generate_meeting_diagram_confined(
                    config.abs_dir,
                    session_ts=config.session_ts,
                    minutes_path=result.minutes_path,
                    agent=config.agent,
                    backend_name=backend_name,
                )
            for event in diagram_events:
                _render_and_emit(event, wire_out)


def confined_failure_message(abs_dir: Path, *, session_ts: str, rc: int, result: PostMeetingResult) -> str:
    """confined 議事録生成の失敗を、真因 + 復旧導線つきの 1 メッセージにする（#1700 AC-6）。

    真因は子が sidecar に残した ``error_message``（transport 断など）を優先する。sidecar が空のまま
    非 0 終了したときは**子が ``PostMeetingFailed`` を書けずに死んだ**ということなので、exit code へ
    丸めず confined 子の stderr 末尾を添える（#2078。tee の実体は
    ``services/confinement/child_stderr``）。この分岐が無かったため、ja-JP Windows の実機報告では
    親の RunLog に「exit 1」しか残らず、報告者が手動で ``regenerate-minutes`` を叩き直すまで真因
    （``_prompts/post-meeting/base.md`` の ``FileNotFoundError``）が読めなかった。

    録音と文字起こしは残っているのに「議事録なし」で終わるのが本件の losses なので、**どこに残って
    いて何を叩けば再実行できるか**を必ず添える。confined 経路は複数（会議直後・作り直し）あり、
    confined プロセスを起動できなかった場合も同じ文面にするので、導線の文面はここ 1 つに置く。
    """
    if result.error_message:
        cause = result.error_message
    else:
        cause = f"confined プロセスでの議事録生成が失敗しました（exit {rc}）。"
        if rc != 0:
            # rc == 0 で議事録が無いだけ（transcript 空・step 未選択）のときは添えない。
            # クラッシュしていないので、無関係な警告行を真因に見せてしまう。
            cause += f"\n--- confined 子の stderr（末尾）---\n{confinement.confined_stderr_tail()}"
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    transcript_path = session_dir / "transcript.txt"
    # 実在するものだけを案内する（文字起こしが確定しなかった会議には transcript.txt が無い。Issue #504）。
    remains = ""
    if transcript_path.is_file():
        remains = f"文字起こしは残っています: {transcript_path}\n"
    elif (audio_path := session_audio_path(session_dir)) is not None:
        remains = f"録音は残っています: {audio_path}\n"
    return f'{cause}\n{remains}再実行: doggies shepherd regenerate-minutes "{abs_dir}" --session-ts {session_ts}'


def _mark_post_meeting_failed(error: str) -> None:
    """走っている run（親 ``listen`` / ``join`` / ``regenerate-minutes``）を failed として確定させる（#1700 AC-3）。

    例外ではなく ``RunLog.mark_failed`` を使う（#1568 の機構）。post-meeting は課金済み turn の
    後段で、ここで raise しても救えるものが無く、TUI 破棄後の後始末だけが壊れる。
    RunLog が無い文脈では no-op。
    """
    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    if runlog is not None:
        runlog.mark_failed(POST_MEETING_FAILED_REASON, error=error)


async def _generate_minutes_in_container(
    config: ListenSessionConfig,
    *,
    abs_dir: Path,
    verbose: bool,
    transcript,
    telemetry: "ShepherdTelemetry | None" = None,
    backend_name: str = "claude",
    prepared_transcript: str | None = None,
) -> PostMeetingResult:
    """議事録生成 turn だけを回し、その結末（議事録パス + 要約 / 失敗理由）を返す compute 入口（#913 S1d）。

    confined 子の中だけで走る: ``steps={"minutes"}`` に固定して
    domain の minutes ステージ（LLM turn → ``_write_minutes_md`` で project 配下へ決定論的書き込み）を回す。
    slack は host の責務（egress = host invariant）なので候補から外す。container は
    ``/work`` mount に閉じて走るため、議事録 ``.md`` の書き込み先は project 配下に限られ #590 のホーム流出は
    構造的に不可能。Slack へは投げず、結末（host が sidecar 経由で受けて egress する）を返す。
    SIGINT cancel handler は貼らない（container/confined プロセスは同期 one-shot。停止は host 側の
    enforcement 実装（``run_confined`` が dispatch する docker/bwrap/seatbelt/windows いずれか）に委ねる）。
    transcriptと録音がともに無ければ空の結末。prepared_transcriptはhostで認識済みの入力。
    """
    if not transcript.read_all().strip() and session_audio_path(abs_dir / SESSIONS_DIR / config.session_ts) is None:
        return PostMeetingResult()

    gateway = _CliAgentGateway(
        abs_dir,
        verbose=verbose,
        telemetry=telemetry,
        backend_name=backend_name,
    )
    runtime = CliShepherdRuntime(
        config=config,
        audio_source=None,  # type: ignore[arg-type]  # post-meeting では音声不要
        system_audio=None,
        gateway=gateway,
        transcript=transcript,
    )

    post_events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
    await run_post_meeting_session(
        runtime, events=post_events, steps=frozenset({"minutes"}), prepared_transcript=prepared_transcript
    )
    return _drain_post_meeting_events(post_events, render=False)


async def _broadcast_minutes(
    broadcast: "ShepherdBroadcast | None",
    result: PostMeetingResult,
    steps: frozenset[str],
    *,
    wire_out: "TextIO | None" = None,
) -> None:
    """ "slack" ステップが選ばれていれば、生成済み議事録を ``broadcast`` driver で投稿する。

    **議事録が無いときは投稿しない**（#1700）: 議事録は Slack 投稿の前提であり、無いまま
    driver を呼ぶと「会議後処理完了」だけが流れて失敗が成功に見える。

    投稿 soft-fail は ``on_minutes`` の戻り値（失敗理由 or ``None``）で受け（#1365）、
    ``PostMeetingStepFailed("slack", reason)`` として console と wire の 2 面へ出す（#2072）。
    以前は console にだけ出しており、desktop からは post-meeting が完了に見えるのに Slack に
    何も無い状態になっていた。exit code と run の結末は変えない（soft-fail 維持）。

    議事録はあるが "slack" が選ばれなかったときは、初投稿を書き換えずスレッドに「スキップした」
    reply を残す（#2196。黙って return すると初投稿だけが「起動した」表示のまま残る）。
    """
    if broadcast is None or result.minutes_path is None:
        return
    if "slack" not in steps:
        await broadcast.on_slack_step_skipped()
        return
    console.print(f"[cyan]{_STEP_MARKER} {_STEP_LABELS['slack']}[/]")
    failure_reason = await broadcast.on_minutes(result.minutes_path, result.summary_text)
    if failure_reason is not None:
        _render_and_emit(ev.PostMeetingStepFailed("slack", failure_reason), wire_out)
