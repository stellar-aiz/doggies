"""犬タブ反復試験の集計契約。"""

import json

import pytest

from scripts.desktop_tab_perf_report import DIRECTIONS, read_tabs, summarize


@pytest.fixture
def rows():
    return [{"instance": "1-9", "from": a, "to": b, "duration_ms": i} for i, (a, b) in enumerate(DIRECTIONS * 48, 1)]


def test_statistics(rows):
    samples = [{"private_bytes": 100 + i * 10} for i in range(9)]
    assert summarize(rows, samples) == {
        "median_ms": 144.5,
        "p95_ms": 274,
        "first72_ms": 36.5,
        "last72_ms": 252.5,
        "ratio": 252.5 / 36.5,
        "private_growth_bytes": 80,
        "direction_ms": {
            "work->meeting": 142,
            "meeting->plan": 143,
            "plan->work": 144,
            "work->plan": 145,
            "plan->meeting": 146,
            "meeting->work": 147,
        },
    }


def test_invalid(rows):
    for bad in (rows[:-1], rows + [rows[0]], rows[::-1], [rows[1], *rows[1:]]):
        with pytest.raises(ValueError):
            summarize(bad, [{"private_bytes": 1}] * 9)


def test_rotation(tmp_path, rows):
    def write(suffix, records):
        path = tmp_path / f"doggies-desktop{suffix}.log"
        with path.open("w", encoding="utf-8") as stream:
            for row in records:
                for pid in (1, 10):
                    print("desktop_lifecycle", json.dumps(dict(row, event="agent_tab", pid=pid)), file=stream)

    write("_2026-12-23_05-32-12", rows[:105])
    write("_2026-12-23_05-36-39", rows[105:200])
    write("", rows[200:])
    assert read_tabs(tmp_path, 1) == rows
