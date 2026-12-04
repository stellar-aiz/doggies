"""Cross-dog Protocols for the LLM backend delegate-style abstraction.

Goal: keep ``domain/{dog}/`` provider-neutral by hiding the underlying
LLM SDK (``claude_agent_sdk`` today, possibly others later) behind a small
set of Protocols that the dogs' adapter layer wires up via dependency
injection.

Mental model — Obj-C delegate:

- ``StageBackend``  ↔ ``UITableView``  (provider-specific machinery)
- ``StageContext``  ↔ ``<UITableViewDelegate>`` (the dog asks domain
  for model/prompt/policy at turn time, never knowing which backend reads it)
- ``TurnResult``    ↔ data the backend hands back after one ``.turn()`` call

Why ports.py lives in ``domain/common/`` and not ``services/llm/``:

- domain must not import services. Putting the Protocols here lets each dog's
  ``domain/{dog}/{phase}.py`` consume them without any provider concept leaking
  in.
- Concrete backend implementations live under ``services/llm/backend/`` and
  depend on these Protocols.

Capability validation happens at ``services/llm/factory.py`` startup, not via
runtime hasattr checks — the factory matches ``StageSpec`` against
``backend.supports_policies`` and friends, and raises before any expensive
work begins.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

# ``StageBackend`` が RunLog に出す合図の名前（#2727）。意味は ``StageBackend`` の docstring が正本。
EVENT_SESSION_ID = "session_id"
EVENT_PROMPT_SENT = "prompt_sent"
#: stage の ``entry_skill`` を provider の起動記法で初回の依頼に添えて渡した（#2770）。
EVENT_SKILL_INVOKED = "skill_invoked"
EVENT_RESUME_STATE_MISSING = "resume_state_missing"
EVENT_TURN_INTERRUPTED = "turn_interrupted"
EVENT_TURN_EXECUTION_STOPPED = "turn_execution_stopped"
#: provider が応答の途絶などで再試行に入った（#3103）。ターンは続いている。
EVENT_TURN_RETRYING = "turn_retrying"
EVENT_RESPONSE_STARTED = "response_started"
EVENT_RESPONSE_TEXT_DELTA = "response_text_delta"
EVENT_RESPONSE_TEXT_DONE = "response_text_done"
EVENT_RESPONSE_FINISHED = "response_finished"


# ---------------------------------------------------------------------------
# Value objects (data the dogs and backends exchange).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WriteDenial:
    """``write_gate`` が返す deny 理由（#1998）。

    ``reason`` は RunLog へ刻む機械ラベル（jq で数えられる語彙。``scope_locked`` /
    ``path_outside_minutes_target`` のような snake_case）、``detail`` はモデルへ渡す
    散文。2 つを分けるのは RunLog の消費側（``doctor`` / jq レシピ）に散文を見せない
    ためで、``_hook_decision_output`` が既に守っている分離と同じ理由である。
    """

    reason: str
    detail: str


@dataclass(frozen=True)
class TurnMetrics:
    """Provider-neutral cost / token / timing metrics for one LLM turn.

    Field names match ``services.claude.PostMeetingMetrics`` (its current
    alias) so ``ShepherdTelemetry`` and the ``display`` module keep reading
    the same attribute names.

    ``None`` means the provider did not report the value (Codex returns no
    cost / turn count / API time), so it is not recorded as zero (#2710).
    """

    duration_ms: int | None = 0
    duration_api_ms: int | None = 0
    num_turns: int | None = 0
    total_cost_usd: float | None = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


# Backward-compat alias: legacy callers that still import
# ``services.claude.PostMeetingMetrics`` resolve to ``TurnMetrics``. Keeps
# display / telemetry / event modules untouched; can be retired once those
# call sites move to the canonical name.
PostMeetingMetrics = TurnMetrics


@dataclass(frozen=True)
class ToolUse:
    """One ``tool_use`` event from the agent's perspective.

    ``tool_call_id`` is whatever the backend hands back; ``native_tool_call_id``
    keeps the provider-specific id (e.g. Claude's ``tool_use_id``) for
    forensic traceability. When a backend cannot produce a stable id,
    ``services/llm/runlog_bridge`` synthesises one as
    ``{backend}:{turn_seq}:{tool_seq}``.
    """

    tool_call_id: str
    native_tool_call_id: str | None
    name: str
    input_hint: str = ""


@dataclass(frozen=True)
class ToolResult:
    """One ``tool_result`` event paired with a ``ToolUse``."""

    tool_call_id: str
    is_error: bool
    content_preview: str = ""


@dataclass(frozen=True)
class TurnImage:
    """``ImageStageBackend.turn`` で依頼の文に続けて渡す画像 1 枚（#3560）。``data`` は ``media_type`` の形のバイト列。

    中身もバイト数も backend は RunLog に書かない（数えるのは呼び出し側）。
    """

    media_type: str  # image/jpeg・image/png など
    data: bytes


@dataclass(frozen=True)
class TurnResult:
    """Outcome of one ``StageBackend.turn(prompt)`` call.

    Shape matches the legacy ``services.claude.ListenResult`` (``session_id``
    / ``result`` / ``metrics``) so that wiring backends through this Protocol
    is a non-behavioural rename for existing callers. ``tool_uses`` /
    ``tool_results`` carry the structured activity that ``runlog_bridge``
    translates into ``events.jsonl`` rows.

    ``structured_output`` carries the JSON-schema-enforced response the
    backend populates when ``--json-schema`` is in ``extra_args`` (husky's
    reviewer / chapter-reviewer / page-editor / review-planner stages rely
    on this). Provider-neutral by design — any backend that supports
    structured output writes to this field.
    """

    text: str
    session_id: str
    resume_command: str = ""
    metrics: TurnMetrics = field(default_factory=TurnMetrics)
    tool_uses: tuple[ToolUse, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    structured_output: object | None = None
    model: str = ""
    """この turn のモデル名。SDK の確認値があればそれを優先し、無ければ要求値を使う。

    ``StageContext.model_hint()`` が ``None`` を返す stage は「モデルを指定しない」＝ backend の
    既定に委ねるため、設定値からは実際に走ったモデルが分からない。backend は観測できたモデル名を
    優先し、観測できなければ要求値を載せる。要求値を実測と取り違えないよう、RunLog に出所を記録する。
    確認値も要求値も無い場合は空文字列。"""
    stopped: bool = False
    """``StageBackend.interrupt`` で途中で止まった turn か（#2673）。``text`` は途中までの応答。"""

    @property
    def result(self) -> str:
        """Backward-compat alias for the legacy ``ListenResult.result`` name.

        Many call sites still access ``.result``; the alias resolves to
        ``.text`` so they keep working until migrated.
        """
        return self.text


# Backward-compat alias: callers still typing ``ListenResult`` resolve to
# ``TurnResult``. Retire once every adapter uses ``TurnResult`` directly.
ListenResult = TurnResult


# ---------------------------------------------------------------------------
# Delegate Protocol — backend asks the dog for per-turn context.
# ---------------------------------------------------------------------------


PermissionDecision = Literal["allow", "deny"]
EffortLevel = Literal["low", "medium", "high"]
MemoryAccess = Literal["none", "read", "write"]
_effort_hint: ContextVar[EffortLevel | None] = ContextVar("doggies_llm_effort_hint", default=None)


def set_effort_hint(effort: EffortLevel | None) -> None:
    """Set the execution-scoped effort override at the CLI boundary."""
    _effort_hint.set(effort)


def current_effort_hint() -> EffortLevel | None:
    """Return the execution-scoped effort override for a ``StageContext``."""
    return _effort_hint.get()


@runtime_checkable
class PermissionPolicy(Protocol):
    """How a stage wants Bash invocations gated.

    ``NoBashPolicy`` / ``DefaultBashDenyPolicy`` / ``ReadOnlyBashPolicy`` are
    the concrete shapes shipped in ``domain/common/permissions.py``. A backend
    advertises which policy *types* it can honour via ``supports_policies``
    (see ``services/llm/factory.resolve``); during a turn the backend asks
    ``ctx.permission_policy().evaluate_bash(command)`` for each ``Bash``
    invocation and translates the decision into its own mechanism (e.g.
    the Claude backend wires this into a ``HookMatcher`` callback).
    """

    def is_tool_allowed(self, tool: str) -> bool: ...

    def evaluate_bash(self, command: str) -> PermissionDecision: ...


@runtime_checkable
class StageContext(Protocol):
    """Delegate the backend talks to during a session.

    The dog supplies the context at ``factory.resolve()`` time. Every call
    here is read-only from the backend's perspective; the backend never
    mutates the context, and the context never knows which backend reads it.
    This is exactly the Obj-C ``<UITableViewDelegate>`` contract — the table
    view asks the delegate for ``numberOfRowsInSection`` without caring who
    implements it.

    Concrete contexts live in each dog's adapter layer (e.g.
    command-local stage contexts).

    ``memory_access`` is an optional accessor: absent means no project memory.
    The backend translates the intent into its own scoped tool transport.
    """

    def cwd(self) -> str: ...

    def model_hint(self) -> str | None: ...

    def effort_hint(self) -> EffortLevel | None:
        """Per-execution effort override, or ``None`` to use the stage default."""
        ...

    # None は「backend 既定モデルに委ねる」を意味する。各 dog の adapter は
    # models 未設定時に None を返し、backend 側 (claude は SDK 既定、codex は
    # `model_hint() or ...`) が解決する。Protocol を str に絞ると drift する (#636)。

    def system_prompt(self) -> str:
        """Persona text fed to the backend as the system prompt.

        Returns the stage .md body (YAML frontmatter stripped) verbatim — the
        backend passes it straight to the SDK. Adapters source it from
        ``StageSpec.system_prompt``; the stage .md is never read from disk at
        turn time (#467).
        """
        ...

    def allowed_tools(self) -> tuple[str, ...]: ...

    def permission_policy(self) -> PermissionPolicy: ...

    def extra_args(self) -> dict[str, str | None]:
        """Provider-specific pass-through (e.g. Claude CLI's ``debug-file``).

        Returning a dict instead of dedicated fields lets one stage opt into
        backend-specific knobs without polluting the Protocol. Each backend
        consumes only the keys it understands (Codex ignores unrecognised
        keys). Provider-neutral concerns (e.g. structured output schema)
        have their own typed accessors (see ``output_schema``).
        """
        ...

    def output_schema(self) -> dict | None:
        """JSON Schema for structured output, or ``None`` if the stage doesn't request one.

        Provider-neutral contract: each backend translates this dict into its
        own structured-output mechanism (Claude →
        ``ClaudeAgentOptions.output_format``; Codex →
        ``thread.run(output_schema=...)``). The backend reads this on every
        turn; stages that don't request structured output rely on the default
        ``None`` implementation and don't need to override.
        """
        return None

    # Optional member (#1048) — Protocol には宣言しない:
    #
    #   def mcp_servers(self) -> dict[str, object]
    #
    # Legacy optional SDK-server delegate. Existing external contexts may
    # still provide it; dog-owned tools now use neutral ``custom_tools``
    # definitions that the backend converts. Structural typing has no
    # optional member, so this one remains outside the Protocol.

    # Optional member (#2442) — 同じ理由で Protocol には宣言しない:
    #
    #   def extra_dirs(self) -> tuple[str, ...]
    #
    # cwd の外で LLM CLI が触ってよいフォルダ（利用者が承認して檻に開いた bind）。OS の檻が
    # 先に開けているので、backend はこれを CLI 自身の「cwd の外は触らない」既定を揃える
    # ためだけに使う（Claude → ``ClaudeAgentOptions.add_dirs``。codex には口が無く無視する）。
    # backend は ``getattr`` ＋ 空 default で読む。

    # Optional member (#2768) — 同じ理由で Protocol には宣言しない:
    #
    #   def injected_skill_roots(self) -> tuple[Path, ...]
    #
    # 返すもの: 配送報告に載った v2 plugin の ``<plugin>`` dir（``~/.doggies/injections/{dog}/<plugin>``）。
    # 公式 skill（``document-skills``）は含まない。読む側: 置き場を読ませる口を持つ全 Adapter
    # （Claude は ``--plugin-dir``、Codex は ``skills/extraRoots/set``）。同じ値から出発し、違いは口だけ。
    # backend は ``getattr`` ＋ 空 default で読む。既定値は空。

    # Optional member (#1955 / #1998) — 同じ理由で Protocol には宣言しない:
    #
    #   def write_gate(tool_name: str, tool_input: dict) -> str | WriteDenial | None
    #
    # 書き込み直前の関門。backend は tool 呼び出しごと（既存の許可ゲートを通過した後）に
    # これを呼び、``None`` 以外が返ったらそれを理由に deny する。犬が「同じ作業
    # フォルダへ 2 つのターンが同時に書く」ような犬固有の排他や、「このターンが書いて
    # よいのは 1 ファイルだけ」という犬固有の的の限定を敷くための受け口で、共有レイヤは
    # 中身を知らない（実装はシェパードの ``commands/shepherd/correct._MinutesWriteGate``。
    # ハスキーの作業フォルダの排他は #2915 で撤去した）。
    #
    # 戻り値が素の ``str`` なら RunLog の機械ラベルは ``scope_locked`` になる（#1955 の
    # 既定）。**別の失敗として数えたい gate は ``WriteDenial`` を返して自分のラベルを
    # 名乗る**（#1998）。deny の理由をすべて ``scope_locked`` に丸めると、排他待ちと
    # 「対象外のファイルを書こうとした」が RunLog 上で区別できなくなる。
    #
    # backend は ``getattr`` + 既定 no-op で読む（既存の全 StageContext 実装は未実装で
    # よい）。PreToolUse hook を持たない backend では**単に呼ばれない** —
    # ``requires_*`` の factory gate は設けていない（codex は stage の ``tools:`` 宣言
    # すら enforce しないので、この 1 つだけを厳格化しても嘘の安心にしかならない。
    # #1955 決定事項 2）。

    def env(self) -> dict[str, str]:
        """Subprocess environment variables to inherit into the LLM call.

        Callers use this to surface credentials into
        the agent's sandbox so Slack-related tools work without manual
        export. The default contract is "the OS environment plus whatever
        org settings inject"; per-dog ``StageContext`` implementations
        build this dict from their respective settings helpers.
        """
        ...


@runtime_checkable
class StageBackend(Protocol):
    """One configured LLM backend, scoped to a single stage session.

    Lifecycle: open with ``async with``, call ``turn(prompt)`` 1..N times,
    let the context manager clean up the underlying SDK client / subprocess.
    For one-shot stages N=1; for
    ``shepherd.listen`` N is the count of meeting flush intervals. The
    Protocol is the same — only the call frequency differs.

    Concrete implementations live under ``services/llm/backend/``.

    ``on_tool_use`` は host が turn の途中の tool の活動を受け取る観測 callback（``(tool 名, input
    hint)``）。``on_tool_result`` はその結果（``(content preview, is_error)``。#2320。結果の観測点が無い backend は
    呼ばない）。

    どの backend も次の約束を守る（``tests/services/llm/backend/test_contract.py`` が両接続部に課す）。
    合図はどれも RunLog のイベントで、RunLog が無いときは出さない。

    1. **必ず止まる**：``turn()`` の実行中に ``interrupt()`` が呼ばれたら、そのターンを止めて
       ``stopped=True`` で返す。依頼を provider に渡す前に来た停止は、渡した直後に止める。止める前に
       答え終わっていれば普通の完了になる。``turn()`` の外で来た停止は次のターンに持ち越さない。
       子 agent を持つ provider は子 agent も止める。
    2. **会話 ID**：遅くとも最初のターンの結果より前に ``EVENT_SESSION_ID`` で会話 ID を名乗る。名乗る
       ID は再開に渡す ID で、``TurnResult.session_id`` と同じ値。backend は記録を書かない。呼ぶ側は、
       依頼を provider に渡す前の名乗りを受けて記録してはならない（provider 側に会話がまだ無い）。
       新しい会話の ID を依頼の前に記録したいなら、最初の依頼の直前に記録する。
    3. **依頼を渡した**：``turn()`` の中で、provider に依頼を渡した時点で ``EVENT_PROMPT_SENT`` を 1 回出す。
    4. **記録が無い**：再開先の会話記録が provider 側に無ければ、``__aenter__`` か最初の ``turn()`` で
       ``ResumeStateMissing`` を送出し、``EVENT_RESUME_STATE_MISSING`` を残す。
    5. **逐次表示**：工程が ``response_stream`` を求めたら、親の回答を ``response_started`` →
       ``response_text_delta``（0 回以上）→ ``response_text_done`` → ``response_finished`` の順で記録する。
       子 agent の本文は入れず、停止時は途中までの文と ``outcome=stopped`` で終える。
    6. **途中経過**：ツール開始・終了の通知は観測した時点で ``tool_use``・``tool_result`` を記録し、
       ``on_tool_use``・``on_tool_result`` を呼ぶ。ターン終了後にまとめない。
    7. **止めた合図と失敗**：利用者の停止が確認できたら ``EVENT_TURN_INTERRUPTED`` を 1 回、
       実行上限で止めたら ``EVENT_TURN_EXECUTION_STOPPED`` を 1 回記録する。失敗は backend package の
       型と定義済み ``reason`` を持ち、元の例外と発生段階を診断できるようにする（#2733 PR-1）。
    8. **入口の skill**：stage が ``entry_skill`` を宣言していれば、新しい会話の最初の ``turn()`` だけ、依頼の
       先頭に provider の起動記法で名指しする行を足し、依頼を渡した直後に ``EVENT_SKILL_INVOKED``
       （``skill``・``notation``）を 1 回残す。依頼の残りは変えない。再開した会話と 2 回目以降の ``turn()``
       には足さない（#2770）。
    9. **子の env**：``StageContext.env()`` の値を、本体の env の上に重ねて LLM の子プロセスの env に入れる
       （#2933）。
    10. **再試行の知らせ**：provider がターンの途中で再試行に入ったと知らせてきたら、ターンを失敗にせず
       ``EVENT_TURN_RETRYING`` を 1 回記録する。原因は共通の分類に直し、provider の文は残さない（#3103）。
    11. **画像**：画像を渡せる backend は ``ImageStageBackend`` も満たし、``turn(prompt, images)`` の ``images``
       （``TurnImage``）を、依頼の文に続けて provider の画像の入力として同じ依頼で渡す。画像が空なら、依頼は画像の
       口が無かったときと同じ形（文字だけ）で渡す。画像の中身とバイト数は RunLog に書かない（#3560）。
    """

    on_tool_use: "Callable[[str, str], None] | None"
    on_tool_result: "Callable[[str, bool], None] | None"

    async def __aenter__(self) -> "StageBackend": ...

    async def __aexit__(self, exc_type, exc, tb) -> None: ...

    async def turn(self, prompt: str) -> TurnResult: ...

    async def interrupt(self, reason: str = "user_stop") -> None:
        """実行中（または依頼を渡す前の）turn を止める（#2673）。規則はクラスの docstring の 1。"""
        ...


class ImageStageBackend(StageBackend, Protocol):
    """画像を依頼に載せられる ``StageBackend``（規則 11、#3560）。

    機械が見せる物を決める呼び出しは、画像を依頼に載せる。LLM が自分で選んで開く場面（会話）は、ファイルと道具で
    開く。呼ぶ側は ``getattr(backend, "accepts_images", False)`` で見分け、持たない backend には画像を渡さない。
    """

    accepts_images: bool

    async def turn(self, prompt: str, images: Sequence[TurnImage] = ()) -> TurnResult: ...
