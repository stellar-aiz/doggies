"""旧配置の置き場を新しい置き場へ移す（#2502 / #3519）。置き場の原則は ``paths`` の docstring。

移すのは 3 種類で、この順に 1 件ずつ ``rename`` する:

1. 檻へ注入する物: 旧 ``~/.doggies/plugins/<x>/`` のうち本体でない物（Claude Code の plugin と doggies plugin の
   skill の写し）→ ``~/.doggies/injections/husky/<x>/``（今、外部 skill を使うのは husky だけ）。
2. doggies plugin の本体: 旧 ``~/.config/doggies/plugins/<name>/`` → ``~/.doggies/plugins/<name>/``。
   ``--link`` の symlink はリンクのまま移る（``rename`` は辿らない）。
3. 設定と台帳（#3519）: 旧 ``~/.config/doggies/`` 直下の :data:`CONFIG_ITEMS` → ``~/.doggies/config/``（
   :func:`paths.user_config_dir`）。中の名前と構成は変えない。旧 ``~/.config/doggies`` のそれ以外の物（plugin が
   自分で置いた物や古い残骸）は doggies 本体の物ではないので動かさず、``doctor env`` に名前だけ出す。空になった
   旧 ``~/.config/doggies`` は片付ける。

**判定は中身だけ**で、「移行済み」の印も状態ファイルも持たない。直下に ``.doggies-plugin/``・``plugin.json``・
``.git`` のどれかがある物と symlink は本体で、注入物として動かさない（``~/.config/doggies`` だけを消された端末でも
取り違えない）。``.`` で
始まる名前（``plugin add`` の clone 途中の ``.staging-*``）は ``plugin_store`` と同じく
作業中の物として触らない。移し先に同名の物があれば上書きしない。新しい版は新しい置き場だけを読み、移しそびれた
物はその間だけ使えず、次の起動で再び移す（旧と新を読み分ける分岐は持たない）。

呼ぶのは全コマンドの入口（``cli``）で、檻の外かつ ``doctor`` 以外のときだけ。移したか移せなかったときだけ
標準エラーに 1 行ずつ出す（desktop では applog に残る）。``doctor env`` は :func:`probe` で旧置き場に
残っている物を読むだけで分類する。

設定と台帳は ``blocking``: 移し先に同名がある（``collision``）以外の理由で移せなければ、入口はそのコマンドを止める
（:func:`stopping`）。続けると新しい置き場の空の台帳を読み、書いた時点で新しい台帳ができ、以後は ``collision`` で
旧の台帳が置き去りになるため。``collision`` は新しい方を使って続ける（上書きしない）。
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from doggies import paths

#: 旧配置の設定と台帳の置き場（``$HOME`` からの相対）。旧の置き場を知るのはこの module だけで、``paths`` は今の置き場
#: だけを返す。
LEGACY_CONFIG_REL = Path(".config") / "doggies"

#: 旧 ``~/.config/doggies`` 直下から ``~/.doggies/config`` へ移す、doggies 本体の設定と台帳（#3519）。
CONFIG_ITEMS = ("settings.json", "projects.json", "orgs", "binds.json", "tool_grants.json")

#: 旧 ``~/.doggies/plugins`` の注入物を移す先の犬。
INJECTION_DOG = "husky"

#: doggies plugin の本体の印（宣言の ``.doggies-plugin/``（#3274）・それより前の版の ``plugin.json``・
#: clone の ``.git``。``plugin_store.MANIFEST_PATH`` を import を軽く保つため写す）。
_BODY_MARKS = (".doggies-plugin", "plugin.json", ".git")

#: 移せない理由（``doctor env`` と標準エラーの語彙）。
COLLISION = "collision"  # 移し先に同名の物がある（上書きしない）
FOREIGN = "foreign"  # doggies 本体の物ではないので動かさない（旧 ~/.config/doggies の、設定と台帳以外の物）
NOT_WRITABLE = "not_writable"  # 移し元か移し先に書き込めない
PENDING = "pending"  # 次の起動で移る（同名の注入物がまだ旧置き場に残っている、または未実行）
UNREADABLE = "unreadable"  # 旧置き場を列挙できない（中に何が残っているか分からない）


@dataclass(frozen=True)
class Move:
    """移す 1 件。``store`` は ``injection``（注入物）・``plugin``（本体）・``config``（設定と台帳）。

    ``blocking`` は、移せなかったら（``collision`` を除く）そのコマンドを止めるか。
    """

    store: str
    name: str
    source: Path
    dest: Path
    blocking: bool = False


def _legacy_config_dir(home: Path | None) -> Path:
    return (home if home is not None else Path.home()) / LEGACY_CONFIG_REL


def _old_plugins_dir(home: Path | None) -> Path:
    return _legacy_config_dir(home) / "plugins"


def _is_body(path: Path) -> bool:
    """本体か。``.doggies-plugin/``・``plugin.json``・``.git`` のどれかを持つ物と、``--link`` のリンク。

    注入物はリンクにしない。

    ``.git`` も見るのは、``plugin.json`` の無い壊れた clone を注入物と取り違えないため。リンクはジャンクションも
    含める。先の消えたジャンクションを注入物と取り違えると、檻へ見せる置き場へ動かしてしまう（#2999）。
    """
    return paths.is_link(path) or any(os.path.lexists(path / mark) for mark in _BODY_MARKS)


def _children(root: Path) -> list[Path]:
    """``root`` 直下（``.`` で始まる作業中の物を除く）。無ければ空。列挙できなければ ``OSError``。"""
    if paths.is_link(root) or not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if not p.name.startswith("."))


def injection_moves(home: Path | None = None) -> list[Move]:
    """旧 ``~/.doggies/plugins`` に残っている注入物（本体でない物）。"""
    dest_root = paths.injections_dir(INJECTION_DOG, home)
    return [
        Move("injection", child.name, child, dest_root / child.name)
        for child in _children(paths.plugins_dir(home))
        if not _is_body(child)
    ]


def plugin_moves(home: Path | None = None) -> list[Move]:
    """旧 ``~/.config/doggies/plugins`` に残っている本体。"""
    dest_root = paths.plugins_dir(home)
    return [Move("plugin", child.name, child, dest_root / child.name) for child in _children(_old_plugins_dir(home))]


def config_moves(home: Path | None = None) -> list[Move]:
    """旧 ``~/.config/doggies`` 直下に残っている設定と台帳（#3519）。"""
    source_root, dest_root = _legacy_config_dir(home), paths.user_config_dir(home)
    if paths.is_link(source_root) or not source_root.is_dir():
        return []
    return [
        Move("config", name, source_root / name, dest_root / name, blocking=True)
        for name in CONFIG_ITEMS
        if os.path.lexists(source_root / name)
    ]


