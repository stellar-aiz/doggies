"""``shepherd lead`` ドメイン — 次回 client meeting 準備の自己完結ユニット。

shepherd は listen/join の永続セッションを前提に組まれた 1:N の犬であり、
本モジュールはそれとは別 lifecycle の one-shot CLI (`lead`)。既存の
``domain/shepherd/{session,ports,types}.py`` に混ぜず、port (``AgentGateway``) +
use case (``run_lead_session``) + 値型 (``LeadResult`` / ``LeadOptions``) を
1 ファイルに閉じた自己完結ユニットとして置く（#764）。

#770 で構造化出力化した。LLM は ``core/schema/shepherd_lead.json`` 準拠の JSON を
返し、``parse_lead`` が ``jsonschema.validate``（失敗時 soft-fail で ``None``）した
``LeadData`` から、``render_leader_md`` / ``render_slack_text`` が決定論的に
LEADER.md と Slack 投稿テキストを描画する。``updated_at`` 等 system 合成値は
schema に含めず描画時に Python が付与する。

CLI / server いずれのアダプタからも同じ引数で駆動できるように、外部依存は
すべて port として受け取る。``rich`` / ``sys`` / ``display`` などの入出力
ランタイムに依存してはならない。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import jsonschema

from doggies.assets import SCHEMA_DIR
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.parsers import structured_payload


@dataclass
class LeadResult:
    """Structured result from a shepherd lead run."""

    session_id: str
    result: str
    structured_output: object | None = None
    """backend が structured output で形を保証した応答（#1347）。乗らなかった turn は ``None``。"""


@dataclass
class LeadOptions:
    """Options for shepherd lead invocations."""

    agent: str = "shepherd"
    verbose: bool = False


class AgentGateway(Protocol):
    """lead ドメインが要求する LLM ゲートウェイ（provider 非依存）。

    各メソッドは lead ドメインの動詞を表す。具体実装（adapter）は prompts を
    組み立て、``services/llm`` の backend（Claude / Codex）経由で実行する。消費側は
    実装が Claude SDK を使うのか Codex SDK を使うのかを知らない。
    """

    async def lead(self, last_client_meeting: str | None = None) -> TurnResult:
        """lead one-shot セッション。

        どの client を対象とするか・どの議事録 / Charter を読むかは原則 skill 側で
        決定する（client identity は ``0_KeyContext/`` から導出、#769）。
        ``last_client_meeting`` が指定された場合は CLI による明示 override として
        skill に伝え、Step 1 の判定をスキップさせる。

        Args:
            last_client_meeting: 直近 client meeting 議事録のパス（プロジェクト
                ルート相対）。``None`` のとき skill が自力で決定する。
        """
        ...


async def run_lead_session(
    gateway: AgentGateway,
    *,
    last_client_meeting: str | None = None,
) -> LeadResult:
    """lead one-shot セッション。

    対象 client と入力ファイルの選定は原則 skill 側 (`lead` skill の SKILL.md) に
    委譲する（client は ``0_KeyContext/`` から導出、#769）。``last_client_meeting`` が
    渡された場合のみ skill 側の判定をスキップさせるため、override 値を gateway
    経由でそのまま伝達する。
    """
    raw = await gateway.lead(last_client_meeting=last_client_meeting)
    return LeadResult(session_id=raw.session_id, result=raw.result.strip(), structured_output=raw.structured_output)


# ---------------------------------------------------------------------------
# 構造化出力 — parse + 決定論的描画 (#770)
# ---------------------------------------------------------------------------

_LEAD_SCHEMA_FILE = SCHEMA_DIR / "shepherd_lead.json"


@lru_cache(maxsize=1)
def _lead_schema() -> dict:
    return json.loads(_LEAD_SCHEMA_FILE.read_text(encoding="utf-8"))


