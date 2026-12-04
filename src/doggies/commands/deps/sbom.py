"""``doggies deps sbom`` — 配布物に同梱した SBOM を読み出す（desktop 用・read-only）。

生成は行わない。生成の正本は ``scripts/gen_sbom.py``（配布ビルド時に PyInstaller の
spec が ``write_sbom()`` を呼んで ``sbom.cdx.json`` を同梱する）で、ここは**読むだけ**
である。配布ビルドには ``uv`` も ``npm`` も無いので実行時生成は成立しない。

置き場は ``build_info.json`` と同じ要領:

- frozen（配布ビルド）: :func:`doggies.paths.resolve_repo_root` 直下（``sys._MEIPASS``）
- editable dev: repo root の ``build/sbom.cdx.json``（``pyinstaller`` か
  ``scripts/gen_sbom.py -o build/sbom.cdx.json`` を 1 度回すと生える。gitignore 対象）

読めない場合に黙って空を返さない（#2094 AC-7）。``status`` と **人が読める
``reason``** を必ず載せ、desktop 側が「載っていない」と「読めなかった」を区別できる
ようにする（observability: 落としたものは落としたと残す）。

同梱物（依存）を読むコマンドなので ``deps`` 群（#2432）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from doggies.services.jsonl_envelope import envelope
from doggies.paths import resolve_repo_root

SBOM_FILENAME = "sbom.cdx.json"
"""同梱 SBOM のファイル名（``scripts/gen_sbom.py`` の ``write_sbom()`` と同じ綴り）。"""

DEV_SBOM_DIR = "build"
"""editable dev での生成先ディレクトリ（repo root からの相対）。"""


def resolve_sbom_path() -> Path:
    """この実行形態で SBOM が在るべき場所を返す（存在確認はしない）。"""
    root = resolve_repo_root()
    if getattr(sys, "frozen", False):
        return root / SBOM_FILENAME
    return root / DEV_SBOM_DIR / SBOM_FILENAME


def read_sbom() -> dict:
    """SBOM を読み、``status`` / ``source`` / （``sbom`` か ``reason``）を返す。

    ``status``:

    - ``ok`` — 読めた。``sbom`` に CycloneDX 文書をそのまま載せる
    - ``missing`` — ファイルが無い（配布物への同梱漏れ / dev で未生成）
    - ``unreadable`` — 在るが JSON として読めない（破損 / 途中で切れた）

    例外は投げない。呼び出し側（desktop の「構成」タブ）は status で分岐して
    ``reason`` を画面に出す。
    """
    path = resolve_sbom_path()
    frozen = bool(getattr(sys, "frozen", False))  # 理由の文面を dev/配布で分ける
    result: dict = {"status": "ok", "source": str(path)}

    if not path.is_file():
        result["status"] = "missing"
        result["reason"] = (
            f"SBOM（{SBOM_FILENAME}）が配布物に同梱されていません: {path}"
            if frozen
            else (
                f"SBOM（{SBOM_FILENAME}）がまだ生成されていません: {path}。"
                f"開発中は `uv run python scripts/gen_sbom.py -o {DEV_SBOM_DIR}/{SBOM_FILENAME}` を"
                "1 度実行すると生成されます（配布ビルドではビルド時に同梱されます）。"
            )
        )
        return result

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        result["status"] = "unreadable"
        result["reason"] = f"SBOM を読み込めませんでした: {path}（{e}）"
        return result

    try:
        result["sbom"] = json.loads(text)
    except json.JSONDecodeError as e:
        result["status"] = "unreadable"
        result["reason"] = f"SBOM が JSON として壊れています: {path}（{e}）"
        return result

    return result


def run_sbom(*, json_output: bool = False) -> int:
    """同梱 SBOM を読み出す。読めなくても exit code は 0（理由を載せて返す）。

    「読めない」は desktop が画面に出す**情報**であって CLI の失敗ではない。非 0 を
    返すと desktop 側は envelope を読む前に握り潰す羽目になるので、status で伝える。
    """
    result = read_sbom()

    if json_output:
        record = envelope("sbom_read", result, level="info" if result["status"] == "ok" else "warning")
        print(json.dumps(record, ensure_ascii=False))
        return 0

    if result["status"] != "ok":
        print(f"{result['status']}: {result['reason']}")
        return 0

    doc = result["sbom"]
    meta = doc.get("metadata", {})
    component = meta.get("component", {})
    print(f"source: {result['source']}")
    print(f"{component.get('name', '?')} {component.get('version', '?')}")
    for prop in list(component.get("properties", [])) + list(meta.get("properties", [])):
        print(f"  {prop.get('name')}: {prop.get('value')}")
    print(f"  components: {len(doc.get('components', []))}")
    return 0
