"""保存済み会話の改善候補を観測者が案件内で抽出する。提供用の文には履歴の値を埋め込まない。"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import uuid4

import click

from doggies.commands import conversation_history, pinned_files
from doggies.commands.session_lock import pinned_directory
from doggies.services import confinement
from doggies.services.runlog import RunLog


@dataclass(frozen=True)
class Topic:
    context: str
    symptom: str
    target: str
    observation: str
    hypothesis: str
    expectation: str
    proposal: str


# 案件固有のスキル名やプラグイン名を読み込まない。履歴から選べるのはこの分類だけ。
_TOPICS = {
    "consulting-slides": Topic(
        r"スライド|プレゼン|パワポ|pptx?|powerpoint|consulting-slides",
        r"レイアウト|配置|余白|整列|間隔|重な|はみ出|見切れ|位置ずれ|位置ズレ|揃え|そろえ",
        "スキル／スライド作成",
        "同じ会話で、スライドの配置に関する修正依頼が繰り返された。",
        "配置のずれや重なりを提出前に見つけにくい可能性がある。",
        "要素が枠内に収まり、指定した整列や余白が保たれる。",
        "描画後に重なり、はみ出し、整列のずれを検査し、該当箇所を修正する。",
    ),
    "data-to-chart": Topic(
        r"グラフ|チャート|data-to-chart",
        r"凡例|目盛|軸ラベル|データラベル",
        "スキル／グラフ作成",
        "同じ会話で、グラフの凡例や軸などの表記について修正依頼が繰り返された。",
        "描画したサイズで文字の読みやすさを十分に確認できていない可能性がある。",
        "凡例、目盛り、ラベルが欠けずに読める。",
        "出力時のサイズで文字の重なりと見切れを検査し、配置を調整する。",
    ),
    "plugin": Topic(
        r"プラグイン|plugin",
        r"(読み込め|読め|見つから|認識され|認識し|使え|ロードでき|起動でき)(ない|なかった|ません|ず)",
        "プラグイン／読み込み",
        "同じ会話で、プラグインを利用できないという申告が繰り返された。",
        "未導入と読み込み失敗を区別しにくい可能性がある。",
        "利用できないときに、確認すべき設定と再試行の手順が分かる。",
        "導入状態と読み込み結果を分けて表示し、それぞれの復旧手順を案内する。",
    ),
    "conversation": Topic(
        r"保存済みの?会話|チャット|会話履歴|前の会話",
        r"(再開でき|続けられ|開け|戻れ|見つから|復元でき)(ない|なかった|ません|ず)",
        "本体／会話の再開",
        "同じ会話で、以前の会話を開けないという申告が繰り返された。",
        "再開と分岐の使い分けが伝わっていない可能性がある。",
        "利用できる履歴と、続けるための操作が分かる。",
        "会話を開けない理由と、分岐できる場合の操作を一覧から確認できるようにする。",
    ),
}
_CORRECTION = re.compile(r"修正|直し|直す|直っていな|調整|揃え|そろえ|やり直|整えて|ずらし|変えて|解消|まだ|再度")
_NEGATIVE = re.compile(
    r"修正不要|直さない|直さなく|直さず|修正しない|変更不要|問題な[いし]|解決済み|修正済み|直りました"
)


def _signal(prompt: str, context: set[str]) -> str | None:
    """明示した対象を次の依頼にも引き継ぐ。対象が複数あるときは分類を保留する。"""
    mentioned = {key for key, topic in _TOPICS.items() if re.search(topic.context, prompt, re.I)}
    if mentioned:
        context.clear()
        context.update(mentioned)
    if len(context) != 1 or _NEGATIVE.search(prompt):
        return None
    key = next(iter(context))
    if key in ("consulting-slides", "data-to-chart") and not _CORRECTION.search(prompt):
        return None
    return key if re.search(_TOPICS[key].symptom, prompt) else None


def _report(project: Path, start: date, end: date) -> tuple[dict, list[str]]:
    evidence: dict[str, dict[tuple[str, str], list[str]]] = defaultdict(lambda: defaultdict(list))
    context: set[str] = set()
    previous = None
    total = incomplete = 0
    for dog, key, row in conversation_history.period_turns(project, start, end):
        total += 1
        if previous != (dog, key):
            context.clear()
            previous = dog, key
        if row["outcome"] != "completed":
            incomplete += 1
            context.clear()
            continue
        if signal := _signal(row["prompt"], context):
            evidence[signal][(dog, key)].append(row["run_id"])

    internal = []
    sections = []
    for signal in sorted(evidence):
        groups = [{"dog": dog, "chat_key": key, "turns": turns} for (dog, key), turns in evidence[signal].items()]
        repeated = sum(len(group["turns"]) >= 2 for group in groups)
        section = _release(signal, repeated)
        internal.append({"topic": signal, "evidence": groups, "released": section is not None})
        if section:
            sections.append(section)
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "turns": total,
        "incomplete": incomplete,
        "observations": internal,
    }, sections


def _release(signal: str, repeated: int) -> str | None:
    """提供用の境界。未知の分類と根拠不足は拒否し、許可した固定文だけで組み立てる。"""
    topic = _TOPICS.get(signal)
    if topic is None or repeated < 1:
        return None
    strength = "複数の会話でそれぞれ反復" if repeated > 1 else "同じ会話で反復"
    return "\n".join(
        (
            f"## {topic.target}",
            "",
            f"- 観測事実　{topic.observation}",
            f"- 根拠の強さ　{strength}。原因は未確認。",
            f"- 原因の仮説　{topic.hypothesis}",
            f"- 期待動作　{topic.expectation}",
            f"- 改善候補　{topic.proposal}",
        )
    )


def run(project: Path, start: date, end: date) -> None:
    if confinement.is_confined():
        raise click.ClickException("観測者がホストで実行してください。")
    if start > end:
        raise click.UsageError("終了日は開始日以降を指定してください。")
    destination = Path(".doggies/improvements") / uuid4().hex
    with RunLog(project, dog="improvements", run_kind="extract") as log:
        try:
            internal, sections = _report(project, start, end)
            pinned_files.publish_document(project, destination, "evidence.json", internal, exclusive=True)
            if sections:
                text = "# 改善候補\n\n" + "\n\n".join(sections) + "\n"
                with pinned_directory(project, destination) as (folder, fd):
                    handle = pinned_files.open_file(folder, fd, "share.md", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                    with os.fdopen(handle, "wb") as stream:
                        stream.write(text.encode("utf-8"))
        except (OSError, RuntimeError, ValueError, OverflowError) as exc:
            reason = getattr(exc, "reason", type(exc).__name__)
            log.event_sync("improvements_refused", level="error", reason=reason, errno=getattr(exc, "errno", None))
            raise click.ClickException(f"改善候補の抽出を中止しました（{reason}）。") from exc
        counts = {"turns": internal["turns"], "incomplete": internal["incomplete"], "released": len(sections)}
        log.event_sync(
            "improvements_completed",
            start=str(start),
            end=str(end),
            destination=str(destination),
            withheld=len(internal["observations"]) - len(sections),
            **counts,
        )
        click.echo(f"案件内の根拠　{project / destination / 'evidence.json'}")
        if sections:
            click.echo(f"提供前に内容を確認してください　{project / destination / 'share.md'}")
        else:
            click.echo("反復を確認できた改善候補はありません。提供用ファイルは作成しません。")
