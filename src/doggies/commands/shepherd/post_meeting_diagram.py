"""会議の図解（#2540）を confined 子で作る。

host 側の ``generate_meeting_diagram_confined`` が子（``shepherd post-meeting-diagram``）を spawn し、
子の本体 ``run_post_meeting_diagram`` が議事録から図解の応答を作って sidecar で返す。検査と保存は host。
議事録の子とは別の子で、他の定義に依存しないので ``post_meeting`` から分けて置く（#2995）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

from doggies.assets import install_user_skills, resolve_project_type
from doggies.commands.shepherd.adapters import _CliAgentGateway
from doggies.commands.shepherd.broadcast import _record_runlog
from doggies.commands.shepherd.post_meeting_abort import ChildAbortWatch, watching
from doggies.commands.shepherd.stages import SHEPHERD_MEETING_DIAGRAM
from doggies.services.llm.effort import effort_cli_args
from doggies.services import confinement
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.meeting_diagram import STEP as MEETING_DIAGRAM_STEP, save_meeting_diagram
from doggies.paths import SESSIONS_DIR
from doggies.services.runlog import RunLog


def _meeting_diagram_sidecar_path(session_dir: Path) -> Path:
    """図解の子が生の応答（または失敗理由）を親へ返す sidecar（#2540）。"""
    return session_dir / ".meeting-diagram-result.json"


def _meeting_diagram_argv(session_ts: str, minutes_rel: str, backend_name: str, agent: str) -> list[str]:
    """confined ``doggies`` へ渡す ``shepherd post-meeting-diagram`` の argv（#2540）。"""
    return [
        "shepherd",
        "post-meeting-diagram",
        confinement.PROJECT_PLACEHOLDER,
        "--session-ts",
        session_ts,
        "--minutes-rel",
        minutes_rel,
        "--backend",
        backend_name,
        "--agent",
        agent,
    ]


async def generate_meeting_diagram_confined(
    abs_dir: Path,
    *,
    session_ts: str,
    minutes_path: Path,
    agent: str,
    backend_name: str,
) -> "list[ev.PostMeetingStepStarted | ev.PostMeetingStepFailed]":
    """図解の LLM を confined 子（``shepherd post-meeting-diagram``）で回し、検査・保存した結果の event を返す。

    議事録の子とは別の子にする（#2540 意思決定 D2）。議事録の子の rc と sidecar の契約（#1700）に
    図解の失敗を混ぜないため。**ここから例外を漏らさない**: 外へ出ると Windows の降格処理
    （``listen._run_listen_post_meeting``）が議事録ごとやり直してしまう。spawn の失敗も含め、
    すべて ``PostMeetingStepFailed("meeting_diagram", ...)`` の soft-fail にする。

    議事録のパスは今回の議事録の結果から渡す（session の sidecar には前回の成功パスが残りうる）。
    応答 sidecar は spawn 前に消し、今回の子が書いたものだけを読む（意思決定 D3）。
    """
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    sidecar = _meeting_diagram_sidecar_path(session_dir)
    try:
        minutes_rel = minutes_path.resolve().relative_to(abs_dir.resolve()).as_posix()
        sidecar.unlink(missing_ok=True)
        install_user_skills(SHEPHERD_MEETING_DIAGRAM.agent_id, resolve_project_type(abs_dir), backend_name=backend_name)
        rc = await asyncio.to_thread(
            confinement.run_confined,
            [*_meeting_diagram_argv(session_ts, minutes_rel, backend_name, agent), *effort_cli_args()],
            project_dir=abs_dir,
            backend_name=backend_name,
            hydrate_globs=(minutes_rel,),
        )
        payload = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
    except Exception as exc:  # noqa: BLE001 — 図解の失敗で議事録をやり直させない（docstring）
        return _meeting_diagram_failed("spawn_failed", f"{type(exc).__name__}: {exc}")
    response = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(response, str) or not response.strip():
        error = payload.get("error") if isinstance(payload, dict) else None
        if not error:
            error = f"confined プロセスでの図解生成が失敗しました（exit {rc}）"
            if rc != 0:
                error += f"\n--- confined 子の stderr（末尾）---\n{confinement.confined_stderr_tail()}"
        return _meeting_diagram_failed("generation_failed", str(error))
    return save_meeting_diagram(response, minutes_path, abs_dir)


def _meeting_diagram_failed(kind: str, error: str) -> "list[ev.PostMeetingStepStarted | ev.PostMeetingStepFailed]":
    _record_runlog("meeting_diagram_generation_failed", stage="post_meeting", level="warn", kind=kind, error=error)
    return [
        ev.PostMeetingStepStarted(MEETING_DIAGRAM_STEP),
        ev.PostMeetingStepFailed(MEETING_DIAGRAM_STEP, f"図解を作れませんでした: {error}"),
    ]


def run_post_meeting_diagram(
    project_dir: str,
    *,
    session_ts: str,
    minutes_rel: str,
    agent: str = "shepherd",
    backend_name: str = "claude",
) -> int:
    """confined 子（``shepherd post-meeting-diagram``）の本体。議事録から図解の応答を作り sidecar に書く（#2540）。

    検査と保存はしない（host が ``save_meeting_diagram`` で行う）。子が返せるのは exit code と
    sidecar だけなので、生の応答も失敗理由も sidecar に載せる。

    host で直接叩かれたときは ``reexec_confined`` で自分を檻の中へ再実行する。図解の LLM が host で
    回る入口を作らないため（#2540 意思決定 D2）。
    """
    rc = confinement.reexec_confined(
        _meeting_diagram_argv(session_ts, minutes_rel, backend_name, agent),
        project_dir=project_dir,
        backend_name=backend_name,
        hydrate_globs=(minutes_rel,),
    )
    if rc is not None:
        return rc
    abs_dir = Path(project_dir).resolve()
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    sidecar = _meeting_diagram_sidecar_path(session_dir)
    minutes_path = abs_dir / minutes_rel
    with (
        RunLog(cwd=abs_dir, dog="shepherd", run_kind="post-meeting-diagram") as runlog,
        ChildAbortWatch(runlog, session_dir, role="meeting_diagram") as watch,
    ):
        from doggies.domain.shepherd.telemetry import ShepherdTelemetry

        telemetry = ShepherdTelemetry(runlog=runlog)
        runlog.event_sync("meeting_diagram_start", stage="post-meeting", session_ts=session_ts, minutes=minutes_rel)
        try:
            minutes = minutes_path.read_text(encoding="utf-8")
            gateway = _CliAgentGateway(abs_dir, verbose=False, telemetry=telemetry, backend_name=backend_name)
            result = asyncio.run(watching(watch, gateway.meeting_diagram(minutes, minutes_path.name)))
        except Exception as exc:  # noqa: BLE001 — 失敗理由を sidecar で親へ渡すのが契約
            message = f"{type(exc).__name__}: {exc}"
            with contextlib.suppress(OSError):
                sidecar.write_text(json.dumps({"error": message}, ensure_ascii=False), encoding="utf-8")
            runlog.event_sync("meeting_diagram_generation_failed", stage="post-meeting", level="error", error=message)
            runlog.mark_failed("meeting_diagram_generation_failed", error=message)
            telemetry.flush(agent=agent, backend=backend_name, status="failed", error=message)
            return 1
        sidecar.write_text(json.dumps({"response": result.text}, ensure_ascii=False), encoding="utf-8")
        runlog.event_sync("meeting_diagram_end", stage="post-meeting", response_chars=len(result.text))
        telemetry.flush(agent=agent, backend=backend_name, status="completed")
        return 0
