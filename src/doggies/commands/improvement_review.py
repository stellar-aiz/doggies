"""観測者がホストで元の発言と提供文を照合する。モデルは呼ばず、外部送信もしない。"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

import click
import jsonschema

from doggies.commands import improvement_discovery as discovery
from doggies.commands import pinned_files
from doggies.commands.session_lock import pinned_directory
from doggies.services import confinement
from doggies.services.runlog import RunLog

# 日本語の短い平文だけを許可する。人名や案件の推測可能性は観測者が必ず別途確認する。
_PLAIN = re.compile(r"[ぁ-ゖァ-ヺー一-鿿々、。「」・（） ]+")
_SENSITIVE = re.compile(r"機密|社外秘|秘密|パスワード|認証情報|個人名|株式会社|有限会社|様宛|氏名")


def _normalize(text: str) -> str:
    return re.sub(r"[^ぁ-ゖァ-ヺー一-鿿々]", "", unicodedata.normalize("NFKC", text))


def _safe(item: dict, rows: list[dict]) -> bool:
    sources = [_normalize(row[field]) for row in rows for field in ("prompt", "reply")]
    for field in discovery.LABELS:
        text = item[field]
        normalized = _normalize(text)
        if not normalized or not _PLAIN.fullmatch(text) or _SENSITIVE.search(normalized):
            return False
        if any(source and source in normalized for source in sources if len(source) >= 4):
            return False
        if any(normalized[i : i + 12] in source for i in range(len(normalized) - 11) for source in sources):
            return False
    return True


def _checked(project: Path, folder: Path, number: int) -> tuple[str, list[dict]]:
    data = pinned_files.read_document(project, folder, "discovery.json")
    if data is None or number < 1:
        raise ValueError("missing_report")
    candidate = data["candidates"][number - 1]
    start, end = date.fromisoformat(data["from"]), date.fromisoformat(data["to"])
    for index, (dog, key, rows) in enumerate(discovery.batches(project, start, end)):
        if index != candidate["batch"]:
            continue
        if (dog, key) != (candidate["dog"], candidate["chat"]) or discovery.digest(rows) != candidate["digest"]:
            break
        item = candidate["item"]
        discovery.validate(item, rows)
        refs = [rows[i - 1] for i in item["turns"]]
        if [r["run_id"] for r in refs] != candidate["references"]:
            break
        if not _safe(item, rows):
            raise click.ClickException("原文や機密の混入を否定できないため、案件内に留めました。")
        text = "".join(f"{label}　{item[field]}\n" for field, label in discovery.LABELS.items())
        scope = "同じ会話の複数の発言" if len(refs) > 1 else "単一の発言"
        return text + f"根拠の範囲　{scope}。原因と影響の広がりは未確認です。\n", refs
    raise ValueError("evidence_changed")


def _visible(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text)


def _confirm(text: str, refs: list[dict]) -> bool:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise click.ClickException("提供には対話端末での確認が必要です。")
    for i, row in enumerate(refs, 1):
        click.echo(f"【案件内の根拠 {i}】\n依頼　{_visible(row['prompt'])}\n応答　{_visible(row['reply'])}")
    click.echo(f"\n【提供する全文】\n{text}")
    return click.confirm(
        "根拠と一致し、個人・案件を特定できる情報や機密を含まないことを確認して書き出しますか？", default=False
    )


@click.command("improvements-review")
@click.option("--dir", "project", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--run", "run_id", required=True, help="探索時に表示された実行番号。")
@click.option("--candidate", type=click.IntRange(min=1), required=True, help="確認する候補の番号（1から）。")
def review(project: Path, run_id: str, candidate: int) -> None:
    """根拠と提供文を対話端末で確認し、承認した一件だけを新規保存する。"""
    if confinement.is_confined() or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise click.UsageError("端末上で正しい実行番号を指定してください。")
    folder = discovery.ROOT / run_id
    name = f"share-{candidate}.md"
    with RunLog(project, dog="improvements", run_kind="review") as log:
        try:
            text, refs = _checked(project, folder, candidate)
            if not _confirm(text, refs):
                log.event_sync("discovery_cancelled", candidate=candidate)
                click.echo("書き出しを中止しました。")
                return
            if (text, refs) != _checked(project, folder, candidate):
                raise ValueError("review_changed")
            with pinned_directory(project, folder) as (directory, fd):
                handle = pinned_files.open_file(directory, fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                with os.fdopen(handle, "wb") as stream:
                    stream.write(text.encode("utf-8"))
        except click.ClickException:
            log.event_sync("discovery_withheld", level="warning", candidate=candidate)
            raise
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            OverflowError,
            jsonschema.ValidationError,
        ) as exc:
            log.event_sync(
                "discovery_review_failed", level="error", reason=type(exc).__name__, errno=getattr(exc, "errno", None)
            )
            raise click.ClickException(
                "提供文を作成できません。実行番号、根拠の変更、同名ファイルの有無を確認してください。"
            ) from None
        log.event_sync("discovery_approved", candidate=candidate)
        click.echo(f"提供文を保存しました。送信はしていません。　{project / folder / name}")
