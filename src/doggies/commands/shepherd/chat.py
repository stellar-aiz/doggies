"""Private meeting-chat control command (#2005). No LLM and no egress here."""

from pathlib import Path
import json
import sys
import click
from doggies.commands import usage
from doggies.commands.shepherd.listen_ipc import request_listen_chat
from doggies.services.runlog import RunLog


def run_chat(dir: str, session_ts: str, question: str | None) -> None:
    """Read one JSON line; log acceptance/failure without private question text."""
    with RunLog(cwd=Path(dir).resolve(), dog="shepherd", run_kind="chat") as runlog:
        try:
            if question is None:
                # desktop は UTF-8 の JSON 行を渡す。標準入力の既定の文字コード（Windows は cp932）に
                # 任せると日本語が化けるので、バイト列で受けて UTF-8 として読む（#2493）。
                data = json.loads(sys.stdin.buffer.readline().decode("utf-8"))
                question = data["question"]
                if not isinstance(question, str):
                    raise ValueError("question must be text")
            request_listen_chat(dir, session_ts, question)
        except (ValueError, KeyError, TypeError) as exc:
            runlog.event_sync("info", stage="chat", action="rejected", reason="invalid_input")
            raise click.ClickException('stdin に {"question":"..."} のJSON行が必要です') from exc
        except click.ClickException as exc:
            runlog.event_sync("info", stage="chat", action="rejected", reason=exc.message)
            raise
        usage.record(runlog.cwd, "shepherd", "chat")
        runlog.event_sync("info", stage="chat", action="accepted", session_ts=session_ts)
    click.echo("質問を送信しました", err=True)
