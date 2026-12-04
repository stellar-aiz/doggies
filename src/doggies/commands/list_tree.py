"""``doggies list-tree`` — project_dir 配下のフォルダ/ファイル構成を列挙する（#1020）。

desktop 右ペインのプロジェクトツリーが実データを描画するための読み取り経路。
``list_projects.py`` と同じ JSONL envelope 契約（``{ts,level,stage,event,payload}``）で
``tree_listed`` の 1 イベントのみを出す（進捗ストリームではなく一度きりの静的結果のため
``stream_started`` は出さない）。

envelope は他犬の wire と同じ ``jsonl_wire.write_utf8_line`` で書く（#1996）。生 ``print`` の
ままだと ja-JP Windows（cp932）では日本語のフォルダ名が cp932 バイトで出てしまい、UTF-8 前提の
desktop 側 ``LineBuffer`` が「フォルダを読み込めませんでした: invalid utf-8」で受け取れない。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rich.console import Console

from doggies.paths import is_link
from doggies.services.jsonl_envelope import envelope
from doggies.commands.jsonl_wire import write_utf8_line

console = Console(highlight=False)

# 走査の深さ上限。巨大ツリーで desktop の描画・IPC が詰まるのを防ぐ暫定値。
_MAX_DEPTH = 6


def _build_tree(
    directory: Path, depth: int, *, minutes_root: Path | None = None, boundary: Path | None = None
) -> list[dict]:
    """``directory`` 直下を ``{name, type, children?}`` の入れ子で返す。

    dotfile / dot-dir（``.git`` / ``.doggies`` / ``.DS_Store`` 等）は除外し、
    フォルダ→ファイルの順・名前昇順（大小無視）で安定ソートする。

    ``boundary``（project の実体パス）を渡すと、実体がその外にあるリンク（symlink・ジャンクション）と
    壊れたリンクを返さない（#1656）。desktop の遅延表示（Rust の ``list_project_dir``）と同じ境界で、
    検索・すべて展開・議事録や作業の列挙からも project の外を読まない。
    """
    try:
        entries = sorted(
            (
                e
                for e in directory.iterdir()
                if not e.name.startswith(".") and (boundary is None or _inside(e, boundary))
            ),
            key=lambda e: (e.is_file(), e.name.lower()),
        )
    except OSError:
        # 権限エラー等で読めないディレクトリは空の子として畳む（クラッシュさせない）。
        return []

    nodes: list[dict] = []
    for entry in entries:
        if entry.is_dir():
            # Archived minutes have no depth limit (#3201). Never recurse through links in that subtree.
            minutes = minutes_root is not None and entry.is_relative_to(minutes_root)
            linked_minutes = minutes and is_link(entry)
            children = (
                _build_tree(entry, depth + 1, minutes_root=minutes_root, boundary=boundary)
                if (depth < _MAX_DEPTH or minutes) and not linked_minutes
                else []
            )
            nodes.append({"name": entry.name, "type": "folder", "children": children})
        else:
            nodes.append({"name": entry.name, "type": "file"})
    return nodes


def _inside(entry: Path, boundary: Path) -> bool:
    if not is_link(entry):
        return True
    try:
        return entry.resolve(strict=True).is_relative_to(boundary)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: 3.12 の resolve が symlink のループで上げる
        return False


def run_list_tree(project_dir: str, *, json_output: bool = False) -> None:
    root = Path(project_dir)
    # 存在しない / ディレクトリでないパスは空ツリーとして返す（AC-2: 無クラッシュ）。
    tree = (
        _build_tree(root, 0, minutes_root=root / "1_Communication" / "Minutes", boundary=root.resolve())
        if root.is_dir()
        else []
    )

    if json_output:
        record = envelope("tree_listed", {"tree": tree})
        write_utf8_line(sys.stdout, json.dumps(record, ensure_ascii=False))
        return

    if not tree:
        console.print(f"[yellow]{project_dir} 配下にファイル/フォルダが見つかりません[/]")
        return
    _print_tree(tree, 0)


def _print_tree(nodes: list[dict], depth: int) -> None:
    for node in nodes:
        console.print("  " * depth + node["name"])
        children = node.get("children")
        if children:
            _print_tree(children, depth + 1)
