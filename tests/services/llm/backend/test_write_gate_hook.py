"""犬固有の書き込み関門（``write_gate``）の hook 配線（#1955）。

関門の中身は犬が持つ（今はシェパードの議事録修正 ``commands/shepherd/correct.py`` だけ。
ハスキーの作業フォルダの排他は #2915 で撤去した）。ここでは backend 側の配線だけを見る:

- 既存 3 ゲートを通過した呼び出しにだけ ``write_gate`` が届く（拒否されるツールに関門の
  副作用を起こさせない）。
- ``Bash`` は自分の分岐の中で ``write_gate`` を通る（末尾に置くだけでは届かない）。
- deny の機械ラベルは既定 ``scope_locked``。``WriteDenial`` を返した gate は自分のラベルを
  名乗る（#1998）。モデルへ渡す文にはいずれも gate が返した理由が載る。
- ``write_gate`` 未指定（既存の全 stage）では挙動が変わらない。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from claude_agent_sdk import HookContext, HookInput

from doggies.domain.common.permissions import DefaultBashDenyPolicy, NoBashPolicy
from doggies.domain.common.ports import WriteDenial
from doggies.services import runlog as runlog_mod
from doggies.services.llm.backend.claude import _build_permission_hook
from tests.services.llm.backend.test_claude import _FakeRunLog

DECLARED = ("Read", "Write", "Edit", "Bash")


class _Gate:
    """呼ばれた記録を残す ``write_gate``。``deny_on`` に一致したツールだけ拒否する。"""

    def __init__(self, *, deny_on: str | None = None, reason: str = "作業中のため書けない") -> None:
        self._deny_on = deny_on
        self._reason = reason
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, tool_name: str, tool_input: dict) -> str | None:
        self.calls.append((tool_name, tool_input))
        return self._reason if tool_name == self._deny_on else None


def _hook(gate, *, policy=None):
    return _build_permission_hook(
        policy or DefaultBashDenyPolicy(),
        dog="husky",
        stage="chat",
        declared_tools=DECLARED,
        write_gate=gate,
    )


async def _call(hook, *, tool_name: str, tool_input: dict) -> dict[str, Any]:
    hook_input = cast(HookInput, {"tool_name": tool_name, "tool_input": tool_input, "tool_use_id": "t1"})
    result = await hook(hook_input, "t1", cast(HookContext, {"signal": None}))
    return cast(dict[str, Any], result)


class TestWriteGateWiring:
    @pytest.mark.asyncio
    async def test_write_reaches_the_gate(self):
        gate = _Gate()
        await _call(_hook(gate), tool_name="Write", tool_input={"file_path": "3_Work/T/v1/plan.md"})

        assert gate.calls == [("Write", {"file_path": "3_Work/T/v1/plan.md"})]

    @pytest.mark.asyncio
    async def test_allowed_bash_reaches_the_gate(self):
        """Bash 分岐は早期 return するので、そこに置かないと届かない。"""
        gate = _Gate()
        await _call(_hook(gate), tool_name="Bash", tool_input={"command": "cat 3_Work/T/v1/plan.md"})

        assert gate.calls == [("Bash", {"command": "cat 3_Work/T/v1/plan.md"})]

    @pytest.mark.asyncio
    async def test_denied_bash_never_reaches_the_gate(self):
        """拒否される命令に作業フォルダを押さえさせない。"""
        gate = _Gate()
        out = await _call(_hook(gate, policy=NoBashPolicy()), tool_name="Bash", tool_input={"command": "ls"})

        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert gate.calls == []

    @pytest.mark.asyncio
    async def test_tool_outside_stage_scope_never_reaches_the_gate(self):
        gate = _Gate()
        out = await _call(_hook(gate), tool_name="WebFetch", tool_input={"url": "https://example.com"})

        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("tool_not_in_stage_scope")
        assert gate.calls == []

    @pytest.mark.asyncio
    async def test_path_gate_rejection_never_reaches_the_gate(self, tmp_path):
        gate = _Gate()
        hook = _build_permission_hook(
            DefaultBashDenyPolicy(),
            dog="husky",
            stage="chat",
            declared_tools=DECLARED,
            tool_gate_roots=((tmp_path,), (tmp_path,)),
            cwd=str(tmp_path),
            write_gate=gate,
        )
        out = await _call(hook, tool_name="Write", tool_input={"file_path": "../elsewhere/x.md"})

        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("path_outside_project")
        assert gate.calls == []


class TestWriteGateDenial:
    @pytest.mark.asyncio
    async def test_denied_write_carries_the_reason_and_label(self, monkeypatch):
        """AC-6: 機械ラベルは ``scope_locked``、モデル向けの文には gate の理由が載る。"""
        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        gate = _Gate(deny_on="Write", reason="`3_Work/T/v1` は別のターンが作業中")

        out = await _call(_hook(gate), tool_name="Write", tool_input={"file_path": "3_Work/T/v1/plan.md"})

        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        message = out["hookSpecificOutput"]["permissionDecisionReason"]
        assert message.startswith("scope_locked: ")
        assert "`3_Work/T/v1` は別のターンが作業中" in message

        recorded = [e for e in fake.events if e["name"] == "permission_decision"]
        assert len(recorded) == 1
        assert recorded[0]["decision"] == "deny"
        assert recorded[0]["reason"] == "scope_locked"
        assert recorded[0]["tool"] == "Write"

    @pytest.mark.asyncio
    async def test_denied_bash_is_recorded_as_scope_locked(self, monkeypatch):
        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        gate = _Gate(deny_on="Bash")

        out = await _call(_hook(gate), tool_name="Bash", tool_input={"command": "python 3_Work/T/v1/a.py"})

        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        recorded = [e for e in fake.events if e["name"] == "permission_decision"]
        assert [e["reason"] for e in recorded] == ["scope_locked"]

    @pytest.mark.asyncio
    async def test_write_denial_names_its_own_machine_label(self, monkeypatch):
        """#1998: ``WriteDenial`` を返す gate は ``scope_locked`` に丸められない。

        deny の理由をすべて ``scope_locked`` に丸めると、排他待ち（#1955）と「対象外の
        ファイルを書こうとした」（#1998）が RunLog 上で区別できなくなる。
        """
        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)

        class _TargetGate:
            def __call__(self, tool_name: str, tool_input: dict) -> WriteDenial | None:
                if tool_name != "Write":
                    return None
                return WriteDenial("path_outside_minutes_target", "`他の議事録.md` は編集対象ではない")

        out = await _call(_hook(_TargetGate()), tool_name="Write", tool_input={"file_path": "1_Communication/x.md"})

        message = out["hookSpecificOutput"]["permissionDecisionReason"]
        assert message.startswith("path_outside_minutes_target: ")
        assert "`他の議事録.md` は編集対象ではない" in message
        recorded = [e for e in fake.events if e["name"] == "permission_decision"]
        assert [e["reason"] for e in recorded] == ["path_outside_minutes_target"]

    @pytest.mark.asyncio
    async def test_allowed_write_passes_through(self):
        """AC-7 相当: gate が通せば従来どおり pass-through（hookSpecificOutput 無し）。"""
        out = await _call(_hook(_Gate()), tool_name="Write", tool_input={"file_path": "3_Work/T/v2/plan.md"})

        assert "hookSpecificOutput" not in out


class TestWithoutWriteGate:
    """AC-10: ``write_gate`` を渡さない既存 stage の挙動は変わらない。"""

    @pytest.mark.asyncio
    async def test_write_still_passes_through(self):
        hook = _build_permission_hook(DefaultBashDenyPolicy(), dog="shepherd", stage="listen", declared_tools=DECLARED)
        out = await _call(hook, tool_name="Write", tool_input={"file_path": "3_Work/T/v1/plan.md"})

        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_bash_still_gets_its_policy_decision(self):
        hook = _build_permission_hook(DefaultBashDenyPolicy(), dog="shepherd", stage="listen", declared_tools=DECLARED)
        out = await _call(hook, tool_name="Bash", tool_input={"command": "cat 0_KeyContext/charter.md"})

        assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
