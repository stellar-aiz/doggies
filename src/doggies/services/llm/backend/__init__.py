"""Concrete ``StageBackend`` implementations.

Currently ships ``claude.py`` (wraps ``claude-agent-sdk``). Additional
backends drop in as sibling modules.

Each backend module exports its concrete ``StageBackend`` class and a
``SUPPORTED_POLICIES`` tuple. ``services/llm/factory.resolve`` reads the
tuple to validate ``StageSpec.permission_policy`` before constructing the
backend. The tuple is per-backend rather than centralised because every
new backend has its own approximation story (e.g. regex-based hook vs.
OS-level sandbox).
"""

from __future__ import annotations

from typing import Literal


REASON_PROVIDER_ERROR = "provider_error"
REASON_TRANSPORT_DISCONNECTED = "transport_disconnected"
REASON_CONNECT_FAILED = "connect_failed"
REASON_RUNTIME_UNSUPPORTED = "runtime_unsupported"
REASON_INVALID_LIFECYCLE = "invalid_lifecycle"
REASON_SHUTDOWN_UNVERIFIED = "shutdown_unverified"
REASON_UNEXPECTED_INTERRUPT = "unexpected_interrupt"
REASON_CLI_VERSION_UNSUPPORTED = "cli_version_unsupported"
REASON_STREAM_INVALID = "stream_invalid"
#: 見えていた道具が、渡した物と違った（``StageSpec.requires_exact_tools``。#177）。
REASON_UNEXPECTED_TOOLS = "unexpected_tools"
REASON_AUTH_REQUIRED = "auth_required"
REASON_BUDGET_EXHAUSTED = "budget_exhausted"
REASON_PROVIDER_SPEND_LIMIT = "provider_spend_limit"
#: provider の一時的な混雑（HTTP 429）で、provider 自身の再試行も尽きた。待てば通りうる（#32）。
REASON_PROVIDER_RATE_LIMITED = "provider_rate_limited"
REASON_RESUME_STATE_MISSING = "resume_state_missing"
REASON_SLEEP_INTERRUPTED = "sleep_interrupted"
REASON_CONNECTION_INTERRUPTED = "connection_interrupted"
BACKEND_FAILURE_REASONS = frozenset(
    (
        REASON_PROVIDER_ERROR,
        REASON_PROVIDER_RATE_LIMITED,
        REASON_TRANSPORT_DISCONNECTED,
        REASON_CONNECT_FAILED,
        REASON_RUNTIME_UNSUPPORTED,
        REASON_INVALID_LIFECYCLE,
        REASON_SHUTDOWN_UNVERIFIED,
        REASON_UNEXPECTED_INTERRUPT,
        REASON_CLI_VERSION_UNSUPPORTED,
        REASON_STREAM_INVALID,
        REASON_UNEXPECTED_TOOLS,
    )
)
BACKEND_REASONS = BACKEND_FAILURE_REASONS | {
    REASON_AUTH_REQUIRED,
    REASON_BUDGET_EXHAUSTED,
    REASON_PROVIDER_SPEND_LIMIT,
    REASON_RESUME_STATE_MISSING,
    REASON_SLEEP_INTERRUPTED,
    REASON_CONNECTION_INTERRUPTED,
}


class EntrySkillGate:
    """stage の ``entry_skill`` を、新しい会話の最初の依頼にだけ provider の記法で添える門（規則 8。#2770）。

    backend ごとに違うのは記法の 1 文字（``sigil``）だけ。再開した会話では ``mark_resumed()`` で閉じる。
    ``apply()`` は最初の 1 回だけ依頼の先頭に ``<sigil><skill>`` の行を足し、空行で本来の依頼と分ける。
    依頼の残りは変えない（両 backend で同じ文字列が続く）。
    """

    def __init__(self, skill: str | None, sigil: str) -> None:
        self._pending = skill
        self._sigil = sigil

    def mark_resumed(self) -> None:
        self._pending = None

    def apply(self, prompt: str) -> tuple[str, tuple[str, str] | None]:
        """``(依頼, (skill, 記法))``。足さなかったら ``(依頼, None)``。"""
        skill, self._pending = self._pending, None
        if skill is None:
            return prompt, None
        notation = f"{self._sigil}{skill}"
        return f"{notation}\n\n{prompt}", (skill, notation)


