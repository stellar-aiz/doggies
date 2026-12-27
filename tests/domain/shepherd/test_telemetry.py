"""Tests for ShepherdTelemetry — per-LLM-turn metrics aggregation for shepherd.

Mirror of tests/domain/husky/test_telemetry.py but simpler: shepherd has
no phase-level success/failure semantics, just turn-level cost/token totals
flowing into RunLog's summary.json.

## cost_usd delta conversion (#865)

Claude SDK の ``message.total_cost_usd`` は ClaudeBackend セッション内累計値。
``record_turn`` に渡す cost 値はその累計値であり、ShepherdTelemetry が
per-turn delta に変換して events.jsonl に書く。

- pre_meeting + listen は同一 persistent backend を共有 → 連続累計
- post_meeting_* は one-shot backend → ``new_session=True`` でリセット

テストはこの SDK 動作を忠実に再現するため、連続ターンには累計値を渡す。
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.domain.shepherd.telemetry import ShepherdTelemetry
from doggies.services.claude import PostMeetingMetrics
from doggies.services.runlog import RunLog


def _build(tmp_path: Path) -> tuple[ShepherdTelemetry, RunLog]:
    runlog = RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen")
    runlog.__enter__()
    t = ShepherdTelemetry(runlog=runlog)
    return t, runlog


def _finish(runlog: RunLog) -> dict:
    runlog.__exit__(None, None, None)
    return json.loads(runlog.summary_path.read_text())


def _metrics(cost: float | None = 0.0, in_tok: int = 0, out_tok: int = 0, **kw) -> PostMeetingMetrics:
    return PostMeetingMetrics(
        total_cost_usd=cost,
        input_tokens=in_tok,
        output_tokens=out_tok,
        **kw,
    )


class TestShepherdTelemetry:
    def test_flush_writes_totals_to_summary(self, tmp_path: Path) -> None:
        """3 ターン分の metrics を accumulate して summary に total_* が入ること。

        SDK 累計値シミュレーション:
        - pre_meeting: cumulative=0.02 → delta=0.02
        - listen:      cumulative=0.07 → delta=0.05
        - post_meeting (new_session=True): cumulative=0.10 → delta=0.10
        total_cost_usd = 0.02 + 0.05 + 0.10 = 0.17
        """
        t, rl = _build(tmp_path)
        t.record_turn("pre_meeting", _metrics(cost=0.02, in_tok=100, out_tok=50))
        t.record_turn("listen", _metrics(cost=0.07, in_tok=300, out_tok=80))
        t.record_turn("post_meeting", _metrics(cost=0.10, in_tok=1500, out_tok=400), new_session=True)

        t.flush(agent="shepherd", interval=30, status="completed")
        data = _finish(rl)

        assert data["total_cost_usd"] == pytest.approx(0.17)
        assert data["total_input_tokens"] == 1900
        assert data["total_output_tokens"] == 530
        assert data["turn_count"] == 3
        # flush() に渡した extra も含まれること
        assert data["agent"] == "shepherd"
        assert data["interval"] == 30
        assert data["status"] == "completed"

    def test_record_turn_writes_events_jsonl(self, tmp_path: Path) -> None:
        """各 record_turn が events.jsonl に per-turn delta の cost_usd で書かれること。

        SDK 累計値シミュレーション:
        - pre_meeting: cumulative=0.01 → event cost_usd=0.01
        - listen:      cumulative=0.03 → event cost_usd=0.02 (delta: 0.03-0.01)
        """
        t, rl = _build(tmp_path)
        t.record_turn("pre_meeting", _metrics(cost=0.01))
        t.record_turn("listen", _metrics(cost=0.03))
        t.flush(status="completed")

        lines = [json.loads(ln) for ln in rl.events_path.read_text().splitlines() if ln.strip()]
        turn_events = [e for e in lines if e["event"] == "turn_metrics"]
        assert len(turn_events) == 2
        assert turn_events[0]["stage"] == "pre_meeting"
        assert turn_events[0]["payload"]["cost_usd"] == pytest.approx(0.01)
        assert turn_events[1]["stage"] == "listen"
        assert turn_events[1]["payload"]["cost_usd"] == pytest.approx(0.02)
        rl.__exit__(None, None, None)

    def test_metrics_none_defensive(self, tmp_path: Path) -> None:
        """metrics=None でも落ちず、費用は不明として記録する。"""
        t, rl = _build(tmp_path)
        t.record_turn("listen", None)
        t.flush(status="completed")
        data = _finish(rl)

        assert data["turn_count"] == 1
        assert "total_cost_usd" not in data
        assert data["cost_unreported_turns"] == 1
        assert data["total_input_tokens"] == 0

    def test_zero_turns_flush(self, tmp_path: Path) -> None:
        """LLM call が 1 度も発生せずに interrupt されても落ちずに 0 で書き出されること。

        NOTE: RunLog.__exit__ が status を上書きするため、ここでは flush() 後の summary を
        ``__exit__`` 経由でなく直接読む。
        """
        t, rl = _build(tmp_path)
        t.flush(status="interrupted")
        data = json.loads(rl.summary_path.read_text())

        assert data["turn_count"] == 0
        assert data["total_cost_usd"] == 0
        assert data["total_input_tokens"] == 0
        assert data["status"] == "interrupted"
        rl.__exit__(None, None, None)

    def test_summary_path_under_runlog_dir(self, tmp_path: Path) -> None:
        t, rl = _build(tmp_path)
        t.flush()
        assert rl.summary_path.parent.parent == project_logs(tmp_path) / "shepherd"
        assert rl.summary_path.name == "summary.json"
        rl.__exit__(None, None, None)

    def test_cost_summary_line_formats(self, tmp_path: Path) -> None:
        t, rl = _build(tmp_path)
        t.record_turn("listen", _metrics(cost=0.123, in_tok=1500, out_tok=400, duration_api_ms=2500))
        line = t.cost_summary_line()
        assert "cost: $0.123" in line
        assert "turns: 1" in line
        assert "api: 2.5s" in line
        rl.__exit__(None, None, None)

    def test_metrics_with_magicmock_skipped(self, tmp_path: Path) -> None:
        """metrics_payload は非数値フィールドを skip する (husky と同じ挙動)。"""
        t, rl = _build(tmp_path)
        mock = MagicMock()
        # MagicMock の属性アクセスは MagicMock を返すので、isinstance check で落ちる
        t.record_turn("listen", mock)
        t.flush()
        data = _finish(rl)
        # MagicMock 由来の値は totals に積まれない
        assert "total_cost_usd" not in data
        assert data["cost_unreported_turns"] == 1
        assert data["turn_count"] == 1

    def test_unknown_cost_keeps_tokens_and_known_zero(self, tmp_path: Path) -> None:
        t, rl = _build(tmp_path)
        t.record_turn("listen", _metrics(cost=None, in_tok=12, out_tok=3))
        t.record_turn("listen", _metrics(cost=0.0, in_tok=8))
        t.flush()
        data = _finish(rl)
        turns = [
            event["payload"]
            for line in rl.events_path.read_text().splitlines()
            if (event := json.loads(line))["event"] == "turn_metrics"
        ]

        assert "cost_usd" not in turns[0]
        assert turns[0]["input_tokens"] == 12
        assert turns[1]["cost_usd"] == 0.0
        assert data["total_cost_usd"] == 0.0
        assert data["cost_unreported_turns"] == 1
        assert data["total_input_tokens"] == 20

    def test_unknown_cost_does_not_reset_cumulative(self, tmp_path: Path) -> None:
        t, rl = _build(tmp_path)
        t.record_turn("listen", _metrics(cost=0.10))
        t.record_turn("listen", _metrics(cost=None, in_tok=7))
        t.record_turn("listen", _metrics(cost=0.25))
        t.flush()
        data = _finish(rl)
        turns = [
            event["payload"]
            for line in rl.events_path.read_text().splitlines()
            if (event := json.loads(line))["event"] == "turn_metrics"
        ]

        assert turns[0]["cost_usd"] == pytest.approx(0.10)
        assert "cost_usd" not in turns[1]
        assert turns[2]["cost_usd"] == pytest.approx(0.15)
        assert data["total_cost_usd"] == pytest.approx(0.25)
        assert data["cost_unreported_turns"] == 1


class TestCostDelta:
    """#865: SDK cumulative cost_usd を per-turn delta に変換する挙動を検証するテスト群。"""

    def test_delta_across_persistent_backend_turns(self, tmp_path: Path) -> None:
        """pre_meeting + listen (同一 backend) の連続ターンで正しくデルタが計算されること。

        SDK 累計値シミュレーション (pre_meeting → listen × 3):
        cumulative: 0.100 → 0.130 → 0.160 → 0.200
        expected deltas: 0.100, 0.030, 0.030, 0.040
        """
        t, rl = _build(tmp_path)
        t.record_turn("pre_meeting", _metrics(cost=0.100))
        t.record_turn("listen", _metrics(cost=0.130))
        t.record_turn("listen", _metrics(cost=0.160))
        t.record_turn("listen", _metrics(cost=0.200))
        t.flush(status="completed")

        lines = [json.loads(ln) for ln in rl.events_path.read_text().splitlines() if ln.strip()]
        turn_events = [e for e in lines if e["event"] == "turn_metrics"]
        costs = [e["payload"]["cost_usd"] for e in turn_events]
        assert costs[0] == pytest.approx(0.100)
        assert costs[1] == pytest.approx(0.030)
        assert costs[2] == pytest.approx(0.030)
        assert costs[3] == pytest.approx(0.040)

        data = json.loads(rl.summary_path.read_text())
        assert data["total_cost_usd"] == pytest.approx(0.200)
        rl.__exit__(None, None, None)

    def test_new_session_resets_prev_cumulative(self, tmp_path: Path) -> None:
        """new_session=True で _prev_cumulative がリセットされ、one-shot backend の cost が正確に記録される。

        シミュレーション:
        - pre_meeting + listen (persistent): cumulative 0.750 → 0.800
        - post_meeting_minutes (one-shot, new_session=True): cumulative 0.141 → delta=0.141
        """
        t, rl = _build(tmp_path)
        t.record_turn("pre_meeting", _metrics(cost=0.750))
        t.record_turn("listen", _metrics(cost=0.800))
        t.record_turn("post_meeting_minutes", _metrics(cost=0.141), new_session=True)
        t.flush(status="completed")

        lines = [json.loads(ln) for ln in rl.events_path.read_text().splitlines() if ln.strip()]
        turn_events = [e for e in lines if e["event"] == "turn_metrics"]
        costs = {e["stage"]: e["payload"]["cost_usd"] for e in turn_events}

        assert costs["pre_meeting"] == pytest.approx(0.750)
        assert costs["listen"] == pytest.approx(0.050)  # 0.800 - 0.750
        assert costs["post_meeting_minutes"] == pytest.approx(0.141)  # reset → 0.141 - 0.0

        data = json.loads(rl.summary_path.read_text())
        assert data["total_cost_usd"] == pytest.approx(0.750 + 0.050 + 0.141)
        rl.__exit__(None, None, None)

    def test_stage_cost_usd_in_summary(self, tmp_path: Path) -> None:
        """_summary に stage_cost_usd dict が含まれ、ステージ別コストが正確に集計されること。"""
        t, rl = _build(tmp_path)
        # 3 listen turns (cumulative: 0.100 → 0.130 → 0.180)
        t.record_turn("pre_meeting", _metrics(cost=0.050))
        t.record_turn("listen", _metrics(cost=0.100))
        t.record_turn("listen", _metrics(cost=0.130))
        t.record_turn("listen", _metrics(cost=0.180))
        t.record_turn("post_meeting_minutes", _metrics(cost=0.090), new_session=True)
        t.flush(status="completed")

        data = json.loads(rl.summary_path.read_text())
        stage_cost = data.get("stage_cost_usd", {})

        # pre_meeting: 0.050
        assert stage_cost["pre_meeting"] == pytest.approx(0.050)
        # listen: (0.100-0.050) + (0.130-0.100) + (0.180-0.130) = 0.050+0.030+0.050 = 0.130
        assert stage_cost["listen"] == pytest.approx(0.130)
        # post_meeting_minutes: new_session → 0.090
        assert stage_cost["post_meeting_minutes"] == pytest.approx(0.090)
        rl.__exit__(None, None, None)

    def test_stage_cost_usd_absent_when_no_cost(self, tmp_path: Path) -> None:
        """cost が 0 のみのターンでは stage_cost_usd キーが summary に含まれないこと。"""
        t, rl = _build(tmp_path)
        t.record_turn("listen", _metrics(cost=0.0))
        t.flush(status="completed")

        data = json.loads(rl.summary_path.read_text())
        assert "stage_cost_usd" not in data
        rl.__exit__(None, None, None)

    def test_no_overcounting_without_new_session(self, tmp_path: Path) -> None:
        """旧バグ再発防止: new_session なしで連続ターンを渡しても累計合計の2重計算が起きないこと。

        旧実装は events.jsonl に累計値を書き、_summary でそれを全部足したため
        実コストの数十倍が total_cost_usd になっていた (#865)。
        """
        t, rl = _build(tmp_path)
        # 10 ターン、累計が 0.100 ずつ増加 → 実コスト = 1.000、旧実装では 5.500
        for i in range(1, 11):
            t.record_turn("listen", _metrics(cost=round(i * 0.100, 3)))
        t.flush(status="completed")

        data = json.loads(rl.summary_path.read_text())
        assert data["total_cost_usd"] == pytest.approx(1.000)
        rl.__exit__(None, None, None)

    def test_missing_new_session_causes_undercounting(self, tmp_path: Path) -> None:
        """new_session=True の渡し忘れがなぜ必須かを示すドキュメントテスト。

        one-shot backend は独立したセッションを開くため SDK の cumulative は 0 から始まる。
        new_session=True なしだと _prev_cumulative が前セッションの値のまま残り、
        delta = new_cumulative - stale_prev が過少（または負）になる。

        このテストを壊すことで「new_session=True を外したら何が起きるか」が分かる。
        """
        t, rl = _build(tmp_path)
        # persistent backend: listen の累計が 0.800 に達した状態
        t.record_turn("listen", _metrics(cost=0.800))
        # one-shot backend だが new_session=True を忘れた場合のシミュレーション
        # SDK は新セッションで 0.141 を返すが _prev_cumulative=0.800 のまま
        # delta = 0.141 - 0.800 = -0.659 → total = 0.800 + (-0.659) = 0.141
        t.record_turn("post_meeting_minutes", _metrics(cost=0.141))  # new_session=True なし

        t.flush(status="completed")
        data = json.loads(rl.summary_path.read_text())

        # 正しい合計は 0.800 + 0.141 = 0.941 だが、忘れると 0.141 になる
        assert data["total_cost_usd"] != pytest.approx(0.800 + 0.141)
        assert data["total_cost_usd"] == pytest.approx(0.141)  # 過少計上の確認
        rl.__exit__(None, None, None)