def foreign_leftovers(home: Path | None = None) -> list[Path]:
    """旧 ``~/.config/doggies`` 直下の、doggies 本体の物ではない物（動かさない。``doctor env`` が名前を出す）。"""
    root = _legacy_config_dir(home)
    if paths.is_link(root) or not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.name not in (*CONFIG_ITEMS, "plugins"))


def pending_body(name: str, home: Path | None = None) -> bool:
    """plugin ``name`` の本体がまだ旧置き場に残っているか（``plugin update`` / ``remove`` が拒む条件）。"""
    return os.path.lexists(_old_plugins_dir(home) / name)


def _writable(path: Path) -> bool:
    """``path`` に書けるか（無ければ、実在する一番近い祖先で見る）。読むだけで何も作らない。"""
    for candidate in (path, *path.parents):
        if os.path.lexists(candidate):
            return os.access(candidate, os.W_OK)
    return False


def blocked_reason(move: Move) -> str | None:
    """今移せない理由。移せるなら ``None``。読むだけで何も変えない（``doctor env`` も使う）。"""
    if os.path.lexists(move.dest):
        # 本体の移し先に同名の注入物がまだ居る＝1 段目が終わっていない。注入物が移れば次で移る
        return PENDING if move.store == "plugin" and not _is_body(move.dest) else COLLISION
    if not (_writable(move.source.parent) and _writable(move.dest.parent)):
        return NOT_WRITABLE
    return None


def _where(move: Move) -> dict[str, Any]:
    return {"store": move.store, "name": move.name, "from": str(move.source), "to": str(move.dest)}


def _record(move: Move, outcome: str, **extra: Any) -> dict[str, Any]:
    return {**_where(move), "outcome": outcome, "blocking": move.blocking, **extra}


def _failure(exc: OSError) -> dict[str, Any]:
    return {"exception": type(exc).__name__, "message": str(exc)}


def _unreadable(store: str, root: Path, exc: OSError) -> dict[str, Any]:
    return {
        "store": store,
        "name": "*",
        "from": str(root),
        "to": "",
        "outcome": UNREADABLE,
        "blocking": store == "config",  # 何が残っているか分からない設定と台帳は、移せなかった物として扱う
        **_failure(exc),
    }


