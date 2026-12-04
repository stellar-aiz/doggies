"""spine 境界イベント（#1909 ②③④）の契約。

listen の pre / in / post spine の境界を wire・RunLog から機械判定できるようにする観測層。
挙動を変えない追加なので、テストは「イベントが正しい形で各層を通過するか」に集中する。
"""

from __future__ import annotations

import io
import json
from unittest.mock import patch

from doggies.commands import doctor_env
from doggies.commands.shepherd.event_handlers import emit_wire_event
from doggies.commands.shepherd.listen_ipc import event_from_json_line, event_to_json_line
from doggies.domain.shepherd.events import BotJoining, SpineFailed, SpineSkipped, SpineStarted
from doggies.services import build_identity


class TestWireMapping:
    """domain event → wire envelope の変換。検証スクリプトが assert する形そのもの。"""

    @staticmethod
    def _wire(event) -> dict:
        out = io.StringIO()
        emit_wire_event(event, out)
        return json.loads(out.getvalue())

    def test_spine_started(self):
        """`spine_started` envelope に spine 名が載る。 # [LOGIC]"""
        record = self._wire(SpineStarted(spine="pre_meeting"))
        assert record["event"] == "spine_started"
        assert record["payload"]["spine"] == "pre_meeting"

    def test_spine_skipped_carries_reason(self):
        """skip は理由付き —「静かな沈黙」と「壊れた沈黙」を分ける本体。 # [LOGIC]"""
        record = self._wire(SpineSkipped(spine="advice", reason="quiet"))
        assert record["event"] == "spine_skipped"
        assert record["payload"] == {"spine": "advice", "reason": "quiet"}

    def test_spine_failed_is_warning_level(self):
        """spine の死は warning（セッション自体は継続しうるので error にしない）。 # [LOGIC]"""
        record = self._wire(SpineFailed(spine="advice", error="boom"))
        assert record["event"] == "spine_failed"
        assert record["level"] == "warning"
        assert record["payload"]["error"] == "boom"

    def test_bot_joining_redacts_passcode_before_truncating(self):
        """``BotJoining`` の url は 50 文字切り詰めの前に passcode を redact する

        （desktop の ``--json`` wire に生の passcode を出さない #2237 AC-4）。 # [LOGIC] AC-4
        """
        record = self._wire(BotJoining(url="https://teams.microsoft.com/meet/123?p=TESTPASSCODE"))
        assert record["event"] == "info"
        assert "TESTPASSCODE" not in record["payload"]["message"]
        assert "p=<redacted>" in record["payload"]["message"]

    def test_bot_joining_tui_also_redacts_before_truncation(self):
        """TUI ハンドラも 50 文字切り詰めの前に passcode を redact する。 # [LOGIC] AC-5

        wire だけ伏せて TUI に出すと、同じ画面の 2 行で passcode が出たり出なかったりする。
        """
        from doggies.commands.shepherd.event_handlers import _HANDLERS

        lines: list[str] = []

        class _FakeTui:
            def append_status(self, text: str, **_kw) -> None:
                lines.append(text)

        _HANDLERS[BotJoining](BotJoining(url="https://teams.microsoft.com/meet/123?p=TESTPASSCODE"), _FakeTui())
        assert lines, "TUI ハンドラが 1 行出す"
        assert "TESTPASSCODE" not in lines[0]
        assert "<redacted>" in lines[0]


class TestIpcRoundTrip:
    """worker→host の worker-events.jsonl seam を通ること。

    broker 経路では pre-meeting / chat spine は confined worker の中で走る。ここを通れないと
    「in-process では見えるのに broker では無言」という経路依存の観測欠落になる
    （AdviceFailed が #1438 で通った穴と同型）。
    """

    def test_spine_started_survives(self):
        """SpineStarted が serialize → deserialize で同値に戻る。 # [LOGIC]"""
        line = event_to_json_line(SpineStarted(spine="chat"))
        assert line is not None
        restored = event_from_json_line(line)
        assert isinstance(restored, SpineStarted)
        assert restored.spine == "chat"

    def test_spine_failed_survives(self):
        """SpineFailed（error 本文つき）が往復する。 # [LOGIC]"""
        line = event_to_json_line(SpineFailed(spine="advice", error="日本語のエラー"))
        assert line is not None
        restored = event_from_json_line(line)
        assert isinstance(restored, SpineFailed)
        assert restored.error == "日本語のエラー"

    def test_spine_skipped_is_host_only(self):
        """SpineSkipped は host が emit する（worker からは流れない）ので IPC 対象外。 # [LOGIC]

        skip の判断（--quiet の解釈）は host 層にしか無い。worker が skip を主張する経路を
        作らないことで、「誰が何を決めたか」の責務を 1 箇所に保つ。
        """
        assert event_to_json_line(SpineSkipped(spine="advice", reason="quiet")) is None


class TestEnvSnapshot:
    """RunLog へ埋める snapshot()（④）の速度契約。"""

    def test_never_spawns_a_subprocess_except_the_bounded_build_git_exception(self):
        """snapshot 自身は subprocess を起こさない。唯一の例外は ``build.git``（#2232）。 # [LOGIC]

        全 run の開始時に毎回呼ばれるため、ここに claude --version のような probe が
        紛れ込むと listen の起動が数秒遅くなる。``doctor_env.py`` からの直接呼び出しは
        禁止して回帰を塞ぐ。唯一の意図的な例外（editable install 限定・timeout 付き・
        高々 1 回の git 呼び出し、``services/build_identity.probe_build()``）は、
        ``doctor_env`` の subprocess とは別の namespace に閉じ込められていることも合わせて
        固定する（さもないと本テストの patch 対象が変わっただけで気付かず通ってしまう）。
        """
        build_identity.probe_build.cache_clear()
        with (
            patch.object(
                doctor_env.subprocess, "run", side_effect=AssertionError("snapshot must not spawn processes directly")
            ),
            patch.object(build_identity.subprocess, "run", wraps=build_identity.subprocess.run) as git_run,
        ):
            snap = doctor_env.snapshot()
        assert "confinement" in snap
        assert "wire_encoding_ok" in snap
        assert git_run.call_count <= 1

    def test_sections_survive_individual_failure(self):
        """1 セクションの例外が snapshot 全体を巻き添えにしない。 # [LOGIC]"""
        with patch.object(doctor_env, "_probe_systap", side_effect=RuntimeError("boom")):
            snap = doctor_env.snapshot()
        assert snap["systap"] == {"error": "RuntimeError: boom"}
        assert snap["confinement"].get("active")

    def test_json_serializable(self):
        """events.jsonl に 1 行で書ける（ensure_ascii=False で往復可能）。 # [LOGIC]"""
        snap = doctor_env.snapshot()
        line = json.dumps(snap, ensure_ascii=False, default=str)
        assert json.loads(line)
