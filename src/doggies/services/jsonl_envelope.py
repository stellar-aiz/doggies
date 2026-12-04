"""犬に依存しない CLI（project / settings / plugin など）の ``--json`` の 1 行の形（#2330）。

``{ts, level, stage, event, payload}`` の組み立てを共有の 1 か所に置く。キーの集合と順序は
desktop の消費側（Rust / TS）が前提にしているので変えない。書き込み（UTF-8 固定）は
``commands/jsonl_wire.write_utf8_line`` の役割で、ここは dict を作るだけ。

犬ごとの ``commands/{dog}/event_handlers.py`` の envelope は犬をまたぐ import になるので使わない。
本体の RunLog（``services/runlog``）は redact と record_scope を挟む別の関心なので、ここには含めない。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any


def envelope(event: str, payload: dict[str, Any], *, level: str = "info", stage: str | None = None) -> dict[str, Any]:
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": level,
        "stage": stage,
        "event": event,
        "payload": payload,
    }
