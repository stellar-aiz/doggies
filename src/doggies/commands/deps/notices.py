"""``doggies deps notices`` — 配布物に同梱した第三者ライセンス告知を読み出す（desktop 用・read-only）。

生成は行わない。生成の正本は ``scripts/gen_sbom.py`` の ``write_notices()``（配布ビルド時に
PyInstaller の spec が呼んで ``THIRD_PARTY_NOTICES.md`` と ``licenses/`` を同梱する）で、
ここは**読むだけ**である。``deps sbom`` と同型 —— 同じ器を 2 つ持つのではなく、**読む対象が
違うだけ**なので置き方も揃える。

置き場は ``sbom.cdx.json`` と同じ要領:

- frozen（配布ビルド）: :func:`doggies.paths.resolve_repo_root` 直下（``sys._MEIPASS``）
- editable dev: repo root の ``build/THIRD_PARTY_NOTICES.md``（``pyinstaller`` か
  ``scripts/gen_sbom.py --notices build`` を 1 度回すと生える。gitignore 対象）

本文（``licenses/<SPDX-id>.txt``）は NOTICE と同じディレクトリの ``licenses/`` に置く。
**本文そのものは payload に載せない** —— 23 件で約 200KB あり、画面が要るのは NOTICE 本体と
「本文がそこに在る」という事実だけである（保存は Tauri 側がファイルを byte でコピーする）。

読めない場合に黙って空を返さない（#2094 AC-7 と同じ）。``status`` と **人が読める ``reason``**
を必ず載せ、desktop 側が「同梱されていない」と「読めなかった」を区別できるようにする。

同梱物（依存）を読むコマンドなので ``deps`` 群（#2432）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from doggies.services.jsonl_envelope import envelope
from doggies.paths import resolve_repo_root

NOTICES_FILENAME = "THIRD_PARTY_NOTICES.md"
"""同梱告知のファイル名（``scripts/gen_sbom.py`` の ``NOTICES_FILENAME`` と同じ綴り）。"""

LICENSE_TEXTS_DIRNAME = "licenses"
"""license 本文のディレクトリ名（NOTICE の相対リンクが指す先）。"""

DEV_NOTICES_DIR = "build"
"""editable dev での生成先ディレクトリ（repo root からの相対）。"""


def resolve_notices_path() -> Path:
    """この実行形態で告知が在るべき場所を返す（存在確認はしない）。"""
    root = resolve_repo_root()
    if getattr(sys, "frozen", False):
        return root / NOTICES_FILENAME
    return root / DEV_NOTICES_DIR / NOTICES_FILENAME


def read_notices() -> dict:
    """告知を読み、``status`` / ``source`` / （``notices`` と ``license_texts`` か ``reason``）を返す。

    ``status``:

    - ``ok`` — 読めた。``notices`` に Markdown 本文、``license_texts`` に同梱されている
      SPDX id の一覧（本文そのものではなく**何が在るか**）
    - ``missing`` — ファイルが無い（配布物への同梱漏れ / dev で未生成）
    - ``unreadable`` — 在るが読めない（権限・破損）

    例外は投げない。呼び出し側（desktop の「構成」タブ）は status で分岐して ``reason`` を出す。
    """
    path = resolve_notices_path()
    frozen = bool(getattr(sys, "frozen", False))  # 理由の文面を dev / 配布で分ける
    result: dict = {"status": "ok", "source": str(path)}

    if not path.is_file():
        result["status"] = "missing"
        result["reason"] = (
            f"第三者ライセンス告知（{NOTICES_FILENAME}）が配布物に同梱されていません: {path}"
            if frozen
            else (
                f"第三者ライセンス告知（{NOTICES_FILENAME}）がまだ生成されていません: {path}。"
                f"開発中は `uv run python scripts/gen_sbom.py --notices {DEV_NOTICES_DIR}` を"
                "1 度実行すると生成されます（配布ビルドではビルド時に同梱されます）。"
            )
        )
        return result

    try:
        result["notices"] = path.read_text(encoding="utf-8")
    except OSError as e:
        result["status"] = "unreadable"
        result["reason"] = f"第三者ライセンス告知を読み込めませんでした: {path}（{e}）"
        return result

    texts_dir = path.parent / LICENSE_TEXTS_DIRNAME
    result["license_texts_dir"] = str(texts_dir)
    # **本文が無いことは status を変えない。** NOTICE は読めているのだから「読めなかった」では
    # なく、「本文が 0 件」という事実として出す（区別を潰さない）。
    result["license_texts"] = sorted(p.stem for p in texts_dir.glob("*.txt")) if texts_dir.is_dir() else []
    return result


def run_notices(*, json_output: bool = False) -> int:
    """同梱告知を読み出す。読めなくても exit code は 0（理由を載せて返す）。

    ``deps sbom`` と同じ理由 —— 「読めない」は desktop が画面に出す**情報**であって CLI の
    失敗ではない。非 0 を返すと desktop 側は envelope を読む前に握り潰す羽目になる。
    """
    result = read_notices()

    if json_output:
        record = envelope("notices_read", result, level="info" if result["status"] == "ok" else "warning")
        print(json.dumps(record, ensure_ascii=False))
        return 0

    if result["status"] != "ok":
        print(f"{result['status']}: {result['reason']}")
        return 0

    print(f"source: {result['source']}")
    print(f"license texts: {len(result['license_texts'])} 件 ({result['license_texts_dir']})")
    print(result["notices"], end="")
    return 0