class BackendFailure(RuntimeError):
    """A classified failure whose original exception remains chained by the adapter.

    ``facts`` は backend が観測できた原因の手がかり（provider の分類名・HTTP ステータスなど）。``backend_failure`` の
    行にそのまま書く（#32）。
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        phase: str,
        original_type: str | None = None,
        facts: dict[str, object] | None = None,
    ) -> None:
        if reason not in BACKEND_FAILURE_REASONS:
            raise ValueError(f"invalid backend failure reason: {reason}")
        super().__init__(message)
        self.reason = reason
        self.phase = phase
        self.original_type = original_type
        self.facts = dict(facts or {})


class TurnTransportError(RuntimeError):
    """``turn()`` が provider へ届く前 / 応答の途中で切れた（**再試行に意味がある**）失敗。#1700。

    「モデルが答えなかった」ではなく「線が切れた」ことを示すマーカーで、呼び出し側（犬の
    adapter）が retry 対象かどうかを **例外の型で** 判定できるようにするために置く。文字列
    照合で判定させると、backend ごとに違う表層メッセージの知識が犬側へ漏れる。

    ここ（backend package）に置くのは ``factory.IncompatibleBackendError`` と同じ理由で、
    **backend 非依存の語彙**だからである。犬の adapter が retry のために
    ``backend/codex.py`` を直接 import すると、犬が特定 provider に結合してしまう。

    分類の実装は各 backend の責務（現状 ``codex.py`` の ``_augment_turn_error`` のみ）。
    再試行しても無駄な失敗（認証・model 非互換など）はこの型にしないこと
    （CLI がエラー応答で turn を終えた場合は ``TurnErrorResult``）。
    """

    reason = REASON_TRANSPORT_DISCONNECTED


class TurnErrorResult(RuntimeError):
    """provider CLI が **エラー応答で turn を終えた**（再試行しても無駄な）失敗。#1883。

    Claude CLI は未ログイン等の失敗を例外ではなく ``is_error=True`` の result（本文は
    ``Not logged in · Please run /login`` のような文言）として返す。これを応答本文として
    呼び出し側へ渡すと「モデルが H1 の無い応答を返した」と誤判定され、真因が消える。
    backend はこの型で送出し、呼び出し側（犬の adapter / domain）は通常の失敗として
    そのまま表示する。``TurnTransportError`` とは逆に **retry 対象にしないこと**。
    """

    reason = REASON_PROVIDER_ERROR


class TurnAuthenticationRequired(TurnErrorResult):
    """The provider session needs user login; retrying the same turn will not help."""

    reason = REASON_AUTH_REQUIRED


class TurnBudgetExhausted(TurnErrorResult):
    """Doggies が stage に設定した local execution limit で停止した。

    ``partial_text`` は止まるまでに書かれた本人（root agent）の答え。子 agent の発言は含めない（#2707）。
    """

    reason = REASON_BUDGET_EXHAUSTED

    def __init__(self, message: str, *, limit_name: str, raw_message: str, partial_text: str = "") -> None:
        super().__init__(message)
        self.limit_name = limit_name
        self.raw_message = raw_message
        self.partial_text = partial_text


class ProviderSpendLimit(TurnErrorResult):
    """Provider / organization 側の利用上限で停止した。"""

    reason = REASON_PROVIDER_SPEND_LIMIT

    def __init__(self, message: str, *, raw_message: str) -> None:
        super().__init__(message)
        self.raw_message = raw_message


class ResumeStateMissing(TurnErrorResult):
    """``--resume`` 先の会話記録（provider CLI 側の transcript）が無く、会話を続けられない。#2610。

    doggies 側は再開できると記録していても、CLI 側の状態が消えている（置き場の削除・PC 移行等）と
    resume は必ず失敗する。自動で文脈を立て直さず、新しい会話を始めるよう利用者へ案内する。
    """

    reason = REASON_RESUME_STATE_MISSING

    def __init__(self, *, session_id: str) -> None:
        super().__init__("前回の会話記録が見つからないため、この会話は続けられません。新しい会話を始めてください。")
        self.session_id = session_id


class TurnResponseInterrupted(RuntimeError):
    """provider の応答が途中で切れた、再開候補になり得る失敗。

    provider 固有の表層文言を backend で分類し、犬はこの型だけで recovery wire を
    組み立てる。再開の可否自体は session authority を持つ犬側が決めるため、この型は
    「再試行可能」とも「session が必ず残った」とも約束しない。
    """

    def __init__(
        self,
        message: str,
        *,
        raw_message: str,
        reason: Literal["sleep_interrupted", "connection_interrupted"],
    ) -> None:
        super().__init__(message)
        self.raw_message = raw_message
        self.reason = reason


class TurnSleepInterrupted(TurnResponseInterrupted):
    """端末スリープによる応答中断。既存の分類名を互換のため残す。#2153。"""

    def __init__(self, message: str, *, raw_message: str) -> None:
        super().__init__(message, raw_message=raw_message, reason="sleep_interrupted")
