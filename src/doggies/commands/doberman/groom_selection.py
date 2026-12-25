"""``doberman groom --only-stdin`` が受け取る選択 ID の読み取り（#281）。規則と診断の説明は ``groom`` にある。"""

from __future__ import annotations

import json
import sys

import click

from doggies.services.runlog import RunLog

_STAGE = "groom"


def read_selection(only: tuple[str, ...], log: RunLog) -> tuple[str, ...]:
    """標準入力は改行で区切る。空選択を候補の調査へ渡さない。"""
    count = len(only)
    argv_chars = len(" ".join(sys.argv[1:]))
    try:
        if only:
            raise click.UsageError("--only と --only-stdin は併用できません。")
        line = sys.stdin.buffer.readline()
        if not line.endswith(b"\n"):
            raise click.UsageError("--only-stdin には改行で終わる JSON 1 行が必要です。")
        ids = json.loads(line.decode("utf-8"))
        if isinstance(ids, list):
            count = len(ids)
            if ids and all(isinstance(item, str) and item for item in ids):
                log.event_sync("groom_selection_read", stage=_STAGE, selected_count=count, argv_chars=argv_chars)
                return tuple(ids)
        raise click.UsageError("--only-stdin には空でない文字列だけを含む空でない配列が必要です。")
    except (ValueError, RecursionError):
        message = "--only-stdin の UTF-8 JSON を読めません。"
        err = None
    except (click.UsageError, OSError) as exc:
        message = exc.message if isinstance(exc, click.UsageError) else "--only-stdin を読み取れません。"
        err = exc
    log.event_sync(
        "groom_refused",
        stage=_STAGE,
        level="error",
        reason="selection_input_invalid",
        selected_count=count,
        argv_chars=argv_chars,
        failure_stage="input",
        errno=getattr(err, "errno", None),
        winerror=getattr(err, "winerror", None),
    )
    log.mark_failed("selection_input_invalid")
    raise click.UsageError(message)
