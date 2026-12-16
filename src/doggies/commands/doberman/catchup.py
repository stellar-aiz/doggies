"""議事録の原文から、根拠つきの提案と確認事項を作る（stage ``doberman-catchup``、読み取り専用、Issue #273）。

選ばれた議事録の原文と基本文脈を 1 回で渡し、応答を ``domain/doberman/catchup.py`` の規則で検証して返す。切り詰めも
分割もしない。ファイルは読まず、書かない。議事録は ``catchup_minutes.select`` が返した ``Source`` を
そのまま受け取り、基本文脈は呼び出し側が与える。実行中に議事録が変わったかは見ない。呼び出し側が、終わった後に
``Source.sha256`` と今の版を照合する。

失敗はどれも ``tagging.Failed``（``reason`` は理由の名前）にし、一部だけの結果は返さない。入力が上限を超えた
``input_too_large``、呼び出しの失敗（``tagging.call`` の理由）、応答の不採用（``catchup.Rejected`` の理由。``place`` は
破れた場所。行の指定の誤りは、指した資料と行も持つ）。件数と終了理由は、呼び出し側が戻り値と例外から RunLog に残す。
ここが残すのは ``turn_metrics`` だけ。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from doggies.commands.doberman import digest, stages, tagging
from doggies.domain.doberman import catchup as rules
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

_STAGE = "catchup"


def fits(
    sources: Sequence[rules.Source], context: Mapping[str, str], *, creation: rules.Creation | None = None
) -> bool:
    """``generate``（``search`` なし）に渡して、入力の上限を超えないか。"""
    return _input_bytes(rules.build_prompt(sources, context, creation=creation)) <= digest.INPUT_LIMIT_BYTES


def _input_bytes(prompt: str) -> int:
    return len((prompt + stages.DOBERMAN_CATCHUP.system_prompt).encode("utf-8"))


async def generate(
    project: Path,
    sources: Sequence[rules.Source],
    context: Mapping[str, str],
    *,
    backend_name: str,
    log: RunLog,
    search: bool = False,
    creation: rules.Creation | None = None,
) -> rules.Catchup:
    """古い順の ``sources`` を ``context``（基本文脈のファイルの名前と本文）と照合する。失敗は ``tagging.Failed``。

    ``search`` なら、確認事項ごとに未読の議事録を探す検索語も返させる。``creation`` なら、提案ごとに確かさも返させる。
    """
    if not confinement.is_confined():
        raise RuntimeError("catchup.generate must run in a confined child")
    if not sources:
        raise ValueError("sources must not be empty")
    prompt = rules.build_prompt(sources, context, search=search, creation=creation)
    size = _input_bytes(prompt)
    if size > digest.INPUT_LIMIT_BYTES:
        raise tagging.Failed("input_too_large", input_bytes=size, limit_bytes=digest.INPUT_LIMIT_BYTES)
    turn = await tagging.call(
        tagging.ask(
            resolve, stages.DOBERMAN_CATCHUP, rules.output_schema(search=search, creation=creation is not None), prompt,
            project=project, backend_name=backend_name, log=log, stage=_STAGE,
        ),
        limit_seconds=digest.DIGEST_TIMEOUT_SECONDS,
    )  # fmt: skip
    try:
        return rules.check_output(
            tagging.structured(turn), sources, context, search=search, creation=creation is not None
        )
    except rules.Rejected as exc:
        raise tagging.Failed(exc.reason, place=exc.place, **exc.found) from exc
