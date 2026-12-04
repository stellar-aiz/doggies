"""``patrol --target data`` の人向けの表示（``--json`` なし、#3501・#3502）。値の決め方は ``data_tags.py``。"""

from __future__ import annotations

from rich.console import Console

from doggies.commands.doberman import bury, data_scan, records
from doggies.commands.doberman.data_scan import DATA_RELDIR, LEGACY_INDEX
from doggies.commands.doberman.data_tags import _why
from doggies.domain.doberman import data_tag

_READS = (
    "調べるときはファイルの中身を読みます。同期フォルダで手元に実体が無いファイルは、そのときにダウンロードされます。"
)


def _pending(tag: dict) -> str:
    text = f"タグを作る・直すフォルダ {tag['incomplete']} 件、まだ調べていないデータ {tag['unexamined']} 件"
    if tag["fields_missing"]:
        text += f"、案件の項目が欠けているフォルダ {tag['fields_missing']} 件"
    return text


def print_result(result: dict, console: Console, errors: Console) -> None:
    """人向けの表示（``--json`` なし）。行わなかった段（``tag``・``bury`` だけの実行で無いキー）は表示しない。"""
    tag, index = result.get("tag"), result["index"]
    if (definition := result["definition"])["outcome"] == "rejected":
        errors.print(f"整備定義 {definition['path']} を使えません: {definition['message']}。")
        errors.print("直すか、ファイルを外してから、もう一度実行してください。データの整備はしませんでした。")
        return
    if bury.print_rejected(result, "データ", errors):
        return
    if index["outcome"] == "dry_run":
        if tag is None:
            console.print("何も変更していません（--dry-run）。")
        else:
            console.print(
                f"何も変更していません（--dry-run）。ファイルの中身も読まず、LLM も呼んでいません（{_pending(tag)}、"
                f"整備済みのフォルダ {tag['complete']} 件）。"
            )
            _print_items(tag, console, errors)
        bury.print_result(result, console, errors)
        return
    bury.print_result(result, console, errors)
    if tag is not None:
        _print_tag(tag, console, errors)
    messages = {
        "written": f"目次を書き込みました: {index['path']}（{index.get('listed', 0)} フォルダ、"
        f"{index.get('pages', 1)} 枚）",
        "unchanged": f"目次は最新です（変化なし、{index.get('listed', 0)} フォルダ）: {index['path']}",
        "data_dir_missing": f"{DATA_RELDIR.as_posix()} がありません。目次は作りませんでした。",
        "refused_unmarked": (
            f"{index['path'].rsplit('/', 1)[0]} に doggies が作ったものではないファイルがあるので、書きませんでした。"
        ),
        "write_failed": f"{index['path']} を書き込めませんでした（{index['reason']}）。元の内容は残っています。",
    }
    failed = index["outcome"] in ("write_failed", "refused_unmarked")
    (errors if failed else console).print(messages[index["outcome"]])
    if message := records.legacy_message(index, DATA_RELDIR / LEGACY_INDEX):
        console.print(message)


def _print_tag(tag: dict, console: Console, errors: Console) -> None:
    """タグの段の結果（``--dry-run`` でない実行）。"""
    if tag["outcome"] == "nothing_to_do":
        console.print("タグを作る必要のあるフォルダはありません。")
    elif tag["outcome"] == "limit_zero":
        console.print(f"--limit 0 のため、ファイルの中身を読まず、LLM も呼びませんでした（{_pending(tag)}）。")
    elif tag["outcome"] == "processed":
        console.print(_headline(tag))
        if tag["reused"]:
            console.print(f"- 以前のメタデータを使ったデータ {tag['reused']} 件は、LLM に聞いていません。")
        if tag["budget"]:
            gigabytes = data_scan.MAX_EXAMINE_BYTES // 1024**3
            console.print(
                f"- 1 回に調べる量の上限（{data_scan.MAX_EXAMINE_FILES} 件・{gigabytes} GB）に達したので、"
                "ここで止めました。"
            )
        if tag["remaining"]:
            console.print("続きは同じコマンドをもう一度実行してください。")
        console.print(_READS)
    if tag["outcome"] in ("processed", "nothing_to_do"):
        console.print(_basis(tag))
    _print_items(tag, console, errors)


def _headline(tag: dict) -> str:
    """処理した実行の冒頭の文。失敗があれば件数を出す（#3531）。"""
    asked, written, remaining, failed = tag["processed"], tag["written"], tag["remaining"], tag["failed"]
    if asked and failed >= asked:
        return (
            f"データのタグを整備できませんでした: LLM に {asked} 回聞き、すべて失敗しました"
            f"（TAG.md を {written} 件書きました。残り {remaining} 件）。"
        )
    lead = f"データのタグを整備しましたが、{failed} 件は失敗しました" if failed else "データのタグを整備しました"
    return f"{lead}: LLM に {asked} 回聞き、TAG.md を {written} 件書きました（残り {remaining} 件）。"


def _basis(tag: dict) -> str:
    counts = "・".join(f"{label} {tag[f'basis_{key}']} 件" for key, label in data_tag.BASIS.items())
    return f"- 概要の根拠: {counts}（「名前だけ」「開けなかった」は、中身を読まずに書いた・載せたものです）"


def _print_items(tag: dict, console: Console, errors: Console) -> None:
    """失敗・見送り・抜粋を作れなかったものと、扱えないもの。"""
    for item in tag["results"]:
        if item["outcome"] == "failed":
            errors.print(f"- タグを作れなかったもの: {item['path']}（{_why(item['reason'])}）")
        elif item["outcome"] == "changed":
            console.print(f"- 書かなかったフォルダ: {item['path']}（{_why(item['reason'])}。次の実行でやり直します）")
    for item in tag["excerpt_failed"]:
        console.print(
            f"- 中身を読めなかったデータ（名前と大きさで書きました）: {item['path']}（{_why(item['reason'])}）"
        )
    for item in tag["unsupported"]:
        console.print(f"- 扱えないデータ: {item['path']}（{_why(item['reason'])}）")
