"""subprocess の stderr 消費を共有 seam に閉じ込める契約テスト（#552 AC-A6）。

``services/whisper.py`` と ``services/systap.py`` は「stderr を ``readline()`` して捨てる
だけの drain」を**独立に 2 箇所へ書いた**実績があり、どちらも真因（録音デバイス 0 件 /
古いバイナリの引数不一致）を握り潰していた。レビュー頼みで 3 例目を止められないので、
``proc.stderr`` の直接消費を ``services/subprocess_stderr.py`` 以外で禁止する。

「捨てているか」をヒューリスティックに判定するのではなく、**seam 以外は触らせない**
allowlist にしてある。判定が曖昧にならず、`deque` に溜めるだけの善良な drain の再実装も
（seam へ寄せるべきものとして）同じく弾ける。
"""

from __future__ import annotations

import ast
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "doggies"

# stderr StreamReader の直接消費を許す唯一のモジュール（repo root からの相対パス）。
_SEAM = "src/doggies/services/subprocess_stderr.py"

# ``asyncio.StreamReader`` の読み出し API。``communicate()`` 経由の一括取得は
# stderr を捨てようがない（戻り値として受け取る）ので対象外。
_READ_METHODS = frozenset({"read", "readline", "readexactly", "readuntil"})


def _is_stderr_attr(node: ast.expr | None) -> bool:
    """``<expr>.stderr`` かつ ``sys.stderr`` ではないか（``AnnAssign`` は値なしがありうる）。"""
    if not isinstance(node, ast.Attribute) or node.attr != "stderr":
        return False
    base = node.value
    return not (isinstance(base, ast.Name) and base.id in {"sys", "_sys"})


def _find_violations(tree: ast.AST) -> list[int]:
    """``proc.stderr`` を直接消費している箇所の行番号。

    ローカル変数へ束ねてから読む書き方（``stderr = proc.stderr``）も違反に数える。
    そうしないと 1 行足すだけで検査を素通りでき、契約が形骸化する。
    ``assert proc.stderr is not None`` のような存在検査は消費ではないので対象外。
    """
    hits: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _READ_METHODS
            and _is_stderr_attr(node.func.value)
        ):
            hits.append(node.lineno)
        elif isinstance(node, ast.AsyncFor) and _is_stderr_attr(node.iter):
            hits.append(node.lineno)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and _is_stderr_attr(node.value):
            hits.append(node.lineno)
    return hits


def _rel(path: Path) -> str:
    return path.relative_to(_SRC_ROOT.parents[1]).as_posix()


def test_stderr_is_only_consumed_by_the_shared_seam() -> None:
    offenders: dict[str, list[int]] = {}
    for path in sorted(_SRC_ROOT.rglob("*.py")):
        rel = _rel(path)
        if rel == _SEAM:
            continue
        hits = _find_violations(ast.parse(path.read_text(encoding="utf-8")))
        if hits:
            offenders[rel] = hits

    assert not offenders, (
        "subprocess の stderr は共有 seam でのみ消費すること（#552）。"
        f"seam: {_SEAM} / 違反: {offenders}\n"
        "→ StderrTap を使い、末尾行と exit code を保持したうえで診断へ載せてください。"
    )


def test_contract_detects_a_discarding_drain() -> None:
    """検査器そのものが、旧実装（読んで捨てるだけの drain）を検出できることを保証する。

    これが無いと ``_find_violations`` が常に空を返すだけの空虚な契約になりうる。
    """
    old_impl = (
        "async def _drain_stderr(proc):\n"
        "    while True:\n"
        "        data = await proc.stderr.readline()\n"
        "        if not data:\n"
        "            break\n"
    )
    assert _find_violations(ast.parse(old_impl)) == [3]


def test_contract_detects_a_local_rebind_evasion() -> None:
    """ローカル変数へ束ねてから読む抜け道も検出できること。"""
    evasion = "async def _drain_stderr(proc):\n    pipe = proc.stderr\n    await pipe.readline()\n"
    assert _find_violations(ast.parse(evasion)) == [2]


def test_seam_module_actually_consumes_stderr() -> None:
    """allowlist した seam が実際に stderr を読んでいること（allowlist の空洞化を防ぐ）。"""
    seam = _SRC_ROOT.parents[1] / _SEAM
    assert _find_violations(ast.parse(seam.read_text(encoding="utf-8")))