def lead_output_schema() -> dict:
    """adapter の ``output_schema()`` 用に shepherd_lead schema を返す。

    ``output_format`` を渡せば tier に依らず ``structured_output`` が populate される（#1338 実測）。
    stage body への埋め込みは撤去したので（#1347）、この schema が**モデルに形を伝える唯一の
    手段**である。ただし CLI は制約付きデコーディングではなく、事後の検証と再試行で形を守らせる
    （#2307）。lead の欄は短いので崩れないが、長文の欄を足すなら schema の外で受けること。
    ``parse_lead`` の text fallback は structured output が乗らなかった turn の保険として残る。
    """
    return _lead_schema()


@dataclass
class LeadData:
    """``shepherd_lead.json`` 準拠の検証済み lead 出力（agent contract 部分のみ）。

    ``updated_at`` 等の system 合成値は含めない（schema ⊆ domain type の規約に従い、
    描画時に Python が付与する）。
    """

    client: str
    last_client_meeting: str
    internal_meetings: list[str]
    previous_discussion: list[str]
    next_topics: list[str]


def parse_lead(result: LeadResult) -> LeadData | None:
    """turn の結果を shepherd_lead として parse + schema validate する。

    ``result.structured_output`` が第一入力で、無い turn だけ最終テキストから JSON を
    切り出す（#1347。``parse_pre_meeting_context`` / ``parse_plan`` と同じ流儀）。

    Soft fail: 抽出 / parse / validate のいずれかに失敗したら ``None`` を返す
    （呼び出し側は生テキストを退避し Slack 投稿をスキップする）。
    """
    try:
        data = structured_payload(result.structured_output, result.result)
        jsonschema.validate(instance=data, schema=_lead_schema())
    except (json.JSONDecodeError, jsonschema.ValidationError, TypeError):
        return None
    return LeadData(
        client=data["client"],
        last_client_meeting=data["last_client_meeting"],
        internal_meetings=list(data["internal_meetings"]),
        previous_discussion=list(data["previous_discussion"]),
        next_topics=list(data["next_topics"]),
    )


def render_leader_md(data: LeadData, *, updated_at: str) -> str:
    """検証済み ``LeadData`` から ``1_Communication/LEADER.md`` の本文を決定論的に組み立てる。

    既存 ``lead`` skill の ``references/leader-example.md`` と同じ frontmatter +
    2 セクション構成。``updated_at`` は呼び出し側（command 層）が現在時刻を渡す。
    """
    label = "関連インターナルミーティング:"
    if data.internal_meetings:
        internal_lines = "\n".join(f"    - {p}" for p in data.internal_meetings)
        related = f"{label}\n{internal_lines}"
    else:
        related = label
    previous = "\n".join(f"- {b}" for b in data.previous_discussion)
    nexts = "\n".join(f"- {b}" for b in data.next_topics)
    return (
        "---\n"
        f"更新日時: {updated_at} (shepherd lead)\n"
        f"直近クライアントミーティング: {data.last_client_meeting}\n"
        f"{related}\n"
        "---\n\n"
        "# 前回打ち合わせの内容\n\n"
        f"{previous}\n\n"
        "# 今回打ち合わせで議論したいこと\n\n"
        f"{nexts}\n"
    )


def render_slack_text(data: LeadData) -> str:
    """検証済み ``LeadData`` から Slack 投稿用の plain text（mrkdwn）を組み立てる。

    ``SlackChannel.post(text)`` にそのまま渡せる軽量フォーマット。LEADER.md と同じ
    JSON を単一正典とし、見た目だけ Slack 向けに変える。
    """
    previous = "\n".join(f"• {b}" for b in data.previous_discussion)
    nexts = "\n".join(f"• {b}" for b in data.next_topics)
    return (
        f":bust_in_silhouette: *{data.client}* — 次回ミーティング準備（LEADER）\n\n"
        "*前回打ち合わせの内容*\n"
        f"{previous}\n\n"
        "*今回打ち合わせで議論したいこと*\n"
        f"{nexts}"
    )