def _apply(move: Move) -> dict[str, Any] | None:
    reason = blocked_reason(move)
    if reason is not None:
        return _record(move, reason)
    try:
        move.dest.parent.mkdir(parents=True, exist_ok=True)
        os.rename(move.source, move.dest)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not os.path.lexists(move.source):
            return None  # 同時に起動した別の doggies が先に移した
        return _record(move, "failed", **_failure(exc))
    return _record(move, "moved")


def migrate(home: Path | None = None) -> list[dict[str, Any]]:
    """旧配置の物を 1 件ずつ移し、その記録（移した物と移せなかった物。名前とパスだけ）を返す。例外は投げない。

    注入物を先に移す（本体の移し先 ``~/.doggies/plugins/<name>`` を空けるため）。移す物が無ければ、旧置き場の
    有無を見るだけで空を返す。
    """
    records: list[dict[str, Any]] = []
    for store, moves, root in _stores(home):
        try:
            planned = moves(home)
        except OSError as exc:
            records.append(_unreadable(store, root, exc))
            continue
        records += [record for move in planned if (record := _apply(move)) is not None]
    # 空になった旧置き場だけを片付ける（無い・中身がある・symlink なら残る）
    for old in (_old_plugins_dir(home), _legacy_config_dir(home)):
        with contextlib.suppress(OSError):
            old.rmdir()
    return records


def _stores(home: Path | None) -> tuple[tuple[str, Any, Path], ...]:
    """移す物の種類と、その一覧の作り方と、列挙する旧置き場（この順に移す）。"""
    return (
        ("injection", injection_moves, paths.plugins_dir(home)),
        ("plugin", plugin_moves, _old_plugins_dir(home)),
        ("config", config_moves, _legacy_config_dir(home)),
    )


def stopping(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """そのコマンドを止める記録（``blocking`` の物が ``moved`` / ``collision`` 以外で終わった物）。"""
    return [r for r in records if r.get("blocking") and r["outcome"] not in ("moved", COLLISION)]


def stop_message(records: list[dict[str, Any]]) -> str:
    """止めるときに標準エラーへ出す案内。"""
    names = ", ".join(str(r["name"]) for r in records)
    return (
        f"設定と台帳（{names}）を新しい置き場へ移せなかったので、止めました（#3519）。"
        "このまま続けると、新しい置き場に空の台帳ができて、今の設定と案件の一覧が使えなくなります。"
        "上の行の理由（書き込めない・別のプロセスが開いている など）を取り除いてから、もう一度実行してください。"
        "残りは `doggies doctor env` の「置き場の移行」節で確かめられます"
    )


def describe(record: dict[str, Any]) -> str:
    """標準エラーへ出す 1 行。"""
    what, issue = _LABELS[record["store"]]
    head = f"doggies: {what} {record['name']}"
    if record["outcome"] == "moved":
        return f"{head} を移しました（{issue}）: {record['from']} -> {record['to']}"
    detail = record.get("message") or record["outcome"]
    return f"{head} を移せませんでした（{issue}、{record['outcome']}）: {record['from']} -> {record['to']}: {detail}"


#: 標準エラーの 1 行に出す、種類の呼び名と由来の Issue。
_LABELS = {"injection": ("注入物", "#2502"), "plugin": ("plugin の本体", "#2502"), "config": ("設定と台帳", "#3519")}


def probe(home: Path | None = None) -> dict[str, Any]:
    """``doctor env``: 旧置き場に残っている物を、名前と今移せない理由で並べる（読むだけ）。

    ``reason`` は ``collision`` / ``not_writable`` / ``unreadable`` / ``pending``（次の起動で
    移る）/ ``foreign``（旧 ``~/.config/doggies`` の、doggies 本体の物ではない物。動かさない）。列挙できない旧置き場は
    ``name: "*"`` の 1 行で出す（「残り無し」と言わない）。
    """
    pending: list[dict[str, Any]] = []
    for store, moves, root in _stores(home):
        try:
            pending += [{**_where(m), "reason": blocked_reason(m) or PENDING} for m in moves(home)]
        except OSError as exc:
            unreadable = _unreadable(store, root, exc)
            pending.append({**unreadable, "reason": unreadable.pop("outcome")})
    try:
        pending += [
            {"store": "config", "name": p.name, "from": str(p), "to": "", "reason": FOREIGN}
            for p in foreign_leftovers(home)
        ]
    except OSError as exc:
        unreadable = _unreadable("config", _legacy_config_dir(home), exc)
        pending.append({**unreadable, "reason": unreadable.pop("outcome")})
    return {"pending": pending}
