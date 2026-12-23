"""犬タブ反復試験のログ照合と集計。失敗した試行は集計しない。"""

import json
from math import ceil
from pathlib import Path
from statistics import median

CYCLE = ("work", "meeting", "plan", "work", "plan", "meeting", "work")
DIRECTIONS = list(zip(CYCLE[:-1], CYCLE[1:], strict=True))
WARMUP = 12
BLOCK = 36
BLOCKS = 8


def read_tabs(folder: Path, pid: int) -> list[dict]:
    # ローテーション済みファイル名は時刻順。書き込み中の本体は常に最後。
    paths = sorted(folder.glob("doggies-desktop_*.log"))
    paths.append(folder / "doggies-desktop.log")
    rows = []
    for path in paths:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if '"agent_tab"' not in line or "desktop_lifecycle " not in line:
                    continue
                event = json.loads(line.split("desktop_lifecycle ", 1)[1])
                if event["pid"] == pid and event["event"] == "agent_tab":
                    rows.append({k: event[k] for k in ("instance", "from", "to", "duration_ms")})
    return rows


def validate(rows: list[dict], count: int) -> None:
    if len(rows) != count:
        raise ValueError(f"expected {count} records, got {len(rows)}")
    for i, row in enumerate(rows):
        if (
            row["instance"] != rows[0]["instance"]
            or (row["from"], row["to"]) != DIRECTIONS[i % len(DIRECTIONS)]
            or type(row["duration_ms"]) is not int
            or row["duration_ms"] < 0
        ):
            raise ValueError(f"invalid operation {i + 1}")


def summarize(rows: list[dict], samples: list[dict]) -> dict:
    validate(rows, BLOCK * BLOCKS)
    if len(samples) != BLOCKS + 1:
        raise ValueError("missing memory sample")
    times = [r["duration_ms"] for r in rows]
    first = median(times[:72])
    last = median(times[-72:])
    return {
        "median_ms": median(times),
        "p95_ms": sorted(times)[ceil(0.95 * len(times)) - 1],
        "direction_ms": {f"{a}->{b}": median(times[i :: len(DIRECTIONS)]) for i, (a, b) in enumerate(DIRECTIONS)},
        "first72_ms": first,
        "last72_ms": last,
        "ratio": last / first if first else None,
        "private_growth_bytes": samples[-1]["private_bytes"] - samples[0]["private_bytes"],
    }
