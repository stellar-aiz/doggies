#!/usr/bin/env python3
"""配布物の SBOM（CycloneDX JSON）を lockfile と pin の正本から生成する（#2052）。

**なぜ要るか**: #1843 の fat build の主張は「依存の取得を『利用者ごと・端末ごと』から
『CI で 1 回』へ移した」である。その主張を監査可能にする成果物が SBOM で、同時に
同梱物（MPL-2.0 等）の告知義務を果たす器でもある。導入先はクライアント
企業の管理 PC なので、情シスへ「何が入っているか」を渡せる状態が要る。

**doggies を import しない。標準ライブラリだけで完結させる。**
CI が ``uv pip install -e .``（codex の
git ビルドを含む依存ツリー全部）を払わずに走れるようにする。依存解決の失敗が「SBOM が
変わった」と区別できない偽アラームになるのを避ける。**pin の読み取りも import ではなく
``ast`` で行う**（定数の値だけが要るので、モジュールを実行する必要はない）。

**手で書いた在庫表は腐る**（#2061 の学び）。だから lockfile に載らない pin も
**ハードコードせず正本から読む**。読めなかったら黙って省略せず ``unresolved`` として
出力に残す —— 「SBOM に出ていない」と「SBOM が読めなかった」を区別できないと、
監査の器としては失格になる。

## 何を出荷集合とみなすか

| エコシステム | 出荷集合 | 根拠 |
|---|---|---|
| Python | 通常依存と ``windows-join`` の推移閉包 | 配布版に載る実行時依存だけを数える |
| npm（desktop） | ``dev`` でないもの | vite が ``dist/`` へ載せるのは prod のみ。dev は ``scope: excluded`` |
| Cargo | 全部 | ``Cargo.lock`` は dev-dependencies を区別しないうえ、tauri の build がリンクする |

"""

from __future__ import annotations

import argparse
import ast
import base64
import functools
import json
import re
import subprocess
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

#: CycloneDX の仕様版。``specVersion`` と ``$schema`` の両方に効く。
SPEC_VERSION = "1.6"

#: ``serialNumber`` を作る UUID v5 の namespace（#2160 の意思決定 1）。
#:
#: ⚠️ **一度決めたら変えない。** 変えると同じ commit・同じ build-kind から出る
#: ``serialNumber`` が変わり、既に配った SBOM と別文書に見える。
SBOM_SERIAL_NAMESPACE = uuid.UUID("4008fcbb-8e39-4916-ab2e-2c781826e43b")

#: 当社表記の正本（#2160 の意思決定 2）。``metadata.manufacturer``（BOM を作った組織）と
#: ``metadata.component.supplier``（成果物の提供者）の両方へ同じ値を入れる。
#:
#: **ここが正本である。** ``tauri.conf.json5`` にも ``pyproject.toml`` にも提供者の
#: フィールドが無く、読みに行く先が無い。綴りは GitHub org の表示名に合わせる。
#: ``authors``（手作業の BOM 向け）は出さない —— この BOM は自動生成である。
SUPPLIER: dict[str, Any] = {"name": "Stellar AIz", "url": ["https://www.stellar-aiz.com"]}

#: lockfile に載らない pin の在処。**値ではなく「どこを読むか」を書く**のが要点で、
#: pin を動かしたときに SBOM が黙って古い値を出し続ける事故を構造的に防ぐ。
#: ``kind`` は読み取り方（``py-const`` = Python の定数、``regex`` = 任意テキスト）。
NON_LOCKFILE_PINS: tuple[dict[str, Any], ...] = (
    {
        "name": "Node.js",
        "kind": "regex",
        "file": "scripts/doggies-desktop.spec",
        "pattern": r'PLAYWRIGHT_NODE = "([0-9.]+)"',
        "purl": "pkg:generic/nodejs@{version}",
        "licenses": ["MIT"],
        "note": "Windows 版 Playwright の第三者許諾文を driver/LICENSE に同梱する。",
    },
    {
        "name": "PortableGit",
        "kind": "regex",
        "file": ".github/workflows/desktop-release.yml",
        "pattern": r'\$asset = "PortableGit-([0-9.]+)-64-bit',
        "purl": "pkg:generic/portable-git@{version}",
        # **中身を台帳から展開する pin。** 1 component では実体（MSYS2 ユーザーランド）を
        # 表せないので、`_portable_git_bundle` が子の component と license を組み立てる。
        "bundle": "portable-git",
        "note": "Windows sidecar に同梱する git-bash（Bash tool が触る MSYS2 の閉包。約26MB。#1275 / #2161）",
    },
)

#: **PortableGit の同梱集合の正本**（#2129）。CI の 7z 展開（``desktop-release.yml`` /
#: ``desktop-sidecar-ci.yml``）と ``--refresh-portable-git`` が**同じこのファイル**を読む。
#: 片方だけが動くと「配っているのに申告に無い」が起きるので、集合の定義を 1 か所に寄せる。
PORTABLE_GIT_BUNDLE_LIST = REPO_ROOT / "scripts" / "portable-git-bundle.txt"


def read_portable_git_bundle_list(path: Path | None = None) -> tuple[list[str], list[str]]:
    """同梱リストを ``(include, exclude)`` に分けて読む。

    行頭 ``!`` が exclude、``#`` 行と空行は無視。CI の pwsh も同じ規則で 7z の
    ``-i@`` / ``-x@`` へ渡す（区切りは ``/`` で持ち、Windows 側で ``\\`` へ変換する）。
    """
    include: list[str] = []
    exclude: list[str] = []
    for line in (path or PORTABLE_GIT_BUNDLE_LIST).read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        (exclude if entry.startswith("!") else include).append(entry.removeprefix("!"))
    return include, exclude


#: 自社ビルドの同梱バイナリ。版は doggies 自身の commit に一致するので、
#: ``version`` は SBOM の metadata の commit を参照する。
OWN_BINARIES: tuple[dict[str, str], ...] = (
    {
        "name": "doggies-systap",
        "path": "rust/doggies-systap",
        "note": "Windows のシステム音声キャプチャ（WASAPI loopback）。PyInstaller が vendor/ から同梱（#1478）",
    },
    {
        "name": "doggies-shim",
        "path": "rust/doggies-shim",
        "note": "Windows の office shim（rhodopsin）の起動口（隣の .target に書いたコマンドを起動する）。"
        "PyInstaller が vendor/ から同梱（#2119）",
    },
    {
        "name": "doggies-speech",
        "path": "swift/doggies-speech",
        "note": "macOS 26+ の SpeechAnalyzer によるファイル転写（#1557）",
    },
    {
        "name": "doggies-rhodopsin",
        "path": "rust/doggies-rhodopsin",
        "note": "PPTX → PNG の描画 CLI（上流 stellar-aiz/rhodopsin を git の固定 rev で依存する wrapper。"
        "第三者 crate は rust/doggies-rhodopsin/Cargo.lock から数える）。PyInstaller が vendor/ から同梱（#2900）",
    },
)

# ---------------------------------------------------------------------------
# pin の読み取り（doggies を import せず ast / regex で値だけ取る）
# ---------------------------------------------------------------------------


def _assign_targets(node: ast.stmt) -> list[ast.expr]:
    """module 直下の代入文の左辺（``Assign`` / ``AnnAssign`` を同じに扱う）。"""
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, ast.AnnAssign):
        return [node.target]
    return []


def _py_const(path: Path, name: str) -> str | None:
    """Python ソースの module 直下にある ``name = "リテラル"`` の値。

    ``import`` しないのが要点。``ast`` なので依存も副作用も無く、定数が消えた・
    リテラルでなくなった場合は ``None`` を返して呼び出し側に ``unresolved`` を出させる。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    for node in tree.body:
        targets = _assign_targets(node)
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                value = getattr(node, "value", None)
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    return value.value
    return None


def _regex_const(path: Path, pattern: str) -> str | None:
    try:
        match = re.search(pattern, path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return match.group(1) if match else None


def _resolve_pin(spec: dict[str, Any]) -> str | None:
    path = REPO_ROOT / spec["file"]
    if spec["kind"] == "py-const":
        return _py_const(path, spec["const"])
    return _regex_const(path, spec["pattern"])


def _ggml_models() -> list[dict[str, Any]]:
    """``MODELS`` の各エントリ（name / url / file / size / license）を ast で読む。

    ``models/transcription.py`` の ``MODELS`` は ``ModelAsset(...)`` の dict リテラルなので、
    キーワード引数から欲しい値だけ取り出す。
    """
    path = REPO_ROOT / "src/doggies/models/transcription.py"
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except OSError:
        return []
    for node in tree.body:
        targets = _assign_targets(node)
        if not any(isinstance(t, ast.Name) and t.id == "MODELS" for t in targets):
            continue
        value = getattr(node, "value", None)
        if not isinstance(value, ast.Dict):
            return []
        out: list[dict[str, Any]] = []
        for key, call in zip(value.keys, value.values, strict=False):
            if not (isinstance(key, ast.Constant) and isinstance(call, ast.Call)):
                continue
            kwargs = {kw.arg: kw.value.value for kw in call.keywords if kw.arg and isinstance(kw.value, ast.Constant)}
            out.append({"key": key.value, **kwargs})
        return out
    return []


# ---------------------------------------------------------------------------
# ライセンス
# ---------------------------------------------------------------------------
#
# **lockfile が license を持つのは npm だけ**である（実測: `desktop/package-lock.json` は
# 573/573 が `license` を持つ。
# 一方 `uv.lock` と `Cargo.lock` は 0 件）。
#
# かつては足りない分を**ビルドホストの状態**から読んでいた（pypi は `importlib.metadata`、
# cargo は `~/.cargo/registry`）。その結果 **同じ commit から実行環境ごとに違う SBOM が出た**
# ——実測で interpreter を変えるだけで pypi の被覆が 79/82 と 62/82 に、`HOME` を空にすると
# cargo が 542/543 から 0/543 に振れた（#2127）。version と hash は正本から読んでいるのに
# license だけホストを見ている、という不整合だった。
#
# **いまは生成経路がホストを一切見ない。** 取得と生成を分ける:
#
# | | 取得（人の作業） | 生成（決定論） |
# |---|---|---|
# | npm | —— | lockfile の `license` |
# | pypi | `gen_sbom.py --refresh-licenses` が `importlib.metadata` から読んで台帳へ書く | 台帳 |
# | cargo | 同じコマンドが `~/.cargo/registry` から読んで台帳へ書く | 台帳 |
#
# 台帳は `scripts/license-ledger.json`（`LICENSE_LEDGER`）で、鍵は `name@version`。
# **版が動けば鍵が外れて `unknown` に落ちる**ので、pin を上げたときに台帳が黙って古い
# license を出し続ける事故が構造的に起きない（「手で書いた在庫表は腐る」#2061 への対処）。
#
# 読めなかったものは**キーごと落とさず `LicenseRef-doggies-unknown` として出す**。
# 「ライセンスが無い package」と「ライセンスを読めなかった」を読み手が区別できないと、
# 告知義務の器として失格になるし、検査が後者を前者と同一視して fail-open する（#2128）。
#
# ただし `own-build` / `external-requirement` / `runtime-resolved` と、`Cargo.lock` の
# workspace member（`checksum` を持たない自社 crate。#2160）には `licenses` を**出さない**。
# これらは「読めなかった」のではなく、第三者の license を doggies が言い直す対象ではない
# （自社成果物、または成果物に載らない要求の列挙）。区別を潰さないのが要点。

#: license の正本（#2127）。**生成経路が読むのはこのファイルだけ**で、ホストは見ない。
#: 更新は `gen_sbom.py --refresh-licenses`（人の作業）。
LICENSE_LEDGER = REPO_ROOT / "scripts" / "license-ledger.json"

#: 「読めなかった」ことを表す license。**`licenses` キーを落とす代わりにこれを出す。**
#: SPDX の `LicenseRef-` 字形に乗せてあるのは、既存の `LicenseRef-see-license-file` と
#: 同じ扱いで通したいため。
#:
#: ⚠️ **「厳密なバリデータが弾かない custom ref」ではなかった。** CycloneDX の
#: `license.id` は SPDX の id 一覧しか受け取らないので、`LicenseRef-` は字形が妥当でも
#: 弾かれる（#2160 の schema 検証で発覚）。だから `license.name` に置く（`_LICENSE_REF`）。
UNKNOWN_LICENSE = "LicenseRef-doggies-unknown"

#: ``UNKNOWN_LICENSE`` の CycloneDX 表現。**``license.name`` に置く**（``id`` は SPDX の
#: id 一覧しか受け取らない。#2160）。``component_licenses()`` が ``id`` / ``name`` /
#: ``expression`` を同じに畳むので、fail-closed の走査（#2128）は置き場所に依らず効く。
_UNKNOWN_LICENSES: list[dict[str, Any]] = [{"license": {"name": UNKNOWN_LICENSE}}]

#: 台帳の `source`（どの機構で取れた値か）。**値そのものと同じくらい出所が要る** ——
#: ホストから機械で読んだ値と、人が registry の API を見て書いた値は信頼の質が違う。
LICENSE_SOURCE_PYPI_METADATA = "importlib.metadata"
LICENSE_SOURCE_CARGO_REGISTRY = "cargo-registry"
#: git 依存の checkout（``~/.cargo/git/checkouts``）の ``Cargo.toml`` から読んだ（#2900）。
LICENSE_SOURCE_CARGO_GIT = "cargo-git-checkout"
LICENSE_SOURCE_PYPI_JSON = "pypi-json"


#: 自由文で書かれた license を SPDX 式へ寄せる別名表。**推測で広げない** ——
#: 実測で出てきた綴りだけを入れる（`pyinstaller` の Trove classifier 由来の
#: `GNU General Public License v2 (GPLv2)` 等）。表に無い自由文は `license.name` へ
#: 逃がし、`id` / `expression` には入れない（厳密な SPDX バリデータが弾くため）。
_LICENSE_ALIASES: dict[str, str] = {
    "MIT/Apache-2.0": "MIT OR Apache-2.0",
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-3-Clause",
    "MIT License": "MIT",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "GNU Library or Lesser General Public License (LGPL)": "LGPL-3.0-or-later",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Python Software Foundation License": "PSF-2.0",
    # `pywin32` の `License:` フィールドの実測値（pypi.org の JSON API で確認）。
    # 3 文字なので `_SPDX_ID` を素通りしてしまい、放っておくと `license.id: "PSF"` という
    # **存在しない SPDX id** が出る。Windows で `--refresh-licenses` を回した瞬間に踏むので
    # 先に塞ぐ（#2127）。
    "PSF": "PSF-2.0",
    # `defusedxml` の `License:` フィールドの実測値。`PSF` と同じ罠で、放っておくと
    # `license.id: "PSFL"` という**存在しない SPDX id** が出る（#2160 の schema 検証で発覚）。
    "PSFL": "PSF-2.0",
    # MSYS2 の pacman DB の旧書式（実測。`spdx:` 接頭辞が無い綴りだけがここに来る。#2129）。
    # **曖昧なものは足さない** —— `GPL` 単独・`LGPL` 単独・`BSD`・`Apache`・`custom` は
    # 版や条項が決まらないので `license.name` へ逃がす（#2160 と同じ規則）。
    "GPL3": "GPL-3.0-or-later",
    "GPL3+": "GPL-3.0-or-later",
    "LGPL3": "LGPL-3.0-or-later",
    # MSYS2 / Arch の旧識別子（実測。新しい PKGBUILD は `spdx:Artistic-1.0-Perl` と綴る。#2160）。
    "PerlArtistic": "Artistic-1.0-Perl",
    # 素の綴りが正確な SPDX id と一致するもの（推測ではなく同一）。`spdx:` 接頭辞の有無で
    # 同じ license が id と name に分かれるのを防ぐ。
    "MIT": "MIT",
    "BSD-2-Clause": "BSD-2-Clause",
    # cargo の旧慣習 `A/B` は **OR**（選択）である（実測。#2160）。crates.io は SPDX 式を
    # 推奨するが、古い crate は区切りにスラッシュを使う。空白入りの綴りも実在する。
    "Apache-2.0/MIT": "Apache-2.0 OR MIT",
    "Apache-2.0 / MIT": "Apache-2.0 OR MIT",
    "BSD-3-Clause/MIT": "BSD-3-Clause OR MIT",
    "Unlicense/MIT": "Unlicense OR MIT",
    # pypi の `License:` フィールド / Trove classifier の綴り違い（実測。#2160）。
    "Apache 2.0": "Apache-2.0",
    "Apache License 2.0": "Apache-2.0",
    "Apache License v2.0": "Apache-2.0",
    "3-Clause BSD License": "BSD-3-Clause",
    # `pypdfium2` の `License:` フィールドの実測値（5.13.0。#2119）。README は本体を
    # 「Apache-2.0 / BSD-3-Clause」、同梱の PDFium を BSD-style と書く。選択（OR）とは読まず、
    # **両方の義務を負う AND** に寄せる（安全側）。「dependency licenses」= PDFium が同梱する
    # 第三者部品（freetype / icu / libjpeg-turbo 等。wheel の ``dist-info/licenses/data/*/BUILD_LICENSES/``）
    # は pip の metadata に現れないので、ここでは数えられない。Pillow（``MIT-CMU``）が同梱する
    # libjpeg 等を数えていないのと同じ限界で、copyleft は 1 本も含まれない（2026-10-01 に 17 本を確認）。
    "BSD-3-Clause, Apache-2.0, dependency licenses": "BSD-3-Clause AND Apache-2.0",
}

#: SPDX id として通す字形（英数・ドット・ハイフン・プラス・コロンのみ）。
_SPDX_ID = re.compile(r"^[A-Za-z0-9.+:-]+$")

#: 同じ字形を**式の中から拾う**ための版（``_expression_ids``。#2096）。アンカーの有無だけの
#: 違いなので、id の定義が 2 つに割れないよう隣に置く。
_SPDX_ID_TOKEN = re.compile(r"[A-Za-z0-9.+:-]+")

#: **`LicenseRef-` は `license.id` に入れられない**（#2160）。SPDX の式としては妥当な
#: 字形だが、CycloneDX の `license.id` は SPDX の id 一覧（`spdx.schema.json` の enum）
#: だけを受け取るので、schema 検証で弾かれる。実測で `LicenseRef-doggies-unknown` /
#: `LicenseRef-Sqlite` / `LicenseRef-OpenSSH` の 3 種が該当した。
#: `license.name`（SPDX で表せない license のための場所）へ逃がす。
_LICENSE_REF = "LicenseRef-"


def _cdx_license(raw: str | None) -> list[dict[str, Any]]:
    """license 文字列を CycloneDX の `licenses` へ。**3 つを使い分ける。**

    | 入力 | 出力 | 理由 |
    |---|---|---|
    | 単一の SPDX id（`MIT`） | `license.id` | 標準の識別子 |
    | SPDX 式（`MIT OR Apache-2.0`） | `expression` | `id` に入れると仕様違反 |
    | 自由文（`Apache Software License`）・`LicenseRef-*` | `license.name` | **`id` に入れると嘘の識別子になる** |

    最後の使い分けが要点。初版は自由文もまとめて `id` / `expression` へ入れていたが、
    厳密な SPDX バリデータは弾く（実測で 27 件が該当した）。`name` は CycloneDX が
    「SPDX で表せない license」のために用意しているフィールドで、そこへ逃がすのが正しい。
    """
    value = (raw or "").strip()
    if not value:
        return []
    value = _LICENSE_ALIASES.get(value, value)
    if any(token in value for token in (" OR ", " AND ", " WITH ")):
        return [{"expression": value}]
    if _SPDX_ID.match(value) and not value.startswith(_LICENSE_REF):
        return [{"license": {"id": value}}]
    return [{"license": {"name": value}}]


def _load_ledger(path: Path) -> dict[str, Any]:
    """台帳 JSON を読む。読めなければ空（**黙って古い値を使わない**）。

    `$` で始まる最上位キーは台帳自身の説明なので飛ばす（JSON に注釈を書く器が無いため、
    `$comment` を慣例として使っている）。license の台帳（#2127）と PortableGit の台帳
    （#2129）が同じ不変則を共有する。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {key: value for key, value in data.items() if not key.startswith("$")}


def _load_license_ledger(path: Path | None = None) -> dict[str, dict[str, dict[str, str]]]:
    """license の台帳を読む（ecosystem → `name@version` → 値）。"""
    entries = _load_ledger(path or LICENSE_LEDGER)
    return {eco: values for eco, values in entries.items() if isinstance(values, dict)}


def _ledger_license(
    ledger: dict[str, dict[str, dict[str, str]]], ecosystem: str, name: str, version: str
) -> tuple[str | None, str]:
    """台帳から `(license, source)` を引く。**取れなければ理由を `source` に残す。**

    鍵は `name@version` なので、版が動けば必ず外れる。外れたことを `unresolved（...）` と
    して出すので、`doggies:license-source` を見れば「台帳が古い」と分かる。
    """
    entry = (ledger.get(ecosystem) or {}).get(f"{name}@{version}")
    if not isinstance(entry, dict):
        return None, f"unresolved（{LICENSE_LEDGER.name} に {ecosystem} の {name}@{version} が無い）"
    value = str(entry.get("license") or "").strip()
    if not value:
        return None, f"unresolved（台帳に項目はあるが license が空。source={entry.get('source') or '?'}）"
    return value, str(entry.get("source") or "?")


def _pypi_license(name: str) -> str | None:
    """install 済み dist の metadata から license を引く（無ければ `None`）。

    **これは `--refresh-licenses`（人の作業）専用の読み取り器で、生成経路は呼ばない。**
    ここを生成から呼ぶと SBOM が実行環境で変わる（#2127）。

    `License-Expression`（PEP 639）を優先し、無ければ旧 `License`、最後に
    Trove classifier から拾う。`importlib.metadata` は stdlib なので依存は増えない。
    """
    from importlib.metadata import PackageNotFoundError, metadata

    try:
        meta = metadata(name)
    except PackageNotFoundError:
        return None
    if value := (meta.get("License-Expression") or "").strip():
        return value
    if (value := (meta.get("License") or "").strip()) and "\n" not in value and len(value) < 120:
        return value
    for classifier in meta.get_all("Classifier") or []:
        if classifier.startswith("License :: OSI Approved :: "):
            return classifier.removeprefix("License :: OSI Approved :: ")
    return None


def _cargo_registry_roots() -> list[Path]:
    return sorted((Path.home() / ".cargo" / "registry" / "src").glob("*")) if Path.home().exists() else []


def _cargo_git_checkout_roots() -> list[Path]:
    return sorted((Path.home() / ".cargo" / "git" / "checkouts").glob("*/*")) if Path.home().exists() else []


@functools.cache
def _cargo_git_checkout_index(root: Path) -> dict[tuple[str, str], str | None]:
    """checkout 1 つの ``{(name, version): license}``（workspace の crate を 1 回の走査で全部引く）。"""
    index: dict[tuple[str, str], str | None] = {}
    for manifest in sorted(root.rglob("Cargo.toml")):
        package = _read_manifest_package(manifest)
        if package.get("name") and package.get("version"):
            index[(str(package["name"]), str(package["version"]))] = _manifest_license(package)
    return index


def _cargo_git_license(name: str, version: str, source: str) -> str | None:
    """git 依存（``git+<url>?rev=…#<sha>``）の checkout（``~/.cargo/git/checkouts``）から license を引く（#2900）。

    checkout の dir 名は ``<repo>-<hash>/<sha の先頭 7 桁>``。``--refresh-licenses`` 専用（生成経路は呼ばない）。
    """
    sha = source.rsplit("#", 1)[-1][:7] if "#" in source else ""
    for root in _cargo_git_checkout_roots():
        if sha and root.name == sha and (value := _cargo_git_checkout_index(root).get((name, version))):
            return value
    return None


def _cargo_license(name: str, version: str) -> str | None:
    """crates.io の registry キャッシュにある `Cargo.toml` から license を引く。

    `Cargo.lock` は license を持たないので、展開済みの crate source を見る以外に
    ネットワーク無しで知る方法が無い（`cargo metadata` は cargo の実行が要る）。

    **これは `--refresh-licenses`（人の作業）専用の読み取り器で、生成経路は呼ばない。**
    実測で `HOME` を空にすると 542/543 → 0/543 まで落ちた（#2127）。
    """
    for root in _cargo_registry_roots():
        manifest = root / f"{name}-{version}" / "Cargo.toml"
        if manifest.is_file():
            return _manifest_license(_read_manifest_package(manifest))
    return None


def _read_manifest_package(manifest: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(manifest.read_text(encoding="utf-8")).get("package", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _manifest_license(package: dict[str, Any]) -> str | None:
    """``[package]`` の license。本文ファイルで示す crate（SPDX id が無い）は id を捏造せずその事実を返す。"""
    if value := package.get("license"):
        return str(value)
    if package.get("license-file"):
        return "LicenseRef-see-license-file"
    return None


# ---------------------------------------------------------------------------
# PortableGit（同梱している MSYS2 ユーザーランド）の台帳
# ---------------------------------------------------------------------------
#
# **同梱しているのは git ではない。** #1275 が入れたのは Bash tool の実行基盤で、実体は
# Git for Windows 由来の MSYS2 ユーザーランド（bash・coreutils・perl・openssh…）である。
# SBOM 上は 1 component「PortableGit」で license 不明だったため、GPL-3.0-or-later を
# 100 件以上配っているのに copyleft ゲート（#2128）に掛からなかった（#2129）。
#
# | | 取得（人の作業） | 生成（決定論） |
# |---|---|---|
# | PortableGit | ``--refresh-portable-git`` が 7z の一覧と MSYS2 の pacman DB を突き合わせる | 台帳 |
#
# 鍵は ``PortableGit@<version>`` で、pin（workflow の ``$asset``）が上がれば鍵が外れて
# ``unresolved`` に落ちる（#2127 と同じ構造。黙って古い一覧を出し続けない）。
#
# **一覧（``etc/package-versions.txt``）は実体より広い。** ``libdb``（AGPL-3.0-or-later）は
# 一覧に在るが DLL を同梱していない。だから**ファイル一覧を真とし**、出荷ファイルを 1 つも
# 持たないパッケージは ``dropped`` へ理由つきで落とす。逆に file → package を引けなかった
# 出荷ファイルは ``unresolved_files`` に名前で残す（合計が合わなくなるのを防ぐ）。

#: PortableGit 同梱物の正本（#2129）。**生成経路が読むのはこのファイルだけ。**
PORTABLE_GIT_INVENTORY = REPO_ROOT / "scripts" / "portable-git-inventory.json"

#: MSYS2 の pacman DB。``msys.db`` が ``%LICENSE%``、``msys.files`` が ``%FILES%`` を持つ。
MSYS2_DB_URL = "https://repo.msys2.org/msys/x86_64/msys.db"
MSYS2_FILES_URL = "https://repo.msys2.org/msys/x86_64/msys.files"

#: PortableGit の配布物。版（``2.55.0.3``）から tag（``v2.55.0.windows.3``）を組む。
PORTABLE_GIT_RELEASE_URL = "https://github.com/git-for-windows/git/releases/download/{tag}/{asset}"

#: MSYS2 の source tarball（GPL v3 §6(d) の Corresponding Source。#2096）。
MSYS2_SOURCE_URL = "https://repo.msys2.org/msys/sources/{name}-{version}.src.tar.zst"

#: **split package の元パッケージ名**。MSYS2 の source repo は pkgbase 単位なので、
#: ``libintl`` のような subpackage はそのままの名前では引けない（実測で 4 件が該当）。
#: 表に無い名前はそのまま使う。
MSYS2_SOURCE_PACKAGES: dict[str, str] = {
    "gcc-libs": "gcc",
    "libintl": "gettext",
    "libpcre": "pcre",
    "libreadline": "readline",
}

#: **pacman DB が版を申告していない license を、人が上流で確認して SPDX id へ寄せる表**（#2096）。
#:
#: ``msys.db`` の ``%LICENSE%`` には ``GPL`` / ``LGPL`` / ``BSD`` という版も条項も決まらない
#: 綴りが実在し、``_msys2_licenses()`` はそれを推測せず ``license.name`` へ逃がす（#2160）。
#: 正しい判断だが、**本文を同梱できない**（どの本文か決まらない）ので告知の器として穴が残る。
#:
#: だから人が上流の PKGBUILD を読んで確定させ、**確認元 URL と確認日つきで**ここに書く。
#: 値は上流の宣言そのままで、doggies は狭めない（``libiconv`` の ``GPL-3.0-only AND
#: LGPL-2.1-only`` を「実際に配るのはライブラリだから LGPL だけ」と読み替えたりしない）。
#:
#: **台帳（``portable-git-inventory.json``）ではなくここに置く**のは、台帳が
#: ``--refresh-portable-git`` で丸ごと書き直されるため —— 台帳に手で書いた値は次の refresh で
#: 黙って消える（#2061 の「手で書いた在庫表は腐る」）。台帳は msys.db の申告そのままに保ち、
#: 人の判断はこの表に集める。鍵が ``name@version`` なので、**版が上がれば override が外れて
#: 自由文に戻り、本文の無い license として生成が落ちる**（fail-closed）。
MSYS2_LICENSE_OVERRIDES: dict[str, dict[str, str]] = {
    "libiconv@1.19-1": {
        "license": "GPL-3.0-only AND LGPL-2.1-only",
        "source": "https://github.com/msys2/MSYS2-packages/blob/21bfc351a0c20d4f7dd2c564456d99ed69395a18/libiconv/PKGBUILD#L12",
        "confirmed": "2026-09-17",
    },
    "libintl@0.22.5-1": {
        # gettext の split package。pkgbase は GPL-3.0-or-later AND LGPL-2.1-or-later だが、
        # `package_libintl()` が subpackage の license を LGPL-2.1-or-later に上書きしている。
        "license": "LGPL-2.1-or-later",
        "source": "https://github.com/msys2/MSYS2-packages/blob/24db315ff3601c2b69f3e348a48a3eff2e7380c3/gettext/PKGBUILD#L168",
        "confirmed": "2026-09-17",
    },
    "libpcre@8.45-5": {
        "license": "BSD-3-Clause",
        "source": "https://github.com/msys2/MSYS2-packages/blob/21bfc351a0c20d4f7dd2c564456d99ed69395a18/pcre/PKGBUILD#L15",
        "confirmed": "2026-09-17",
    },
    "libreadline@8.3.003-1": {
        "license": "GPL-3.0-or-later",
        "source": "https://github.com/msys2/MSYS2-packages/blob/b3a8587ca11b798f4d6282e764555d315810c257/readline/PKGBUILD#L17",
        "confirmed": "2026-09-17",
    },
}

#: ``7z l -ba`` の 1 行（``日付 時刻 属性 サイズ [圧縮後] 名前``）。solid 7z では圧縮後が
#: 空になる行が多いので、その列は省略可として読む。
_SEVEN_ZIP_ENTRY = re.compile(r"^(\S+)\s+(\S+)\s+(\S{5})\s+(\d+)\s+(?:\d+\s+)?(\S.*)$")

#: pacman DB のディレクトリ名（``<name>-<pkgver>-<pkgrel>``）。名前にもハイフンが入る
#: （``perl-HTTP-Message-7.00-1``）ので、**末尾から**版とリリースを剥がす。
_PKG_DIR = re.compile(r"(.+)-[0-9][^-]*-[0-9]+")


def _msys2_section(text: str, key: str) -> list[str]:
    """pacman DB の ``desc`` / ``files`` から 1 セクションの行を取り出す。"""
    body: list[str] = []
    capturing = False
    for line in text.splitlines():
        if line.strip() == key:
            capturing = True
            continue
        if capturing:
            if not line.strip():
                break
            body.append(line.strip())
    return body


def _parse_7z_listing(listing: str) -> dict[str, int]:
    """``7z l -ba`` の出力を ``ファイル名 → バイト数`` へ（ディレクトリは落とす）。"""
    entries: dict[str, int] = {}
    for line in listing.splitlines():
        match = _SEVEN_ZIP_ENTRY.match(line)
        if match and not match.group(3).startswith("D"):
            entries[match.group(5)] = int(match.group(4))
    return entries


def _is_bundled(name: str, include: list[str], exclude: list[str]) -> bool:
    """同梱リストの include / exclude 判定（7z の ``-i@`` / ``-x@`` と同じ意味）。"""

    def covers(entry: str) -> bool:
        return name == entry or name.startswith(f"{entry}/")

    return any(covers(entry) for entry in include) and not any(covers(entry) for entry in exclude)


def _index_package_dirs(directories: dict[str, str]) -> dict[str, list[str]]:
    """pacman DB を ``パッケージ名 → ディレクトリ（版の昇順）`` に畳む。

    DB は 800 件あるので、**パッケージごとに走査し直さない**ための索引。
    """
    index: dict[str, list[str]] = {}
    for directory in directories:
        if match := _PKG_DIR.fullmatch(directory):
            index.setdefault(match.group(1), []).append(directory)
    return {name: sorted(found) for name, found in index.items()}


def _pick_package_dir(name: str, version: str, index: dict[str, list[str]]) -> tuple[str | None, bool]:
    """pacman DB の該当ディレクトリと、それが**同梱と同じ版か**を返す。

    ``msys.db`` は常に最新版なので、git-for-windows のビルド（例 ``libcbor 0.11.0-1``）と
    ズレることがある。license はパッケージ単位で安定しているので名前で引き、**ズレたことを
    ``license_source`` に残す**（意思決定 7）。
    """
    found = index.get(name) or []
    exact = f"{name}-{version}"
    if exact in found:
        return exact, True
    return (found[-1], False) if found else (None, False)


def _msys2_licenses(values: list[str]) -> tuple[list[str], list[str]]:
    """``%LICENSE%`` の行を ``(SPDX, 自由文)`` に分ける。**推測で SPDX に寄せない。**

    ``msys.db`` は新書式（``spdx:GPL-3.0-or-later``）と旧書式（``GPL3`` / ``custom``）が
    混在する。**``spdx:`` 接頭辞が付いているか、``_LICENSE_ALIASES`` に在る綴りだけを SPDX
    として扱う**のが要点で、字形だけで判定すると ``GPL`` や ``custom`` が
    ``^[A-Za-z0-9.+:-]+$`` を素通りして**存在しない SPDX id** になる（``PSF`` と同じ罠）。
    寄らないものは ``license.name`` へ逃がす（#2160 と同じ規則）。
    """
    spdx: list[str] = []
    freeform: list[str] = []
    for raw in values:
        # 末尾のカンマは DB 側の打ち間違い（実測 `spdx:Artistic-1.0-Perl,`）。句読点の
        # 除去であって license の推測ではない。
        value = raw.strip().rstrip(",").strip()
        if not value:
            continue
        if value.startswith("spdx:"):
            spdx.append(value.removeprefix("spdx:"))
        elif value in _LICENSE_ALIASES:
            spdx.append(_LICENSE_ALIASES[value])
        else:
            freeform.append(value)
    return spdx, freeform


def _msys2_file_owners(
    candidates: dict[str, str], files_by_dir: dict[str, str], index: dict[str, list[str]]
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, tuple[str | None, bool]]]:
    """``msys.files`` から ``(ファイル→パッケージ, パッケージ→ファイル, 引いた DB の場所)``。

    3 つ目は ``名前 → (ディレクトリ, 同梱と同じ版か)``。落とす理由を書くときに使い回す
    （同じ引き直しを 2 度やらない）。
    """
    owner: dict[str, str] = {}
    owned: dict[str, set[str]] = {}
    located: dict[str, tuple[str | None, bool]] = {}
    for name, pkgver in candidates.items():
        directory, exact = _pick_package_dir(name, pkgver, index)
        located[name] = (directory, exact)
        if not directory:
            continue
        for path in _msys2_section(files_by_dir[directory], "%FILES%"):
            if path.endswith("/"):
                continue
            owner.setdefault(path, name)
            owned.setdefault(name, set()).add(path)
    return owner, owned, located


def _msys2_package_record(
    name: str,
    pkgver: str,
    files: list[str],
    shipped: dict[str, int],
    desc_by_dir: dict[str, str],
    index: dict[str, list[str]],
) -> dict[str, Any]:
    """台帳に載せる 1 パッケージ。**ファイル名は全列挙せず件数とサイズだけ持つ。**"""
    directory, exact = _pick_package_dir(name, pkgver, index)
    spdx, freeform = _msys2_licenses(_msys2_section(desc_by_dir[directory], "%LICENSE%") if directory else [])
    source = f"msys.db {directory} %LICENSE%" if directory else "unresolved（msys.db に項目が無い）"
    if directory and not exact:
        source += f"（同梱は {pkgver}。版ズレ）"
    src = MSYS2_SOURCE_PACKAGES.get(name, name)
    return {
        "name": name,
        "version": pkgver,
        "licenses": spdx,
        "license_names": freeform,
        "license_source": source,
        "files": len(files),
        "size_bytes": sum(shipped[path] for path in files),
        # GPL v3 §6(d) の Corresponding Source（#2096）。**配っている版そのもの**の source
        # tarball を指す。`sha256` は `refresh_portable_git_inventory()` が実際に取得して
        # 埋める（ここは純関数なのでネットワークを見ない）。
        "source_package": src,
        "source_url": MSYS2_SOURCE_URL.format(name=src, version=pkgver),
        "source_sha256": "",
        # #2096 の入力。同梱の LICENSE.txt は git の GPL-2.0 本文で、bash / coreutils の
        # GPL-3.0 本文は入っていない（閉包の 17 件で本文が在るのは実測 2 件だけ。#2161）。
        "has_license_text": any(path.startswith(f"usr/share/licenses/{name}/") for path in files),
    }


def _msys2_dropped_reason(directory: str | None, exact: bool) -> str:
    """出荷ファイルを持たないパッケージを落とす理由（**値ではなく理由を残す**）。"""
    if exact:
        return "出荷ファイル 0（package-versions.txt に在るが実体が無い）"
    return (
        f"出荷ファイル 0（msys.files は {directory} で版がズレており file→package を引けない。"
        "実体を同梱していれば unresolved_files に名前で出る）"
    )


def build_portable_git_inventory(
    *,
    archive_sha256: str,
    asset_url: str,
    listing: str,
    package_versions: str,
    desc_by_dir: dict[str, str],
    files_by_dir: dict[str, str],
    fetched: str,
    bundle: tuple[list[str], list[str]] | None = None,
) -> dict[str, Any]:
    """突き合わせの本体（**ネットワークもホストも見ない純関数**）。

    ``--refresh-portable-git`` が取得したものを渡し、fixture からも同じ経路で組める
    ようにしてある（検査がネットワークに依存しないための切り出し）。
    """
    include, exclude = bundle or read_portable_git_bundle_list()
    shipped = {name: size for name, size in _parse_7z_listing(listing).items() if _is_bundled(name, include, exclude)}

    candidates = {}
    for line in package_versions.splitlines():
        parts = line.split()
        if len(parts) == 2 and not parts[0].startswith("mingw-w64-"):
            candidates[parts[0]] = parts[1]

    # 索引は DB ごとに 1 回だけ作る（800 件をパッケージごとに走査し直さない）。
    desc_index = _index_package_dirs(desc_by_dir)
    owner, owned, located = _msys2_file_owners(candidates, files_by_dir, _index_package_dirs(files_by_dir))

    packages: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for name, pkgver in sorted(candidates.items()):
        files = sorted(path for path in owned.get(name, ()) if path in shipped)
        if files:
            packages.append(_msys2_package_record(name, pkgver, files, shipped, desc_by_dir, desc_index))
            continue
        dropped.append({"name": name, "version": pkgver, "reason": _msys2_dropped_reason(*located[name])})

    return {
        "asset_url": asset_url,
        "archive_sha256": archive_sha256,
        "bundle_list": PORTABLE_GIT_BUNDLE_LIST.relative_to(REPO_ROOT).as_posix(),
        "msys_db": {"url": MSYS2_DB_URL, "fetched": fetched},
        "shipped_files": len(shipped),
        "shipped_bytes": sum(shipped.values()),
        "packages": packages,
        "dropped": dropped,
        # file → package を引けなかった出荷ファイル（git-for-windows 独自の `usr/bin/vi` 等）。
        # **件数の合計がここで閉じる**ので、CI の展開結果と突き合わせられる（AC-8）。
        "unresolved_files": sorted(path for path in shipped if path not in owner),
    }


def _load_portable_git_inventory(path: Path | None = None) -> dict[str, Any]:
    """PortableGit の台帳を読む（鍵は ``PortableGit@<version>``）。"""
    return _load_ledger(path or PORTABLE_GIT_INVENTORY)


# ---------------------------------------------------------------------------
# lockfile の解析
# ---------------------------------------------------------------------------


def _module_value(path: Path, name: str) -> ast.expr | None:
    """module 直下の ``name = ...`` の右辺（ast）。読めなければ ``None``。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    for node in tree.body:
        if any(isinstance(t, ast.Name) and t.id == name for t in _assign_targets(node)):
            return getattr(node, "value", None)
    return None


def _default_model_keys() -> set[str]:
    """取得対象の宣言を本体の import なしで読む。"""
    path = REPO_ROOT / "src/doggies/models/transcription.py"
    ids = _module_value(path, "STANDARD_MODEL_IDS")
    bundles = _module_value(path, "MODEL_BUNDLES")
    if not isinstance(ids, ast.Tuple) or not isinstance(bundles, ast.Dict):
        return set()
    groups = {ast.literal_eval(k): v for k, v in zip(bundles.keys, bundles.values, strict=True) if k}
    keys: set[str] = set()
    for name in ast.literal_eval(ids):
        bundle = groups.get(name)
        if not isinstance(bundle, ast.Call):
            return set()
        files = next((kw.value for kw in bundle.keywords if kw.arg == "files"), None)
        if not isinstance(files, ast.Tuple) or not files.elts:
            return set()
        keys.update(ast.literal_eval(files))
    return keys


#: 出荷集合のエントリへ合成して足す鍵（``uv.lock`` の schema には無い。``:`` で衝突しない）。
#: そのエントリが集合に入った理由の marker —— エントリ自身の ``resolution-markers`` と、
#: 辿ってきた辺に付いた ``marker`` —— を名前で残す（原則 5）。
MARKERS_KEY = "doggies:markers"


def _shipped_python_packages() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """``uv.lock`` の出荷集合（``name@version`` → lockfile の package エントリ）と統計。

    **``--refresh-licenses`` と生成が同じ集合を見る**ための切り出し。台帳が生成経路の
    見る鍵と違う集合で作られると、片方にしか無い項目が静かに `unknown` になる。

    **鍵が ``name@version`` なのは、``uv.lock`` が同じ名前を複数回持つから。** uv は解決を
    fork することがあり、その場合 ``resolution-markers`` の違う同名エントリが並ぶ。実測では
    ``onnxruntime`` が 1.26.0（``sys_platform != 'win32'``）と 1.20.1（``sys_platform ==
    'win32'``）の 2 エントリで、**win32 側だけが ``coloredlogs`` と ``sympy`` を依存に持つ**。
    初版は ``{p["name"]: p}`` と名前で dict にしていたので後勝ちで 1.20.1 が消え、Windows
    sidecar に入っている 6 件（onnxruntime 1.20.1 / coloredlogs / humanfriendly /
    pyreadline3 / sympy / mpmath）が SBOM・週次スキャン・license 台帳から丸ごと抜けていた。
    ``--diff-bundle`` が run 35048498848（job 104643503216）で方向 1 に 3 件出して見つけた。

    **platform で集合を分けない。** どの fork の辺も辿り、出てきたものは全部 ``required`` に
    する。過大申告は license と脆弱性の観点で安全側で、片方の OS の配布物に入っているものを
    「別 OS だから」と落とすのは申告漏れになる。どの marker で入ったかは ``MARKERS_KEY`` に残す。
    """
    data = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    by_name: dict[str, list[tuple[str, str]]] = {}
    for package in data.get("package", []):
        key = (package["name"], package.get("version", ""))
        entries[key] = package
        by_name.setdefault(package["name"], []).append(key)
    roots = [p for p in entries.values() if "editable" in (p.get("source") or {})]
    if not roots:
        return {}, {"error": "uv.lock に editable な root package が無い"}
    root = roots[0]

    # 出荷する windows-join だけを辿る。初版は `build` を入れていたが、これは誤りだった ——
    # `uv sync --extra build` は「どうビルドするか」で、`build` の中身（pyinstaller と
    # その依存）は**ビルドツールであって成果物には同梱されない**。出荷集合に入れると
    # pyinstaller（GPLv2 + 例外条項）が「配布物に入っている」と嘘の申告になる。
    #
    # **ただし依存が要求する extra は辿る。** root の extra（``build`` 等）とは別物で、
    # 依存の辺に付いた ``extra``（例 ``mcp`` → ``pyjwt[crypto]``）は、その依存が実行時に
    # 要求する中身である。uv.lock はその中身を辺ではなく依存先の ``optional-dependencies``
    # に置くので、``dependencies`` だけを辿ると ``cryptography`` 等が静かに抜ける
    # （実測: 82 → 87 件。sidecar には cryptography が同梱されているのに SBOM とスキャンに無かった）。
    def edges(items: list[dict[str, Any]]) -> list[tuple[str, tuple[str, ...], str | None]]:
        return [(d["name"], tuple(d.get("extra", ())), d.get("marker")) for d in items]

    markers: dict[tuple[str, str], set[str]] = {}
    visited: set[tuple[tuple[str, str], tuple[str, ...]]] = set()
    optional = root.get("optional-dependencies", {})
    queue = edges(root.get("dependencies", [])) + edges(optional.get("windows-join", []))
    while queue:
        name, extras, marker = queue.pop()
        # **同名の全エントリを辿る。** fork のどれが効くかは install 先の platform と
        # interpreter で決まり、lockfile だけでは決められない。全部入れて安全側に倒す。
        for key in by_name.get(name, []):
            seen = markers.setdefault(key, set())
            # **エントリ自身の ``resolution-markers`` が在ればそれが正本。** fork した同名の
            # エントリは辺を共有する（親は両 fork へ辺を張る）ので、辺の marker を混ぜると
            # win32 側のエントリに「非 win32」が付いて読み手を誤らせる。
            if own := entries[key].get("resolution-markers"):
                seen.update(own)
            elif marker:
                seen.add(marker)
            if (key, extras) in visited:
                continue
            visited.add((key, extras))
            package = entries[key]
            queue += edges(package.get("dependencies", []))
            for extra in extras:
                queue += edges(package.get("optional-dependencies", {}).get(extra, []))

    forked = sorted({name for name, keys in by_name.items() if len([k for k in keys if k in markers]) > 1})
    stats = {
        "root": f"{root['name']} {root.get('version', '')}",
        "locked_total": len(entries),
        "shipped": len(markers),
        "forked": forked,
        "excluded_extras": sorted(optional.keys() - {"windows-join"}),
    }
    shipped = {
        f"{name}@{version}": {**entries[(name, version)], MARKERS_KEY: sorted(markers[(name, version)])}
        for name, version in sorted(markers)
    }
    return shipped, stats


def _python_components() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``uv.lock`` から出荷集合（prod の推移閉包）を組む。"""
    shipped_packages, stats = _shipped_python_packages()
    if not shipped_packages:
        return [], stats
    ledger = _load_license_ledger()

    components = []
    licensed = 0
    for pkg in shipped_packages.values():
        name, version = pkg["name"], pkg.get("version", "")
        license_value, license_source = _ledger_license(ledger, "pypi", name, version)
        licensed += bool(license_value)
        source = pkg.get("source") or {}
        hashes = []
        if sdist := pkg.get("sdist"):
            if h := sdist.get("hash"):
                hashes.append(h)
        for wheel in pkg.get("wheels", []) or []:
            if h := wheel.get("hash"):
                hashes.append(h)
        components.append(
            {
                "type": "library",
                "name": name,
                "version": version,
                "purl": f"pkg:pypi/{name}@{version}",
                "scope": "required",
                **_cdx_licenses_or_unknown(license_value),
                "hashes": _cdx_hashes(hashes[:1]),
                "properties": _props(
                    {
                        "doggies:ecosystem": "pypi",
                        "doggies:lockfile": "uv.lock",
                        "doggies:source": "git" if "git" in source else "registry",
                        "doggies:license-source": license_source,
                        # どの fork / marker の下で出荷集合に入ったか。同名で版違いの component が
                        # 2 つ並ぶとき、読み手がどちらがどの platform のものか分かる（原則 5）。
                        **({"doggies:resolution-markers": "; ".join(pkg[MARKERS_KEY])} if pkg[MARKERS_KEY] else {}),
                    }
                ),
            }
        )
    return components, {**stats, "licensed": licensed}


#: doggies が配布する platform（#1843 決定 1: macOS は常に slim / fat は Windows x64 のみ）。
#: npm の `os` / `cpu` フィールドはここに載らない platform 専用の package を指すことがあり
#: （実測で aix / android / freebsd 等 71 件）、それらは**どのビルドにも絶対に入らない**。
SHIPPED_OS = frozenset({"darwin", "win32"})


def _npm_scope(meta: dict[str, Any]) -> str:
    """npm package の scope。**「出荷されるか」を `os` / `cpu` で判定する。**

    初版は `dev` だけを見て残り全部を `required` にしていたが、これは過大申告だった ——
    `@img/sharp-libvips-linux-s390x` や `@esbuild/android-arm` は doggies の配布対象
    （macOS / Windows）に**絶対に入らない**のに `required` と申告していた。

    `os` を宣言していない package（純 JS）はどこでも動くので `required` のまま。
    """
    if meta.get("dev"):
        return "excluded"  # build-time のみ。配布物には載らない
    declared_os = meta.get("os") or []
    positive = {name for name in declared_os if not name.startswith("!")}
    if positive and not (positive & SHIPPED_OS):
        return "excluded"
    return "required"


def _npm_components(lockfile: str, *, include_dev: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """lockfile の npm package を component へ。"""
    data = json.loads((REPO_ROOT / lockfile).read_text(encoding="utf-8"))
    components, dev_count, licensed = [], 0, 0
    for path, meta in sorted((data.get("packages") or {}).items()):
        if not path:
            continue  # root（自分自身）
        name = path.split("node_modules/", 1)[-1]
        is_dev = bool(meta.get("dev"))
        dev_count += is_dev
        if is_dev and not include_dev:
            continue
        licensed += bool(meta.get("license"))
        components.append(
            {
                "type": "library",
                "name": name,
                "version": meta.get("version", ""),
                "purl": f"pkg:npm/{name}@{meta.get('version', '')}",
                **_cdx_licenses_or_unknown(meta.get("license")),
                # dev は build-time にしか要らず配布物へは載らない。落とすのではなく
                # scope で区別する（「SBOM に無い」と「出荷されない」は別の事実）。
                "scope": _npm_scope(meta),
                "hashes": _cdx_hashes([meta["integrity"]] if meta.get("integrity") else []),
                "properties": _props(
                    {
                        "doggies:ecosystem": "npm",
                        "doggies:lockfile": lockfile,
                        "doggies:license-source": (
                            "lockfile" if meta.get("license") else f"unresolved（{lockfile} に license が無い）"
                        ),
                        **({"doggies:cpu": ",".join(meta["cpu"])} if meta.get("cpu") else {}),
                        **({"doggies:os": ",".join(meta["os"])} if meta.get("os") else {}),
                    }
                ),
            }
        )
    return components, {
        "lockfile": lockfile,
        "total": len(data.get("packages", {})) - 1,
        "dev": dev_count,
        "licensed": licensed,
    }


CARGO_LOCKFILE = "desktop/src-tauri/Cargo.lock"
#: 出荷集合に数える ``Cargo.lock``。Tauri（desktop）と、同梱 rhodopsin の wrapper crate（#2900。
#: 上流を git の固定 rev で依存するので、第三者 crate はこの lockfile にしか現れない）。
CARGO_LOCKFILES: tuple[str, ...] = (CARGO_LOCKFILE, "rust/doggies-rhodopsin/Cargo.lock")


def _cargo_locked_packages() -> list[dict[str, Any]]:
    """全 ``Cargo.lock`` の package を名前順に。**``--refresh-licenses`` と生成で共有する。**

    同じ ``name@version`` が複数の lockfile に居れば 1 つに畳み、``lockfiles`` にその一覧を持たせる
    （SBOM の component は 1 つ。どの配布物に入るかは property で読める）。
    """
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for lockfile in CARGO_LOCKFILES:
        data = tomllib.loads((REPO_ROOT / lockfile).read_text(encoding="utf-8"))
        for pkg in data.get("package", []):
            key = (pkg["name"], pkg.get("version", ""))
            entry = merged.setdefault(key, {**pkg, "lockfiles": []})
            entry["lockfiles"].append(lockfile)
    return sorted(merged.values(), key=lambda p: (p["name"], p.get("version", "")))


def _cargo_source_kind(pkg: dict[str, Any]) -> str:
    """``registry``（crates.io。checksum あり）/ ``git``（固定 rev の git 依存）/ ``workspace``（自社 crate）。"""
    if pkg.get("checksum"):
        return "registry"
    if str(pkg.get("source", "")).startswith("git+"):
        return "git"
    return "workspace"


def _cargo_components() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ledger = _load_license_ledger()
    components, licensed, workspace = [], 0, 0
    for pkg in _cargo_locked_packages():
        version = pkg.get("version", "")
        # `checksum` を持たない package は registry 由来ではない。**workspace member**（= 自社 crate。
        # 実測で 543 件中 1 件の `doggies-desktop`）か、git の固定 rev で依存した crate（#2900 の
        # rhodopsin。license は checkout の Cargo.toml から台帳へ入れる）。third-party の license を
        # 言い直す対象ではないのは workspace member だけ。
        kind = _cargo_source_kind(pkg)
        third_party = kind != "workspace"
        workspace += not third_party
        license_value, license_source = _ledger_license(ledger, "cargo", pkg["name"], version)
        licensed += bool(license_value)
        if not third_party:
            # **自社 crate は own-build と同じ主体である。** 第三者の license を doggies が
            # 言い直す対象ではないので、`licenses` キーごと出さない（#2160 の意思決定 4）。
            # `unknown` を出すと「読めなかった」と同じ表現になり、`_license_gaps` が
            # 「台帳を埋めろ」と言い続ける —— 埋める先が無い穴を穴と呼ばない。
            # doggies 自身の配布条件を決める判断は SBOM の外（#2160 の非目標）。
            license_source = (
                f"{CARGO_LOCKFILE} の workspace member = 自社 crate（第三者 license を言い直す対象ではない）"
            )
        components.append(
            {
                "type": "library",
                "name": pkg["name"],
                "version": version,
                "purl": f"pkg:cargo/{pkg['name']}@{version}",
                "scope": "required",
                **(_cdx_licenses_or_unknown(license_value) if third_party else {}),
                "hashes": _cdx_hashes([f"sha256:{pkg['checksum']}"] if pkg.get("checksum") else []),
                # git 依存はどの rev が入ったかを ``source``（``git+<url>?rev=…#<sha>``）で名指しする。
                **({"externalReferences": [{"type": "vcs", "url": str(pkg["source"])}]} if kind == "git" else {}),
                "properties": _props(
                    {
                        "doggies:ecosystem": "cargo",
                        "doggies:lockfile": ", ".join(pkg["lockfiles"]),
                        "doggies:cargo-source": kind,
                        "doggies:license-source": license_source,
                    }
                ),
            }
        )
    return components, {
        "lockfile": ", ".join(CARGO_LOCKFILES),
        "total": len(components),
        "licensed": licensed,
        "workspace": workspace,
    }


# ---------------------------------------------------------------------------
# lockfile に載らないもの
# ---------------------------------------------------------------------------


def _component_prop(component: dict[str, Any], name: str) -> str | None:
    """component の property を 1 つ引く（無ければ ``None``）。"""
    return next((p["value"] for p in component.get("properties", []) if p["name"] == name), None)


def _msys2_resolved_licenses(package: dict[str, Any]) -> tuple[list[str], list[str]]:
    """台帳の ``(licenses, license_names)`` を、**生成時の別名表でもう一度ふるいに掛ける**。

    台帳（``portable-git-inventory.json``）の振り分けは ``--refresh-portable-git``（人の
    作業・ネットワーク）を回した時点の ``_LICENSE_ALIASES`` で決まっている。別名表に綴りを
    足しても、台帳を取り直すまで効かない —— それでは「別名表が唯一の正本」でなくなる。
    **別名表を足したら次の生成から効く**ようにここで寄せ直す（#2160）。

    呼び先が 2 か所（component の ``licenses`` と ``PortableGit`` 親の AND 式）あるので
    関数にする。片方だけ寄せると親子で申告が食い違う。

    別名表でも寄らない自由文（``GPL`` / ``LGPL`` / ``BSD``）は、人が上流で確認した
    ``MSYS2_LICENSE_OVERRIDES`` で置き換える（#2096）。**自由文が 1 つでも残ると本文を
    同梱できない**ので、告知の器としてはここが最後の関門になる。
    """
    spdx = list(package.get("licenses") or [])
    freeform: list[str] = []
    for value in package.get("license_names") or []:
        if alias := _LICENSE_ALIASES.get(value):
            spdx.append(alias)
        else:
            freeform.append(value)
    if freeform and (override := MSYS2_LICENSE_OVERRIDES.get(f"{package.get('name')}@{package.get('version')}")):
        # **自由文を捨てるのではなく置き換える。** 上流の宣言を人が読んだ結果なので、
        # 出所（URL と確認日）は `_msys2_license_source()` が SBOM に残す。
        spdx.append(override["license"])
        freeform = []
    return spdx, freeform


def _msys2_license_source(package: dict[str, Any]) -> str:
    """license をどこから知ったか（``doggies:license-source`` の値）。

    override が効いた package では**人が読んだ上流の URL と確認日**を出す。レビュアーが
    URL を開いて追認できないなら、それは「確認した」と言えない（原則 5）。
    """
    source = str(package.get("license_source") or "")
    if package.get("license_names") and (
        override := MSYS2_LICENSE_OVERRIDES.get(f"{package.get('name')}@{package.get('version')}")
    ):
        return f"{source} → 版が決まらないので上流で確認: {override['source']}（{override['confirmed']} 時点。#2096）"
    return source


def _msys2_component_licenses(package: dict[str, Any]) -> dict[str, Any]:
    """台帳の 1 パッケージを CycloneDX の ``licenses`` へ。**空ならキーごと ``unknown``。**

    SPDX（``licenses``）は ``id`` / ``expression`` に、寄らなかった自由文
    （``license_names``）は ``name`` に入れる —— 嘘の識別子を作らないための使い分け。
    """
    spdx, freeform = _msys2_resolved_licenses(package)
    entries: list[dict[str, Any]] = []
    for value in spdx:
        entries += _cdx_license(value)
    entries += [{"license": {"name": value}} for value in freeform]
    return {"licenses": entries or _UNKNOWN_LICENSES}


def _portable_git_bundle(component: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """同梱している MSYS2 パッケージを **top-level の component** にする（#2129）。

    ``PortableGit`` 自身は残し、``licenses`` を子の SPDX の ``AND`` 式に、``dependencies``
    （``_dependency_graph``）で子へ辺を張る。**nested ``components`` にしない**のは、
    copyleft ゲート（``_unscanned_required``）が top-level しか走査せず、nested にすると
    17 件がまるごと検査の外へ落ちて #2128 が再発するため（意思決定 6）。

    台帳の鍵（``PortableGit@<version>``）が外れたら ``unresolved`` を返し、``PortableGit``
    の license は ``unknown`` のまま残す —— 版を上げた瞬間にゲートが落ちる側へ倒す。
    """
    key = f"PortableGit@{component['version']}"
    entry = _load_portable_git_inventory().get(key)
    if not entry:
        return [], [
            f"PortableGit の同梱物（{PORTABLE_GIT_INVENTORY.relative_to(REPO_ROOT)} に {key} が無い。"
            "`gen_sbom.py --refresh-portable-git` が要る）"
        ]

    packages = entry["packages"]
    children = [
        {
            "type": "library",
            "bom-ref": f"msys2/{package['name']}@{package['version']}",
            "name": package["name"],
            "version": package["version"],
            "purl": f"pkg:generic/{package['name']}@{package['version']}",
            "scope": "required",
            **_msys2_component_licenses(package),
            "properties": _props(
                {
                    "doggies:ecosystem": "msys2",
                    "doggies:bundled-by": "PortableGit",
                    "doggies:license-source": _msys2_license_source(package),
                    "doggies:files": str(package["files"]),
                    "doggies:size-bytes": str(package["size_bytes"]),
                    # **文面は #2096 で変えない。** 指しているのは「PortableGit 配布物が
                    # usr/share/licenses/ に上流の本文を持つか」であって、#2096 が同梱する
                    # SPDX 標準本文（licenses/）とは別の事実である。
                    "doggies:license-text": (
                        f"usr/share/licenses/{package['name']}/ に同梱"
                        if package["has_license_text"]
                        else "同梱なし（本文は配布物に入っていない → #2096）"
                    ),
                    # GPL v3 §6(d)（#2096）。配っている版そのものの source tarball。
                    "doggies:source-url": package.get("source_url", ""),
                    "doggies:source-sha256": package.get("source_sha256", ""),
                }
            ),
        }
        for package in packages
    ]

    resolved = [_msys2_resolved_licenses(package) for package in packages]
    spdx = sorted({value for values, _ in resolved for value in values})
    freeform = sorted({value for _, values in resolved for value in values})
    component["bom-ref"] = key
    # 子の集合そのものが PortableGit の license である。式に入らない自由文は property へ。
    component["licenses"] = _cdx_license(" AND ".join(f"({v})" if " " in v else v for v in spdx))
    properties = {prop["name"]: prop["value"] for prop in component["properties"]}
    properties.update(
        {
            "doggies:bundled-packages": f"{len(packages)} 件（すべて top-level の ecosystem=msys2 として出す）",
            "doggies:license-source": (
                f"{PORTABLE_GIT_INVENTORY.relative_to(REPO_ROOT)} の {key}"
                "（MSYS2 の pacman DB の %LICENSE%。更新は gen_sbom.py --refresh-portable-git）"
            ),
            "doggies:license-names": (
                f"SPDX に寄らなかった申告: {', '.join(freeform)}（AND 式には入れていない）" if freeform else ""
            ),
            # **AC-7: 同梱の LICENSE.txt は実体と一致しない。** 是正は #2096 が持つ。
            "doggies:license-text-mismatch": (
                "同梱の LICENSE.txt は git の GPL-2.0 本文で、実体（bash / coreutils 等の "
                "GPL-3.0-or-later）の本文ではない。license 本文の同梱・ソース提供の申出は #2096"
            ),
            "doggies:shipped-files": f"{entry['shipped_files']} 件 / {entry['shipped_bytes']} bytes",
            "doggies:unresolved-files": (
                f"{len(entry['unresolved_files'])} 件は file→package を引けない"
                f"（git-for-windows 独自。{PORTABLE_GIT_INVENTORY.name} の unresolved_files に名前で出る）"
            ),
            "doggies:archive-sha256": entry["archive_sha256"],
        }
    )
    component["properties"] = _props(properties)
    return children, []


def _dependency_graph(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``doggies:bundled-by`` を持つ component から CycloneDX の ``dependencies`` を組む。

    「誰が何を連れてきたか」は component を平らに並べただけでは失われる。辺で残す。
    """
    edges: dict[str, list[str]] = {}
    refs = {component["name"]: component["bom-ref"] for component in components if component.get("bom-ref")}
    for component in components:
        parent = _component_prop(component, "doggies:bundled-by")
        if parent and parent in refs and component.get("bom-ref"):
            edges.setdefault(refs[parent], []).append(component["bom-ref"])
    return [{"ref": ref, "dependsOn": sorted(children)} for ref, children in sorted(edges.items())]


def _pinned_components() -> tuple[list[dict[str, Any]], list[str]]:
    """pin の正本から読んだ同梱物。読めなかったものは ``unresolved`` として返す。"""
    components, unresolved = [], []
    for spec in NON_LOCKFILE_PINS:
        version = _resolve_pin(spec)
        if version is None:
            unresolved.append(f"{spec['name']}（{spec['file']} から読めなかった）")
            continue
        version = version.lstrip("v")
        component = {
            "type": "application",
            "name": spec["name"],
            "version": version,
            "purl": spec["purl"].format(version=version),
            "scope": "required",
            **_cdx_licenses(spec.get("licenses") or []),
            "properties": _props(
                {
                    "doggies:ecosystem": "bundled",
                    "doggies:pin-source": spec["file"],
                    "doggies:license-source": (
                        "NON_LOCKFILE_PINS の licenses 宣言"
                        if spec.get("licenses")
                        else "unresolved（NON_LOCKFILE_PINS に licenses の宣言が無い）"
                    ),
                    "doggies:note": spec["note"],
                }
            ),
        }
        components.append(component)
        if spec.get("bundle") == "portable-git":
            children, notes = _portable_git_bundle(component)
            components += children
            unresolved += notes

    default_keys = _default_model_keys()
    if not default_keys:
        unresolved.append("既定モデル集合（transcription.py の STANDARD_MODEL_IDS または MODEL_BUNDLES が不明）")
    for model in _ggml_models():
        is_default = model["key"] in default_keys
        components.append(
            {
                "type": "machine-learning-model",
                # 取得物の名前と同じ ``{形式}:{キー}``（#3172。whisper.cpp 用は ggml、標準は onnx）。
                "name": f"{model['format']}:{model['key']}",
                "version": model.get("file", ""),
                # 既定セットアップが取得するものだけ required。残りはカタログに在るが
                # 出荷されない（利用者が settings で明示選択したときだけ取得される）。
                "scope": "required" if is_default else "optional",
                # license は `MODELS` の `license` が正本（#2129）。読めなければ `unknown`。
                **_cdx_licenses([model["license"]] if model.get("license") else []),
                # 取得のときに照合する SHA-256 を宣言したモデルだけ（#3172。whisper.cpp 用の 7 種は持たない）。
                **({"hashes": _cdx_hashes([f"sha256:{model['sha256']}"])} if model.get("sha256") else {}),
                "properties": _props(
                    {
                        "doggies:ecosystem": "model",
                        "doggies:license-source": (
                            "src/doggies/models/transcription.py (MODELS の license)"
                            if model.get("license")
                            else "unresolved（MODELS に license の宣言が無い）"
                        ),
                        "doggies:default-fetch": "true" if is_default else "false",
                        "doggies:pin-source": "src/doggies/models/transcription.py (MODELS)",
                        "doggies:url": model.get("url", ""),
                        "doggies:size-bytes": str(model.get("size", "")),
                        "doggies:display-name": model.get("name", ""),
                    }
                ),
            }
        )
    if not _ggml_models():
        unresolved.append("ggml モデル（src/doggies/models/transcription.py の MODELS を読めなかった）")
    return components, unresolved


def _own_components(commit: str) -> list[dict[str, Any]]:
    """自社ビルドの同梱バイナリ。版は doggies の commit に一致する。"""
    return [
        {
            "type": "application",
            "name": spec["name"],
            "version": commit,
            "scope": "required",
            "properties": _props(
                {
                    "doggies:ecosystem": "own-build",
                    "doggies:source-path": spec["path"],
                    "doggies:note": spec["note"],
                }
            ),
        }
        for spec in OWN_BINARIES
    ]


# ---------------------------------------------------------------------------
# CycloneDX の組み立て
# ---------------------------------------------------------------------------


def _props(mapping: dict[str, str]) -> list[dict[str, str]]:
    return [{"name": k, "value": v} for k, v in mapping.items() if v]


def _cdx_licenses(ids: list[str]) -> dict[str, Any]:
    """SPDX の license id を CycloneDX の ``licenses`` へ。

    **空でもキーを落とさず ``unknown`` を出す**（#2127 / #2128）。キーごと消すと
    「license が無い」と「license を読めなかった」が同じ表現になり、検査が後者を
    前者と同一視して fail-open する。
    """
    return {"licenses": [entry for lid in ids for entry in _cdx_license(lid)] or _UNKNOWN_LICENSES}


def _cdx_licenses_or_unknown(raw: str | None) -> dict[str, Any]:
    """license 文字列を ``licenses`` へ。**読めなければ ``unknown``（キーは必ず出す）。**"""
    return {"licenses": _cdx_license(raw) or _UNKNOWN_LICENSES}


def _cdx_hashes(raw: list[str]) -> list[dict[str, str]]:
    """``sha256:...`` / npm の ``sha512-<base64>`` を CycloneDX の hashes へ。

    形式が読めないものは**捨てる**（偽の alg を付けるより無い方が正しい）。

    **npm の ``integrity`` は base64 なので hex へ直す**（#2160）。CycloneDX の
    ``hashes[].content`` は hex 固定（``^([a-fA-F0-9]{32}|{40}|{64}|{96}|{128})$``）で、
    base64 のまま出すと取り込み側が hash を読めない。実測で npm の 609 件すべてが
    schema 違反だった。base64 は生の digest なので、hex 化は無損失な**表記の変換**である。
    """
    out = []
    for value in raw:
        if value.startswith("sha256:"):
            out.append({"alg": "SHA-256", "content": value.removeprefix("sha256:")})
        elif value.startswith("sha512-") and (digest := _b64_digest(value.removeprefix("sha512-"))):
            out.append({"alg": "SHA-512", "content": digest})
    return out


def _b64_digest(value: str) -> str | None:
    """base64 の digest を hex へ。**読めない・長さが SHA-512 でないものは捨てる。**"""
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError:  # binascii.Error は ValueError の派生
        return None
    return decoded.hex() if len(decoded) == 64 else None


def component_licenses(component: dict[str, Any]) -> list[str]:
    """component の license を文字列で。``expression`` / ``id`` / ``name`` を同じに畳む。

    **公開関数にしてあるのは検査（``tests/scripts/test_gen_sbom.py``）と共有するため。**
    走査の仕方が 2 か所にあると、片方だけが ``unknown`` を見落とす（#2128 の fail-open は
    まさにそれだった）。
    """
    return [
        entry.get("expression") or entry.get("license", {}).get("id") or entry.get("license", {}).get("name", "")
        for entry in component.get("licenses") or []
    ]


def has_unknown_license(component: dict[str, Any]) -> bool:
    """``licenses`` が無い / 空 / ``unknown`` を含む —— いずれも「読めていない」。"""
    texts = component_licenses(component)
    return not texts or UNKNOWN_LICENSE in texts


def _license_gaps(components: list[dict[str, Any]]) -> list[str]:
    """``licenses`` を出しているのに ``unknown`` になった component の名前。

    ``licenses`` キーを持たない ``own-build`` / ``external-requirement`` /
    ``runtime-resolved`` は「読めなかった」ではないので数えない（区別を潰さない）。
    """
    return sorted(
        f"{c['name']}@{c['version']}" if c.get("version") else c["name"]
        for c in components
        if c.get("licenses") and has_unknown_license(c)
    )


def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def _husky_font_components() -> list[dict[str, Any]]:
    """The same manifest that pins shipped font bytes supplies their inventory and license."""
    root = REPO_ROOT / "src/doggies/fonts/husky"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    import hashlib

    actual = hashlib.sha256((root / "OFL.txt").read_bytes()).hexdigest()
    if actual != manifest["license_sha256"]:
        raise ValueError(
            "husky_font_license_checksum_mismatch: asset=src/doggies/fonts/husky/OFL.txt "
            f"expected_sha256={manifest['license_sha256']} actual_sha256={actual}"
        )
    components = []
    for style, entry in manifest["fonts"].items():
        actual = hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest()
        if actual != entry["sha256"]:
            raise ValueError(
                f"husky_font_checksum_mismatch: asset=src/doggies/fonts/husky/{entry['file']} "
                f"expected_sha256={entry['sha256']} actual_sha256={actual}"
            )
        components.append(
            {
                "type": "data",
                "name": f"NotoSansJP-{style.title()}",
                "version": manifest["version"],
                "bom-ref": f"font:NotoSansJP-{style}:{manifest['version']}",
                "scope": "required",
                "licenses": _cdx_license(manifest["license"]),
                "copyright": manifest["copyright"],
                "hashes": [{"alg": "SHA-256", "content": entry["sha256"]}],
                "externalReferences": [{"type": "distribution", "url": manifest["source"]["url"]}],
                "properties": _props(
                    {
                        "doggies:ecosystem": "bundled",
                        "doggies:pin-source": "src/doggies/fonts/husky/manifest.json",
                        "doggies:license-source": "src/doggies/fonts/husky/OFL.txt",
                        "doggies:font-weight": str(entry["weight"]),
                        "doggies:font-size": str(entry["size"]),
                        "doggies:font-source-sha256": manifest["source"]["sha256"],
                    }
                ),
            }
        )
    return components


CONSULTING_SLIDES_DIR = "core/skills/husky/basic/consulting-slides"
CONSULTING_SLIDES_MANIFESTS = ("fonts/manifest.json", "icons/manifest.json")


def _consulting_slides_components() -> list[dict[str, Any]]:
    """内蔵 skill Consulting Slides が同梱するフォントとアイコン（#2890）。

    ``_husky_font_components`` と同じく、skill に置いた manifest が版・license・実物の sha256 を持ち、
    ここで実物と突き合わせる（違えば止める）。1 素材（フォントの書体 1 つ、アイコン集 1 つ）を 1 component にする。
    """
    import hashlib

    components = []
    for rel in CONSULTING_SLIDES_MANIFESTS:
        root = REPO_ROOT / CONSULTING_SLIDES_DIR / Path(rel).parent
        manifest = json.loads((REPO_ROOT / CONSULTING_SLIDES_DIR / rel).read_text(encoding="utf-8"))
        for asset in manifest["assets"]:
            pinned = {asset["license_file"]: asset["license_sha256"], **asset["files"]}
            for name, expected in pinned.items():
                actual = hashlib.sha256((root / name).read_bytes()).hexdigest()
                if actual != expected:
                    raise ValueError(
                        f"consulting_slides_checksum_mismatch: asset={root.relative_to(REPO_ROOT)}/{name} "
                        f"expected_sha256={expected} actual_sha256={actual}"
                    )
            digest = hashlib.sha256(
                "".join(f"{name} {sha}\n" for name, sha in sorted(asset["files"].items())).encode()
            ).hexdigest()
            components.append(
                {
                    "type": "data",
                    "name": asset["name"],
                    "version": asset["version"],
                    "bom-ref": f"consulting-slides:{asset['name']}:{asset['version']}",
                    "scope": "required",
                    "licenses": _cdx_license(asset["license"]),
                    "copyright": asset["copyright"],
                    "hashes": [{"alg": "SHA-256", "content": digest}],
                    "externalReferences": [{"type": "distribution", "url": asset["url"]}],
                    "properties": _props(
                        {
                            "doggies:ecosystem": "bundled",
                            "doggies:pin-source": f"{CONSULTING_SLIDES_DIR}/{rel}",
                            "doggies:license-source": f"{root.relative_to(REPO_ROOT)}/{asset['license_file']}",
                            "doggies:files": str(len(asset["files"])),
                        }
                    ),
                }
            )
    return components


def build_sbom(*, build_kind: str) -> dict[str, Any]:
    """SBOM 本体。``build_kind`` は配布形態（``fat`` / ``slim``。#1843 の決定 10）。

    ``serialNumber`` は ``commit`` と ``build_kind`` から **決定論で** 作る（#2160 の
    意思決定 1）。CycloneDX の schema は「内容が変わっていなくても生成ごとに一意で
    あるべき（SHOULD）」と言うが、doggies はそれを採らない —— 同じ commit・同じ
    build-kind から出る BOM は同じ BOM であり、再生成は**同一 BOM の再出力**である。
    ここを ``uuid4`` にすると、生成が決定論であること（#2127）を byte 比較で確かめ
    られなくなる。schema は ``urn:uuid:`` + RFC 4122 の字形しか要求しない。
    """
    commit = _git("rev-parse", "HEAD")
    version = _py_const(REPO_ROOT / "src/doggies/__init__.py", "__version__") or ""
    ledger = _load_license_ledger()

    py, py_stats = _python_components()
    desktop_npm, desktop_stats = _npm_components("desktop/package-lock.json", include_dev=True)
    cargo, cargo_stats = _cargo_components()
    pinned, unresolved = _pinned_components()

    components = [
        *py,
        *desktop_npm,
        *cargo,
        *pinned,
        *_husky_font_components(),
        *_consulting_slides_components(),
        *_own_components(commit),
    ]

    # **license を読めなかったことも `unresolved` に出す。** 件数だけでなく名前を出すのは
    # AGENTS.md 原則 5（落としたものは名前で残す）。台帳の更新手段も同じ行に書く ——
    # 読み手が「どう直すか」を SBOM だけで分かるようにする（#2127）。
    if gaps := _license_gaps(components):
        unresolved.append(
            f"license 未解決 {len(gaps)} 件（{', '.join(gaps)}）。"
            "理由は各 component の doggies:license-source に出る"
            "（pypi・cargo は scripts/gen_sbom.py --refresh-licenses で埋まる）"
        )

    return {
        "$schema": f"http://cyclonedx.org/schema/bom-{SPEC_VERSION}.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{uuid.uuid5(SBOM_SERIAL_NAMESPACE, f'{commit}:{build_kind}')}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            # 自動生成の BOM を作った組織は `manufacturer`（`authors` は手作業の BOM 向け）。
            "manufacturer": SUPPLIER,
            "tools": {"components": [{"type": "application", "name": "doggies gen_sbom.py"}]},
            "component": {
                "type": "application",
                "name": "doggies-desktop",
                "version": version,
                "supplier": SUPPLIER,
                "properties": _props(
                    {
                        "doggies:commit": commit,
                        "doggies:build-kind": build_kind,
                        "doggies:generated-by": "scripts/gen_sbom.py",
                    }
                ),
            },
            "properties": _props(
                {
                    # **この 3 行が SBOM の限界の自己申告である。** 読み手が
                    # 「載っていない」と「読めなかった」を区別できるようにする。
                    "doggies:unresolved": "; ".join(unresolved) or "なし",
                    "doggies:python-shipped": f"{py_stats.get('shipped')}/{py_stats.get('locked_total')}"
                    f"（除外 extras: {', '.join(py_stats.get('excluded_extras', [])) or 'なし'}）",
                    "doggies:npm-desktop": f"{desktop_stats['total']} 件"
                    f"（うち dev {desktop_stats['dev']} 件は scope=excluded）",
                    "doggies:cargo": (
                        f"{cargo_stats['total']} 件（うち workspace member {cargo_stats['workspace']} 件 = 自社 crate）"
                    ),
                    # **ライセンスの被覆率を必ず出す。** 「ライセンスが無い package」と
                    # 「ライセンスを読めなかった」を読み手が区別できないと、告知義務の
                    # 器として失格になる。pypi は install 済み、cargo は build 済みが前提。
                    "doggies:license-coverage": (
                        f"pypi {py_stats.get('licensed', 0)}/{py_stats.get('shipped', 0)}"
                        f" / npm {desktop_stats['licensed']}/{desktop_stats['total']}"
                        f" / cargo {cargo_stats['licensed']}/{cargo_stats['total']}"
                    ),
                    "doggies:license-sources": (
                        f"npm=lockfile / pypi・cargo={LICENSE_LEDGER.relative_to(REPO_ROOT)}"
                        "（台帳。生成はホストを見ない。更新は gen_sbom.py --refresh-licenses）"
                    ),
                    # 台帳が空・古いときに「なぜ unknown なのか」を 1 行で分かるようにする。
                    "doggies:license-ledger": (
                        f"{LICENSE_LEDGER.relative_to(REPO_ROOT)}: "
                        + " / ".join(f"{eco} {len(entries)} 件" for eco, entries in sorted(ledger.items()))
                        if ledger
                        else f"{LICENSE_LEDGER.relative_to(REPO_ROOT)}: 読めない（全件 unknown になる）"
                    ),
                    # 同梱 MSYS2 ユーザーランドの規模。1 行で「何を配っているか」が読めるようにする。
                    "doggies:portable-git": (
                        f"{len([c for c in components if _component_prop(c, 'doggies:ecosystem') == 'msys2'])} "
                        f"パッケージ（{PORTABLE_GIT_INVENTORY.relative_to(REPO_ROOT)}。"
                        "同梱集合は "
                        f"{PORTABLE_GIT_BUNDLE_LIST.relative_to(REPO_ROOT)}）"
                    ),
                }
            ),
        },
        "components": components,
        # 「誰が何を連れてきたか」の辺（いまは PortableGit → 同梱 MSYS2 パッケージ）。
        "dependencies": _dependency_graph(components),
    }


def _resolve_build_kind(build_kind: str | None) -> str:
    """``build_kind`` を決める（未指定なら env ``DOGGIES_BUILD_KIND``、無ければ ``slim``）。

    SBOM と NOTICE が**同じビルドの申告**であることを 1 か所で保証する。
    """
    import os

    kind = build_kind or os.environ.get("DOGGIES_BUILD_KIND") or "slim"
    if kind not in ("fat", "slim"):
        raise ValueError(f"build_kind は fat / slim のいずれか（受領: {kind!r}）")
    return kind


def write_sbom(dest_dir: Path, *, build_kind: str | None = None) -> Path:
    """``dest_dir/sbom.cdx.json`` を書き、そのパスを返す（``gen_build_info`` と同型）。

    ``scripts/doggies-desktop.spec`` がビルド時に呼び、``datas`` で frozen バンドルの
    ``resolve_repo_root()``（= ``sys._MEIPASS``）直下へ同梱する。実行時に生成できない
    （配布ビルドに ``uv`` も ``npm`` も無い）ので、``build_info.json`` と同じ要領で焼き込む。

    ``build_kind`` 未指定時は環境変数 ``DOGGIES_BUILD_KIND`` を見て、無ければ ``slim``。
    fat / slim の 2 形態（#1843 決定 1）が出るようになったら、ビルド側が env で切り替える
    だけで自己申告（同決定 10）が効く。
    """
    kind = _resolve_build_kind(build_kind)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / "sbom.cdx.json"
    target.write_text(
        json.dumps(build_sbom(build_kind=kind), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


# ---------------------------------------------------------------------------
# 第三者ライセンスの告知（THIRD_PARTY_NOTICES.md）
# ---------------------------------------------------------------------------
#
# SBOM は「何が入っているか」を機械が読む形で持つが、**license の本文と、それを読む人への
# 告知は持たない**（CycloneDX はそれで正しい）。告知はその上に作る別の生成物になる。
#
# **告知の対象は copyleft に限らない。** MIT / BSD / Apache も「著作権表示と license 本文の
# 同梱」が再配布の条件なので、集合は SBOM の ``required`` と同じにする（#2096 の意思決定 1）。
#
# | | 取得（人の作業） | 生成（決定論） |
# |---|---|---|
# | SPDX 標準本文 | ``--refresh-license-texts`` が ``scripts/licenses/`` へ vendor する | vendor 済みの本文 |
# | Corresponding Source | ``--refresh-portable-git`` が URL と sha256 を台帳へ書く | 台帳 |
#
# **生成経路はネットワークもホストも見ない**（#2127 と同じ構造）。そのうえで、本文の無い
# SPDX id か、SPDX へ寄らなかった自由文が 1 つでもあれば **生成が落ちる**（fail-closed。
# #2128 と同じ思想）—— 告知の器が「たまたま穴が開いたまま」配布物に載る事故を構造的に防ぐ。

#: 配布物に同梱する告知のファイル名。``sbom.cdx.json`` と同じく onedir の root に置く。
NOTICES_FILENAME = "THIRD_PARTY_NOTICES.md"

#: SPDX 標準本文の vendor 置き場（**生成経路が読むのはここだけ**）。
LICENSE_TEXTS = REPO_ROOT / "scripts" / "licenses"

#: 配布物（と ``build/``）での本文ディレクトリ名。NOTICE の相対リンクがこれを指す。
LICENSE_TEXTS_DIRNAME = "licenses"

#: vendor の由来（取得元 URL・取得日・sha256）を人が読む形で残す表。
LICENSE_TEXT_SOURCES = "SOURCES.md"

#: SPDX の標準本文。license も exception も同じ ``text/`` 直下にある（実測）。
SPDX_TEXT_URL = "https://raw.githubusercontent.com/spdx/license-list-data/main/text/{license_id}.txt"

#: Corresponding Source を載せる Release 資産の名前（``desktop-release.yml`` と同じ綴り）。
CORRESPONDING_SOURCES_ASSET = "doggies-desktop-{version}-corresponding-sources.tar"

#: SPDX 式の演算子。``licenses/`` に本文を持たない語なので id から外す。
_SPDX_OPERATORS = frozenset({"OR", "AND", "WITH"})

#: **license を読めなくても落とさない ecosystem と、その理由**（#2128 / #2096）。
#:
#: 共通するのは「第三者の license を doggies が言い直す対象ではない」こと。自社成果物か、
#: そもそも成果物に載らない要求の列挙である。**「対象外」を暗黙にせず理由つきで名前を書く。**
#:
#: ⚠️ **``bundled`` は絶対に足さない。** ここが一番危ない（``PortableGit`` / ``node`` /
#: モデル重み）。#2128 が明示的に禁じている。
#:
#: かつては copyleft ゲート（``tests/scripts/test_gen_sbom.py``）だけが持っていたが、告知
#: （#2096）も同じ判断を要る側になったので生成側へ移した。**免除の表が 2 つあると、片方に
#: 足してもう片方に足し忘れた分が静かに検査の外へ落ちる**（それが #2128 の fail-open）。
LICENSE_EXEMPT_ECOSYSTEMS: dict[str, str] = {
    "own-build": (
        "doggies 自身がビルドする同梱バイナリ。license を宣言する主体が doggies なので、"
        "第三者の license を SBOM で言い直す対象ではない"
    ),
}

#: ``Cargo.lock`` の workspace member（自社 crate）の免除理由。**ecosystem では表せない**
#: —— ``cargo`` には第三者の crate も居るので、ecosystem 全体を免除すると読めなかった
#: 第三者 crate まで検査の外へ落ちる（#2160）。
_CARGO_WORKSPACE_EXEMPTION = "doggies 自身の crate（Cargo.lock の workspace member）"


def license_exemption(component: dict[str, Any]) -> str:
    """その component の license を読めなくても許される**理由**（許されなければ空文字）。

    copyleft ゲート（``tests/scripts/test_gen_sbom.py`` の走査）と告知（``_notice_rows``）が
    **同じ 1 つの規則**を共有するための関数。片方だけが免除を増やせる状態にしない。
    """
    if reason := LICENSE_EXEMPT_ECOSYSTEMS.get(_component_prop(component, "doggies:ecosystem") or ""):
        return reason
    if _component_prop(component, "doggies:cargo-source") == "workspace":
        return _CARGO_WORKSPACE_EXEMPTION
    return ""


def _component_label(component: dict[str, Any]) -> str:
    """``name@version``（版が無ければ名前だけ）。**identity の綴りを 1 つに保つ。**"""
    return f"{component['name']}@{component['version']}" if component.get("version") else component["name"]


def _expression_ids(expression: str) -> list[str]:
    """SPDX 式を atomic な id へ分解する（``MIT OR Apache-2.0`` → ``[MIT, Apache-2.0]``）。

    本文は id 単位でしか存在しないので、式のままでは ``licenses/`` を引けない。括弧と
    演算子だけを落とし、**綴りは変えない**（別名寄せは ``_cdx_license`` で済んでいる）。
    """
    return [token for token in _SPDX_ID_TOKEN.findall(expression) if token not in _SPDX_OPERATORS]


def component_license_ids(component: dict[str, Any]) -> tuple[list[str], list[str]]:
    """component の license を ``(SPDX id, 本文を出せない表記)`` に分ける。

    第 2 要素が空でないものが**告知の穴**である。``license.name``（自由文・``LicenseRef-*``）は
    標準本文が存在しないので、人が上流を確認して SPDX へ寄せるまで本文を同梱できない。
    """
    ids: list[str] = []
    opaque: list[str] = []
    for entry in component.get("licenses") or []:
        if expression := entry.get("expression"):
            ids += _expression_ids(expression)
        elif license_id := entry.get("license", {}).get("id"):
            ids.append(license_id)
        elif name := entry.get("license", {}).get("name"):
            opaque.append(name)
    return ids, opaque


def _split_top_level(expression: str, operator: str) -> list[str]:
    """括弧の**外側**にある ``operator`` で式を割る（1 つも無ければ空リスト）。

    括弧の中まで割ると入れ子の選択式（``A AND (B OR GPL-2.0-or-later)``）が平らになり、
    「選べる側」が消える。いったん全部で割ってから**括弧が閉じるまで貼り直す**だけで足り、
    式の構文木は組み立てない。

    括弧が閉じないまま終わった式（壊れた申告）は 1 項も返さない。呼び手が式を分解できず
    綴りのまま ``GPL`` を見るので、**壊れた式は forced 側に倒れる**（fail-closed）。
    """
    token = f" {operator} "
    parts: list[str] = []
    pending = ""
    for piece in expression.split(token):
        pending = f"{pending}{token}{piece}" if pending else piece
        if pending.count("(") == pending.count(")"):
            parts.append(pending)
            pending = ""
    return parts if len(parts) > 1 else []


def forced_copyleft_expression(expression: str) -> bool:
    """SPDX 式が **どの選択肢を採っても** GPL 系を負うか。

    規則は 2 つしかない —— ``OR`` は 1 つ選べばよいので**全ての選択肢**が負うときだけ
    forced、``AND`` は全部を負うので**1 項でも**負えば forced。``AND`` が ``OR`` より強く
    束縛する SPDX の優先順位は「先に top-level の ``OR`` で割る」で満たされる。
    完全な SPDX パーサは持たない（憲章 3。依存を増やさない）—— 必要なのはこの 2 行だけで、
    項の判定は従来どおり ``GPL`` の綴りの有無である（``GPL-2.0-or-later WITH ...`` の
    例外つきも項の中に綴りが残る）。

    ``" OR " not in text`` で選択式を弾いていた頃は、``A AND (B OR C) AND GPL-3.0-or-later``
    のような**連結式の中の 1 つの OR** で式全体が選択式とみなされ、親 component
    （``PortableGit``）がゲートを素通りしていた（#2186）。
    """
    if alternatives := _split_top_level(expression, "OR"):
        return all(forced_copyleft_expression(part) for part in alternatives)
    if terms := _split_top_level(expression, "AND"):
        return any(forced_copyleft_expression(part) for part in terms)
    term = expression.strip()
    if term.startswith("(") and term.endswith(")"):
        return forced_copyleft_expression(term[1:-1])
    return "GPL" in term


def forced_copyleft(component: dict[str, Any]) -> bool:
    """**選択の余地なく** GPL / LGPL 系を負う component か。

    ``MIT OR Apache-2.0 OR LGPL-2.1-or-later`` のような選択式は他を選べるので対象外。
    copyleft ゲート（``tests/scripts/test_gen_sbom.py``）と**同じ走査**を共有する ——
    ソース提供の対象と、ゲートが数えている対象が食い違ってはいけない。
    """
    return any(forced_copyleft_expression(text) for text in component_licenses(component))


def _license_text_path(license_id: str) -> Path:
    return LICENSE_TEXTS / f"{license_id}.txt"


def _repo_relative(path: Path) -> str:
    """REPO_ROOT からの相対（外にあれば絶対のまま）。**表示のためだけ**。

    ``relative_to`` は repo の外を渡すと例外を投げる。失敗の**理由を組み立てている途中**で
    これを踏むと、元の失敗が別の例外に化けて消える。
    """
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def _notice_rows(sbom: dict[str, Any]) -> list[dict[str, Any]]:
    """``required`` の全 component を告知の 1 行へ。**集合は SBOM と一致させる。**

    本文を出せないもの（自由文が残った・本文が vendor されていない・``licenses`` 無しの
    ecosystem が表に無い）が 1 つでもあれば、**理由と名前を全部並べて落とす**（fail-closed）。
    件数だけ出して続行すると、告知の穴がそのまま配布物に載る。
    """
    rows: list[dict[str, Any]] = []
    missing_texts: dict[str, list[str]] = {}
    opaque_licenses: list[str] = []
    unexplained: list[str] = []

    for component in sorted(
        (c for c in sbom["components"] if c.get("scope") == "required"),
        key=lambda c: (_component_prop(c, "doggies:ecosystem") or "", c["name"].lower(), c.get("version") or ""),
    ):
        label = _component_label(component)
        ecosystem = _component_prop(component, "doggies:ecosystem") or "?"
        ids, opaque = component_license_ids(component)
        exemption = "" if component.get("licenses") else license_exemption(component)

        if opaque:
            opaque_licenses += [f"{label}（{ecosystem}）→ {value}" for value in opaque]
        for license_id in ids:
            if not _license_text_path(license_id).is_file():
                missing_texts.setdefault(license_id, []).append(label)
        if not component.get("licenses") and not exemption:
            unexplained.append(f"{label}（{ecosystem}）")

        rows.append(
            {
                "component": component,
                "label": label,
                "ecosystem": ecosystem,
                "license": " / ".join(component_licenses(component)),
                "ids": sorted(dict.fromkeys(ids)),
                "reason": exemption,
            }
        )

    problems: list[str] = []
    if missing_texts:
        problems.append(
            f"本文が {_repo_relative(LICENSE_TEXTS)} に無い SPDX id が {len(missing_texts)} 件ある"
            "（`python3 scripts/gen_sbom.py --refresh-license-texts` で取得する）:\n"
            + "\n".join(f"  - {lid}: {', '.join(names)}" for lid, names in sorted(missing_texts.items()))
        )
    if opaque_licenses:
        problems.append(
            f"SPDX へ寄らない license 表記が {len(opaque_licenses)} 件ある"
            "（上流を人が確認し、MSYS2 なら MSYS2_LICENSE_OVERRIDES、それ以外は _LICENSE_ALIASES へ）:\n"
            + "\n".join(f"  - {value}" for value in opaque_licenses)
        )
    if unexplained:
        problems.append(
            f"licenses を持たないのに免除の理由が無い component が {len(unexplained)} 件ある"
            "（LICENSE_EXEMPT_ECOSYSTEMS に理由つきで名前を書くか、license を読めるようにする）:\n"
            + "\n".join(f"  - {value}" for value in unexplained)
        )
    if problems:
        raise SystemExit(f"{NOTICES_FILENAME} を生成できない（告知に穴が開く）:\n" + "\n".join(problems))
    return rows


def _notice_text_links(ids: list[str]) -> str:
    return " / ".join(f"[{lid}]({LICENSE_TEXTS_DIRNAME}/{lid}.txt)" for lid in ids)


def corresponding_sources(sbom: dict[str, Any]) -> list[dict[str, str]]:
    """GPL / LGPL を負う component のうち、source tarball を持つものの ``(名前, URL, sha256)``。

    **告知が「提供する」と書く集合と、release が実際に tar へ詰める集合を同じにする。**
    ここが 2 か所にあると、NOTICE に載っているのに資産に入っていない（またはその逆）という
    食い違いが、誰にも気づかれずに出荷される。release workflow は
    ``--corresponding-sources`` でこの一覧を読む。

    対象の選び方は copyleft ゲートと同じ走査（``forced_copyleft``）。
    """
    return [
        {
            "name": component["name"],
            "version": component.get("version") or "",
            "url": url,
            "sha256": _component_prop(component, "doggies:source-sha256") or "",
        }
        for component in sbom["components"]
        if component.get("scope") == "required" and forced_copyleft(component)
        if (url := _component_prop(component, "doggies:source-url"))
    ]


def _notice_corresponding_sources(rows: list[dict[str, Any]], version: str) -> list[str]:
    """GPL / LGPL 系のソース提供の節（GPL v3 §6(d)）。

    **対象は copyleft ゲートと同じ走査**（``forced_copyleft``）で選ぶ。``source_url`` /
    ``source_sha256`` を持つのは台帳が在る MSYS2 パッケージだけなので、持たない copyleft が
    出たら**その事実を書く** —— 黙って表から消すと「提供義務が無い」ように読める。
    """
    targets = [row for row in rows if forced_copyleft(row["component"])]
    if not targets:
        return []

    asset = CORRESPONDING_SOURCES_ASSET.format(version=version or "<version>")
    lines = [
        "## ソースコードの提供（GPL / LGPL）",
        "",
        "GNU GPL v3 第 6 条 (d) 等に基づき、下記の構成要素については **配布しているものと同じ版** の",
        "ソースコードを、この配布物と同じ場所で提供する。",
        "",
        f"- 資産名: `{asset}`",
        "- 入手先: この配布物をダウンロードした GitHub Release の資産一覧（同じ Release に置いてある）",
        "- 中身: 下表の各 tarball をそのまま格納した tar（改変していない）",
        "",
        "| 構成要素 | 版 | license | 取得元（上流） | sha256 |",
        "|---|---|---|---|---|",
    ]
    for row in targets:
        component = row["component"]
        url = _component_prop(component, "doggies:source-url") or ""
        digest = _component_prop(component, "doggies:source-sha256") or ""
        if url:
            origin, checksum = f"<{url}>", f"`{digest}`" if digest else "**未記録**"
        elif _component_prop(component, "doggies:bundled-packages"):
            # 同梱物の親（PortableGit）。ソースは子のパッケージそのものなので、行は残して
            # 「どこを見ればよいか」を書く —— 表から消すと提供義務が無いように読める。
            origin, checksum = "この表の各パッケージ（同梱している MSYS2 パッケージの集合）", "—"
        else:
            origin, checksum = "**未記録**（台帳に source tarball が無い）", "**未記録**"
        lines.append(
            f"| {component['name']} | {component.get('version') or ''} | {row['license']} | {origin} | {checksum} |"
        )
    lines += [
        "",
        "### 同梱している `LICENSE.txt` について",
        "",
        "Windows 版に同梱している `vendor/portable-git/LICENSE.txt` は、PortableGit の配布物に",
        "含まれていた GNU GPL **v2** の本文であり、同梱している実体（`bash` / `coreutils` 等の",
        "GPL-3.0-or-later）に適用される本文ではない。各構成要素に適用される本文は下の一覧から",
        f"`{LICENSE_TEXTS_DIRNAME}/` を参照すること。このファイルは git-for-windows の配布物の一部",
        "としてそのまま残している。",
        "",
    ]
    return lines


def build_notices(sbom: dict[str, Any], rows: list[dict[str, Any]] | None = None) -> str:
    """SBOM から告知の本文（Markdown）を組む。**手で書き足さない生成物である。**

    ``rows`` は ``_notice_rows()`` の結果。``write_notices()` が同じ行を本文のコピーにも使う
    ので、**同じ走査を 2 度させない**ために渡せるようにしてある（省略すればここで組む）。
    """
    component = sbom["metadata"]["component"]
    version = component.get("version") or ""
    rows = _notice_rows(sbom) if rows is None else rows

    used: dict[str, int] = {}
    for row in rows:
        for license_id in row["ids"]:
            used[license_id] = used.get(license_id, 0) + 1

    lines = [
        "# Third-Party Notices",
        "",
        f"doggies desktop {version} は以下の第三者ソフトウェアを含む。各 license の本文は",
        f"このファイルと同じ場所の `{LICENSE_TEXTS_DIRNAME}/` に同梱してある。",
        "",
        "## 会議後の文字起こし",
        "",
        "- 日本語 [Haas-ja v1.5](https://huggingface.co/third-intelligence/Haas-ja-v1.5-ONNX) "
        "（Third Intelligence、Apache-2.0）。ONNX INT8 版の必要ファイルを無改変で利用。",
        "- 英語 [Parakeet TDT 0.6B v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) "
        "（NVIDIA、[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）。"
        "[ONNX INT8 変換版](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx)を無改変で利用。",
        "",
        "この告知は配布物の SBOM（`sbom.cdx.json`）から機械生成している。**手で書き換えない** ——",
        "同梱物が変われば次のビルドで追随し、本文を持たない license が現れれば生成が落ちる。",
        "",
        "| | |",
        "|---|---|",
        f"| 対象 | {component.get('name', '?')} {version} |",
        f"| build-kind | {_component_prop(component, 'doggies:build-kind') or '?'} |",
        f"| commit | `{_component_prop(component, 'doggies:commit') or '?'}` |",
        f"| SBOM | `{sbom.get('serialNumber', '?')}` |",
        f"| 構成要素 | {len(rows)} 件（SBOM の scope=required と同じ集合） |",
        f"| 生成元 | `{Path(__file__).relative_to(REPO_ROOT).as_posix()}` |",
        "",
    ]
    lines += _notice_corresponding_sources(rows, version)
    lines += [
        "## ライセンス本文",
        "",
        "SPDX License List の標準本文をそのまま同梱している（取得元は repo の",
        f"`{_repo_relative(LICENSE_TEXTS)}/{LICENSE_TEXT_SOURCES}`）。",
        "",
        "| SPDX id | 本文 | 構成要素 |",
        "|---|---|---|",
    ]
    lines += [
        f"| {license_id} | [{LICENSE_TEXTS_DIRNAME}/{license_id}.txt]({LICENSE_TEXTS_DIRNAME}/{license_id}.txt) "
        f"| {count} |"
        for license_id, count in sorted(used.items())
    ]
    lines += ["", "## 構成要素", ""]

    for ecosystem in sorted({row["ecosystem"] for row in rows}):
        members = [row for row in rows if row["ecosystem"] == ecosystem]
        lines += [
            f"### {ecosystem}（{len(members)} 件）",
            "",
            "| 名前 | 版 | license | 本文 | purl |",
            "|---|---|---|---|---|",
        ]
        for row in members:
            purl = row["component"].get("purl") or ""
            lines.append(
                f"| {row['component']['name']} | {row['component'].get('version') or ''} "
                f"| {row['license'] or '—'} | {_notice_text_links(row['ids']) or row['reason'] or '—'} "
                f"| {f'`{purl}`' if purl else '—'} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_notices(dest_dir: Path, *, build_kind: str | None = None) -> Path:
    """``dest_dir`` へ告知と license 本文を書き、NOTICE のパスを返す（``write_sbom`` と同型）。

    ``scripts/doggies-desktop.spec`` がビルド時に呼び、``datas`` で frozen バンドルの
    ``resolve_repo_root()`` 直下（と ``licenses/``）へ同梱する。

    SBOM をもう一度組むが、``build_sbom()`` は決定論（同じ commit・同じ build-kind から同じ
    BOM）なので ``sbom.cdx.json`` と食い違わない。引数で渡し回さないのは、**受け口を増やすと
    「どの SBOM から作った告知か」が呼び出し側の都合で変わる**ため。
    """
    kind = _resolve_build_kind(build_kind)
    sbom = build_sbom(build_kind=kind)
    rows = _notice_rows(sbom)
    text = build_notices(sbom, rows)

    dest_dir.mkdir(parents=True, exist_ok=True)
    texts_dir = dest_dir / LICENSE_TEXTS_DIRNAME
    texts_dir.mkdir(parents=True, exist_ok=True)
    # **byte をそのまま写す。** 読み書きを挟んで改行や encoding を触ると、同梱している本文が
    # 「SPDX が配っている本文」だと言えなくなる。
    for license_id in sorted({lid for row in rows for lid in row["ids"]}):
        (texts_dir / f"{license_id}.txt").write_bytes(_license_text_path(license_id).read_bytes())

    target = dest_dir / NOTICES_FILENAME
    target.write_text(text, encoding="utf-8")
    return target


def refresh_license_texts(path: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """SPDX 標準本文を vendor する（**人の作業**。#2096）。

    **ネットワークを使うのはここだけ**で、生成経路は vendor 済みの本文を読む（#2127 と同じ）。
    必要な id は SBOM の ``required`` から決まるので、依存が動けば必要な本文も自動で動く ——
    足りない本文は生成が落ちて気づく、余った本文はここが名前で報告する。
    """
    import hashlib
    import sys

    target = path or LICENSE_TEXTS
    sbom = build_sbom(build_kind="slim")
    wanted = sorted(
        {
            license_id
            for component in sbom["components"]
            if component.get("scope") == "required"
            for license_id in component_license_ids(component)[0]
        }
    )

    target.mkdir(parents=True, exist_ok=True)
    fetched = datetime.now(UTC).strftime("%Y-%m-%d")
    notes: list[str] = []
    table: list[tuple[str, str, str]] = []
    for license_id in wanted:
        url = SPDX_TEXT_URL.format(license_id=license_id)
        print(f"取得: {url}", file=sys.stderr)
        try:
            body = _download(url, target / f"{license_id}.txt").read_bytes()
        except OSError as exc:
            notes.append(f"取得できない: {license_id} — {url}（{exc}）")
            continue
        table.append((license_id, url, hashlib.sha256(body).hexdigest()))

    stale = sorted(p.stem for p in target.glob("*.txt") if p.stem not in wanted)
    notes += [f"required が使っていない本文が残っている（消してよい）: {name}" for name in stale]

    script = _repo_relative(Path(__file__))
    lines = [
        "# SPDX License List の標準本文（vendor 済み）",
        "",
        f"`{script}` の `write_notices()` が、配布物の `{LICENSE_TEXTS_DIRNAME}/` へこのディレクトリの",
        "本文をコピーする（#2096）。**生成経路はネットワークを見ない**ので、原本をそのまま置いてある。",
        "",
        f"必要な id は SBOM の `scope=required` が使う SPDX id 全部（現在 {len(table)} 件）で、",
        f"**本文の無い id が現れたら生成が落ちる**（fail-closed）。更新は `python3 {script} --refresh-license-texts`。",
        "",
        "**改変しない。** 取得したままの byte 列であることが、この同梱が license の条件を",
        "満たしている根拠になる。",
        "",
        "| ファイル | 取得元 | 取得日 | sha256 |",
        "|---|---|---|---|",
    ]
    lines += [f"| `{lid}.txt` | <{url}> | {fetched} | `{digest}` |" for lid, url, digest in table]
    (target / LICENSE_TEXT_SOURCES).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"licenses": len(table), "wanted": len(wanted), "stale": len(stale)}, notes


def refresh_license_ledger(path: Path | None = None) -> tuple[dict[str, int], list[str]]:
    """ホストから license を読んで台帳へ **merge** する（**人の作業**。#2127）。

    生成が決定論であり続けるために、ホストを見るのはこの関数だけに閉じる。3 つの約束:

    1. **merge であって上書きではない。** ホストで読めなかった項目は既存値を残す ——
       `pywin32` / `colorama` / `tzdata` は macOS に install されないので、macOS で
       refresh するたび消えてしまうと Windows で入れた値が失われる
    2. **lockfile に無い鍵は落とす。** 台帳が死んだ項目で膨らみ続けるのを防ぐ
    3. **残った穴を stderr へ名前で出す。** 「埋まらなかった」ことが人に見える

    返すのは `(件数の要約, 残った穴の名前)`。
    """
    target = path or LICENSE_LEDGER
    ledger = _load_license_ledger(target)
    pypi_before = dict(ledger.get("pypi") or {})
    cargo_before = dict(ledger.get("cargo") or {})

    pypi: dict[str, dict[str, str]] = {}
    gaps: list[str] = []
    kept = 0
    for key, pkg in _shipped_python_packages()[0].items():
        name = pkg["name"]
        previous = pypi_before.get(key)
        if previous and previous.get("source") == LICENSE_SOURCE_PYPI_JSON:
            # **人が一次資料で確認した値は機械の自由文で上書きしない。** `reportlab` は
            # `BSD license (see license.txt ...)`、`python-dateutil` は `Dual License` と
            # しか名乗らず、host に install 済みなので「読めなかったから残る」経路
            # （下の elif）に乗らない。出所の質が違うものを質の低い方で潰さない（#2160）。
            pypi[key] = previous
            kept += 1
        elif value := _pypi_license(name):
            pypi[key] = {"license": value, "source": LICENSE_SOURCE_PYPI_METADATA}
        elif previous:
            pypi[key] = previous  # ホストで読めなかっただけ。既存の観測を捨てない
            kept += 1
        else:
            gaps.append(f"pypi:{key}")
    pypi_kept = kept

    cargo: dict[str, dict[str, str]] = {}
    kept = 0
    for pkg in _cargo_locked_packages():
        version = pkg.get("version", "")
        key = f"{pkg['name']}@{version}"
        kind = _cargo_source_kind(pkg)
        if kind == "git":
            value, source = (
                _cargo_git_license(pkg["name"], version, str(pkg.get("source", ""))),
                LICENSE_SOURCE_CARGO_GIT,
            )
        else:
            value, source = _cargo_license(pkg["name"], version), LICENSE_SOURCE_CARGO_REGISTRY
        if value:
            cargo[key] = {"license": value, "source": source}
        elif previous := cargo_before.get(key):
            cargo[key] = previous
            kept += 1
        elif kind != "workspace":
            gaps.append(f"cargo:{key}")  # registry / git 由来なのに読めない = 穴
        else:
            gaps.append(f"cargo:{key}（workspace member = 自社 crate）")
    cargo_kept = kept

    document = {
        "$comment": (
            "SBOM の license の正本（#2127）。scripts/gen_sbom.py の生成経路はこのファイルだけを読み、"
            "ビルドホスト（importlib.metadata / ~/.cargo/registry）を見ない。"
            "鍵は name@version なので、pin を上げたら鍵が外れて unknown に落ちる（黙って古い値を出さない）。"
            f"更新は `python3 scripts/gen_sbom.py --refresh-licenses`。source は取得機構で、"
            f"{LICENSE_SOURCE_PYPI_METADATA} / {LICENSE_SOURCE_CARGO_REGISTRY} は機械が読んだ値、"
            f"{LICENSE_SOURCE_PYPI_JSON} は pypi.org の JSON API を人が見て書いた値"
            "（install できない platform 専用 package のため）。"
        ),
        "pypi": dict(sorted(pypi.items())),
        "cargo": dict(sorted(cargo.items())),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    summary = {
        "pypi": len(pypi),
        "pypi_kept": pypi_kept,
        "pypi_pruned": len(set(pypi_before) - set(pypi)),
        "cargo": len(cargo),
        "cargo_kept": cargo_kept,
        "cargo_pruned": len(set(cargo_before) - set(cargo)),
        "gaps": len(gaps),
    }
    return summary, sorted(gaps)


def _download(url: str, dest: Path) -> Path:
    """``--refresh-portable-git`` 専用の取得器（**生成経路は呼ばない**）。"""
    import urllib.request

    with urllib.request.urlopen(url) as response, dest.open("wb") as out:  # noqa: S310 - 定数 URL
        while chunk := response.read(1 << 20):
            out.write(chunk)
    return dest


def _sha256_of_url(url: str) -> str:
    """URL の中身を **保存せずに** 流しながら sha256 を取る（``--refresh-portable-git`` 専用）。

    Corresponding Source は 14 件で約 292MB あり、台帳に要るのは digest だけなので
    ディスクに落とさない（憲章 3: 配布先の細い回線と小さなディスクを前提にする）。
    """
    import hashlib
    import urllib.request

    digest = hashlib.sha256()
    with urllib.request.urlopen(url) as response:  # noqa: S310 - 台帳が持つ https の定数 URL
        while chunk := response.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _pacman_db_sections(archive: Path, member: str) -> dict[str, str]:
    """pacman DB（``msys.db`` / ``msys.files``）を ``ディレクトリ名 → 本文`` へ。

    展開は ``tar`` に任せる。MSYS2 は実測（2026-09）で **zstd** を配っており、stdlib の
    ``tarfile`` は zstd を読めない（``compression.zstd`` は 3.14 以降）。圧縮形式が変わっても
    doggies 側が追随せずに済むよう、**どう解凍するかは外の道具に委ねる**（憲章 3）。
    """
    import tempfile

    sections: dict[str, str] = {}
    with tempfile.TemporaryDirectory(dir=archive.parent) as raw:
        root = Path(raw)
        subprocess.run(["tar", "-xf", str(archive), "-C", str(root)], capture_output=True, check=True)
        for path in sorted(root.glob(f"*/{member}")):
            sections[path.parent.name] = path.read_text(encoding="utf-8", errors="replace")
    return sections


def refresh_portable_git_inventory(path: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """PortableGit の同梱物を列挙して台帳へ書く（**人の作業**。#2129）。

    **ネットワークと 7z を使うのはこの関数だけ**で、生成経路は台帳しか読まない（#2127 と
    同じ設計）。macOS で回る —— 起票時の「Windows のビルドか実機が要る」は誤りだった。

    手順は Issue の修正提案 2 のとおり: pin の版から URL を組んで取得 → ``7z l`` の一覧を
    同梱リストで絞る → ``etc/package-versions.txt`` をパッケージ候補にする → ``msys.files``
    で file → package を引き、出荷ファイルを持つものだけ残す → license は ``msys.db`` の
    ``%LICENSE%``。

    返すのは ``(件数の要約, 人が見るべき注記)``。
    """
    import hashlib
    import shutil
    import sys
    import tempfile

    target = path or PORTABLE_GIT_INVENTORY
    spec = next(s for s in NON_LOCKFILE_PINS if s["name"] == "PortableGit")
    version = _resolve_pin(spec)
    if not version:
        raise SystemExit(f"PortableGit の版を {spec['file']} から読めない")
    seven_zip = shutil.which("7z") or shutil.which("7zz")
    if not seven_zip:
        raise SystemExit("7z が要る（macOS なら `brew install sevenzip`）")

    head, _, build = version.rpartition(".")
    asset = f"PortableGit-{version}-64-bit.7z.exe"
    asset_url = PORTABLE_GIT_RELEASE_URL.format(tag=f"v{head}.windows.{build}", asset=asset)

    with tempfile.TemporaryDirectory() as raw:
        work = Path(raw)
        print(f"取得: {asset_url}", file=sys.stderr)
        archive = _download(asset_url, work / asset)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        listing = subprocess.run(
            [seven_zip, "l", "-ba", str(archive)], capture_output=True, text=True, check=True
        ).stdout
        subprocess.run(
            [seven_zip, "x", "-y", f"-o{work / 'meta'}", str(archive), "etc/package-versions.txt"],
            capture_output=True,
            check=True,
        )
        print(f"取得: {MSYS2_DB_URL} / {MSYS2_FILES_URL}", file=sys.stderr)
        desc_by_dir = _pacman_db_sections(_download(MSYS2_DB_URL, work / "msys.db"), "desc")
        files_by_dir = _pacman_db_sections(_download(MSYS2_FILES_URL, work / "msys.files"), "files")
        inventory = build_portable_git_inventory(
            archive_sha256=digest,
            asset_url=asset_url,
            listing=listing,
            package_versions=(work / "meta" / "etc" / "package-versions.txt").read_text(encoding="utf-8"),
            desc_by_dir=desc_by_dir,
            files_by_dir=files_by_dir,
            fetched=datetime.now(UTC).strftime("%Y-%m-%d"),
        )

    # Corresponding Source（GPL v3 §6(d)。#2096）の digest を実際に取得して埋める。
    # **取れなかったものは空のままにして名前で残す** —— 埋めたふりをすると release の
    # 照合が通ってしまい、配った版と違うソースを配る事故になる。
    source_gaps: list[str] = []
    for package in inventory["packages"]:
        print(f"取得: {package['source_url']}", file=sys.stderr)
        try:
            package["source_sha256"] = _sha256_of_url(package["source_url"])
        except OSError as exc:
            source_gaps.append(f"{package['name']}@{package['version']} — {package['source_url']}（{exc}）")

    document = {
        "$comment": (
            "Windows sidecar へ同梱する PortableGit（実体は Git for Windows 由来の MSYS2 ユーザーランド）の"
            "正本（#2129）。scripts/gen_sbom.py の生成経路はこのファイルだけを読み、ホストもネットワークも"
            "7z も見ない。鍵は PortableGit@<version> なので、同梱の版を上げたら鍵が外れて unresolved に"
            "落ちる（黙って古い一覧を出さない）。同梱集合は "
            f"{PORTABLE_GIT_BUNDLE_LIST.relative_to(REPO_ROOT).as_posix()} が正本で、CI の 7z 展開と"
            "このファイルの refresh が同じリストを読む。更新は "
            "`python3 scripts/gen_sbom.py --refresh-portable-git`。"
        ),
        f"PortableGit@{version}": inventory,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "version": version,
        "sha256": inventory["archive_sha256"],
        "packages": len(inventory["packages"]),
        "dropped": len(inventory["dropped"]),
        "files": inventory["shipped_files"],
        "bytes": inventory["shipped_bytes"],
        "unresolved_files": len(inventory["unresolved_files"]),
        "source_sha256": f"{sum(1 for p in inventory['packages'] if p['source_sha256'])}/{len(inventory['packages'])}",
    }
    notes = [f"落とした: {entry['name']}@{entry['version']} — {entry['reason']}" for entry in inventory["dropped"]]
    notes += [f"file→package を引けない出荷ファイル: {name}" for name in inventory["unresolved_files"]]
    notes += [f"Corresponding Source を取れない: {gap}" for gap in source_gaps]
    return summary, notes


# ---------------------------------------------------------------------------
# 同梱物と出荷集合の突合（``--diff-bundle``）
# ---------------------------------------------------------------------------

# **Python の出荷集合は uv.lock から論理的に導いている**（root の ``dependencies`` の推移閉包。
# #2158）。一方 sidecar に実際に詰まるのは PyInstaller の modulegraph が到達したものだけで、
# この 2 つを突き合わせる仕組みが無かった。実際 #2158 では依存の extra を辿っていなかったため
# ``cryptography`` が SBOM・週次スキャン（#2138）・license 台帳のすべてから抜けていて、気付いた
# きっかけは Dependabot の alert だった —— **SBOM 側からは検出できなかった**（#2159）。
#
# | | 生成（決定論） | 検証（ビルド成果物とビルド venv を見る） |
# |---|---|---|
# | Python | uv.lock の推移閉包（``_shipped_python_packages``） | ``--diff-bundle`` が PyInstaller の TOC を読む |
#
# **生成経路（``build_sbom()``）は一切触らない。** #2127 の「生成はホストを見ない」は生成にだけ
# 掛かる原則で、検証は ``--refresh-*`` と同じ「生成とは別の動詞」として分けて置く。
#
# 差は方向で意味が違う（#2159 意思決定 1）:
#
# - **同梱だが SBOM に無い（方向 1）** —— 申告漏れ。情シスへ渡す SBOM が嘘をつき、週次スキャンも
#   告知義務（#2096）もその package を見落とす。**exit 1 で落とす。** allowlist は置かない
#   （申告漏れを固定するだけなので。意思決定 4）
# - **SBOM にあるが非同梱（方向 2）** —— 過大申告。modulegraph は静的に到達したものしか詰めないので、
#   動的 import・data だけの package・platform 専用（``pywin32``）は構造的にここへ落ちる。
#   ゼロにならないし、license と脆弱性の観点では安全側なので、報告だけして exit code に効かせない

#: PyInstaller が ``--workpath`` に残す TOC（Python リテラル。``ast.literal_eval`` で読める）。
BUNDLE_TOC_NAMES = ("PYZ-00.toc", "Analysis-00.toc")

#: TOC の source path から「site-packages の直下の名前」を取る。``\`` は ``/`` へ正規化してから
#: 掛けるので、macOS（``.venv/lib/python3.12/site-packages/PIL/__init__.py``）と
#: Windows（``.venv\Lib\site-packages\PIL\__init__.py``）が同じ規則で通る。
SITE_PACKAGES_RE = re.compile(r"(?:^|/)site-packages/([^/]+)")

#: distribution の実体ではない site-packages 直下（metadata ディレクトリ）。
METADATA_DIR_SUFFIXES = (".dist-info", ".egg-info")

#: 突合の対象にしない TOC のエントリ —— **freezer 自身の実行時機構**（#2159 意思決定 2 の補足）。
#:
#: 2 つある。``PYSOURCE`` は entry script と **必ず注がれる runtime hook**（``PyInstaller/hooks/
#: rthooks/*.py`` と ``_pyinstaller_hooks_contrib/rthooks/*.py``）で、``PyInstaller/fake-modules/``
#: はその rthook が実行時に import する注入用モジュール（``_pyi_rth_utils``）である。
#:
#: どちらも成果物には物理的に入るが、PyInstaller の bootloader 例外の下で配布される PyInstaller
#: 自身の実行時機構であって、modulegraph が見つけた第三者 distribution ではない。しかも
#: **spec の excludes で外すこともできない**（外すと frozen バイナリが起動しない）ので、突合の
#: 対象にすると外しようのない名前が方向 1 に常駐して差が読めなくなる。
#:
#: 残る PYMODULE / EXTENSION / BINARY / DATA / SYMLINK は全部数える（native extension と
#: data だけの package を落とさないため）。
FREEZER_RUNTIME_KIND = "PYSOURCE"
FREEZER_RUNTIME_PATH = "/PyInstaller/fake-modules/"


def _pep503(name: str) -> str:
    """PEP 503 の正規化（``[-_.]+`` → ``-``、小文字）。"""
    return re.sub(r"[-_.]+", "-", name).lower()


def _toc_entries(node: Any, found: list[tuple[str, str, str]]) -> None:
    """TOC のリテラルを再帰的に歩いて ``(name, source, kind)`` を集める。

    **tuple の位置をハードコードしない。** ``Analysis-00.toc`` は 20 要素の tuple で、TOC の
    list はそのうち 6 箇所に散っている（実測: PYMODULE 4,944 / DATA 1,675 / EXTENSION 269 /
    BINARY 51 / SYMLINK 46 / PYSOURCE 8）。この配置は PyInstaller の版で動くので、
    「3 要素すべて ``str`` の tuple」という形だけを頼りに拾う。
    """
    if isinstance(node, tuple) and len(node) == 3 and all(isinstance(item, str) for item in node):
        found.append(node)  # type: ignore[arg-type]
        return
    if isinstance(node, (list, tuple)):
        for child in node:
            _toc_entries(child, found)
    elif isinstance(node, dict):
        for child in node.values():
            _toc_entries(child, found)


def read_bundle_tocs(workpath: Path) -> list[tuple[str, str, str]]:
    """``--workpath`` に残った TOC を読む（``ast`` だけ。PyInstaller を import しない）。"""
    found: list[tuple[str, str, str]] = []
    for name in BUNDLE_TOC_NAMES:
        path = workpath / name
        if not path.is_file():
            raise FileNotFoundError(path)
        _toc_entries(ast.literal_eval(path.read_text(encoding="utf-8")), found)
    return list(dict.fromkeys(found))


#: **``packages_distributions()`` が引けない site-packages 直下の名前 → distribution。**
#:
#: ``importlib.metadata`` は dist-info に ``top_level.txt`` が在ればそれだけを見て、RECORD からの
#: 推測をしない（``_top_level_declared(dist) or _top_level_inferred(dist)``）。``pywin32`` の
#: ``top_level.txt`` が並べるのは**モジュール名**（``win32api`` / ``pythoncom`` / ``win32com`` …）で、
#: site-packages に実在するディレクトリ名 ``win32``（実体の置き場）と ``pywin32_system32``（DLL の
#: 置き場）は 1 行も無い。だから「同梱しているのに非同梱と申告される」（#2168）。
#:
#: **表に置くのは実測で引けなかった綴りだけ**（``_LICENSE_ALIASES`` と同じ規律）。``win32com`` /
#: ``pythoncom`` は ``top_level.txt`` に在って引けるので置かない —— 予防で広げると、表が「引けた
#: かどうか」ではなく「誰かの思い込み」を記録する場所に変わる。
#:
#: 実測: run 35050032474 / job 104648196480 の Windows レッグで ``unresolved_directories`` に
#: 出たのは ``pywin32_system32`` と ``win32`` の 2 つだけ（pywin32 311 の wheel の
#: ``top_level.txt`` を実際に開いて、この 2 つが無いことも確認した）。
_DISTRIBUTION_ALIASES: dict[str, str] = {
    "win32": "pywin32",
    "pywin32_system32": "pywin32",
}


def _distribution_key(directory: str) -> str:
    """site-packages 直下の名前 → ``packages_distributions()`` の鍵（top-level の import 名）。

    ディレクトリ（``PIL``）のほか、単一モジュール（``six.py``）と site-packages 直下に置かれた
    拡張モジュール（``_cffi_backend.cpython-312-darwin.so``）も鍵に落とす。
    """
    if directory.endswith(".py"):
        return directory[:-3]
    return directory.split(".", 1)[0]


def build_bundle_diff(
    *,
    entries: list[tuple[str, str, str]],
    packages_distributions: dict[str, list[str]],
    declared: list[str],
) -> dict[str, Any]:
    """TOC のエントリと SBOM の出荷集合の差を取る（**純粋関数**。ホストもディスクも見ない）。

    ``packages_distributions`` は ``importlib.metadata.packages_distributions()`` の形
    （top-level の import 名 → distribution 名の list）。**list の全要素を採る**
    （1 つの import 名を複数の distribution が提供することがある）。
    """
    directories: set[str] = set()
    dropped_outside = 0
    skipped = 0
    for _name, source, kind in entries:
        path = source.replace("\\", "/")
        if kind == FREEZER_RUNTIME_KIND or FREEZER_RUNTIME_PATH in path:
            skipped += 1
            continue
        matched = SITE_PACKAGES_RE.search(path)
        if not matched:
            # stdlib・doggies 自身・hook の data。**件数だけ残す**（#2159 意思決定 5）。
            # 全列挙すると数千件のノイズで差が読めなくなるが、「落とした」事実は残す（原則 5）。
            dropped_outside += 1
            continue
        directory = matched.group(1)
        if directory.endswith(METADATA_DIR_SUFFIXES):
            skipped += 1
            continue
        directories.add(directory)

    bundled: set[str] = set()
    aliased: list[str] = []
    unresolved: list[str] = []
    for directory in sorted(directories):
        key = _distribution_key(directory)
        names = packages_distributions.get(key)
        if names:
            bundled |= {_pep503(name) for name in names}
        elif alias := _DISTRIBUTION_ALIASES.get(key):
            # metadata では引けないが、実測で持ち主が分かっている綴り（#2168）。
            # **引いた経路が違うことを出力に残す**（原則 5: 判断と分岐を残す）。
            bundled.add(_pep503(alias))
            aliased.append(f"{directory} → {alias}")
        else:
            # 詰めたのに名前を引けない。**黙って落とさず名前で残す**（原則 5）。ビルドと違う
            # venv でこのコマンドを走らせた場合はここが立つので、方向 1 が静かに縮む事故に気付ける。
            unresolved.append(directory)

    declared_names = {_pep503(name) for name in declared}
    return {
        "bundled": sorted(bundled),
        "declared": sorted(declared_names),
        "missing_from_sbom": sorted(bundled - declared_names),
        "not_bundled": sorted(declared_names - bundled),
        "directories": len(directories),
        "dropped_outside": dropped_outside,
        "skipped": skipped,
        "aliased_directories": aliased,
        "unresolved_directories": unresolved,
    }


def _emit_summary(text: str) -> None:
    """stdout と ``GITHUB_STEP_SUMMARY`` の両方へ（``scripts/dep_scan.py`` の同名関数と同型）。

    **stdout の encoding に依存させない。** Windows の既定 stdout は cp1252 で、日本語の要約を
    ``write()`` すると ``UnicodeEncodeError`` で落ちる（run 35047717780 の Windows レッグ。
    突合そのものは通っていたのに、結果を出す所で死んで差が読めなかった）。バイト列で書く。
    """
    import os
    import sys

    if stream := getattr(sys.stdout, "buffer", None):
        stream.write(text.encode("utf-8"))
        stream.flush()
    else:  # 差し替えられた stdout（pytest の capsys 等）は buffer を持たないことがある
        sys.stdout.write(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def _bundle_diff_report(workpath: Path, diff: dict[str, Any]) -> str:
    """突合の結果を Markdown で。**件数だけでなく名前まで出す**（原則 5）。"""

    def names(key: str) -> str:
        return "\n".join(f"- `{name}`" for name in diff[key]) or "- （なし）"

    return "\n".join(
        [
            f"## sidecar の同梱物 と SBOM の出荷集合の差（{workpath}、#2159）",
            "",
            f"詰めた distribution: **{len(diff['bundled'])} 件**（site-packages 直下 {diff['directories']} 件から）",
            names("bundled"),
            "",
            f"### 方向 1: 同梱だが SBOM に無い —— {len(diff['missing_from_sbom'])} 件（申告漏れ。空でなければ落とす）",
            names("missing_from_sbom"),
            "",
            f"### 方向 2: SBOM にあるが非同梱 —— {len(diff['not_bundled'])} 件（過大申告。報告のみ）",
            names("not_bundled"),
            "",
            f"site-packages 外で落としたエントリ: {diff['dropped_outside']} 件"
            f"（stdlib・doggies 自身・hook の data）／ 数えなかったエントリ: {diff['skipped']} 件"
            "（PYSOURCE と metadata ディレクトリ）",
            f"対応表で引いた site-packages 直下: {len(diff['aliased_directories'])} 件"
            f" {diff['aliased_directories']}（metadata の top_level.txt に無い綴り。#2168）",
            f"distribution を引けなかった site-packages 直下: {len(diff['unresolved_directories'])} 件"
            f" {diff['unresolved_directories']}",
            "",
        ]
    )


def diff_bundle(workpath: Path) -> int:
    """PyInstaller が詰めたものと SBOM の出荷集合を突き合わせる（人と CI の作業。生成はしない）。

    **ビルドに使った venv で走らせる前提**（CI では ``uv run``）。``packages_distributions()``
    はその環境の install 済み distribution からしか引けないので、別の venv で走らせると
    ``unresolved_directories`` に名前が溜まる形で表に出る。
    """
    import sys

    try:
        entries = read_bundle_tocs(workpath)
    except FileNotFoundError as error:
        print(f"TOC が無い: {error} （PyInstaller の --workpath を渡す）", file=sys.stderr)
        return 1
    from importlib.metadata import packages_distributions

    diff = build_bundle_diff(
        entries=entries,
        packages_distributions=packages_distributions(),
        declared=[pkg["name"] for pkg in _shipped_python_packages()[0].values()],
    )
    _emit_summary(_bundle_diff_report(workpath, diff))
    if diff["missing_from_sbom"]:
        print(
            f"同梱しているのに SBOM に無い distribution が {len(diff['missing_from_sbom'])} 件ある"
            "（spec の excludes で外すか、出荷集合の導出を直す）",
            file=sys.stderr,
        )
        return 1
    return 0


def _report_refresh(target: Path, summary: dict[str, Any], notes: list[str]) -> int:
    """refresh（人の作業）の結果を stderr へ。件数だけでなく**名前**まで出す（原則 5）。"""
    import sys

    print(f"{target.relative_to(REPO_ROOT)} を更新した", file=sys.stderr)
    for key, value in summary.items():
        print(f"  {key:16} {value}", file=sys.stderr)
    for note in notes:
        print(f"  {note}", file=sys.stderr)
    return 0


def _print_sbom_summary(sbom: dict[str, Any]) -> None:
    """``--summary``。ecosystem ごとの件数と、SBOM 自身の自己申告を stderr へ。"""
    import sys

    by_eco: dict[str, int] = {}
    for component in sbom["components"]:
        eco = _component_prop(component, "doggies:ecosystem") or "?"
        by_eco[eco] = by_eco.get(eco, 0) + 1
    print(f"components: {len(sbom['components'])}", file=sys.stderr)
    for eco, count in sorted(by_eco.items(), key=lambda kv: -kv[1]):
        print(f"  {eco:18} {count:4}", file=sys.stderr)
    for prop in sbom["metadata"]["properties"]:
        print(f"  {prop['name']}: {prop['value']}", file=sys.stderr)


def _dispatch_refresh(args: argparse.Namespace) -> int | None:
    """``--refresh-*``（人の作業）なら実行して exit code を返す。生成なら ``None``。

    **取得は生成とは別の動詞**（#2127）。ネットワークとビルドホストを見るのはこの分岐の先
    だけで、``build_sbom`` は台帳しか読まない。落としたもの・埋まらなかった穴は
    ``_report_refresh`` が件数ではなく**名前で**出す（AGENTS.md 原則 5）。
    """
    if args.refresh_license_texts:
        return _report_refresh(LICENSE_TEXTS, *refresh_license_texts())
    if args.refresh_portable_git:
        return _report_refresh(PORTABLE_GIT_INVENTORY, *refresh_portable_git_inventory())
    if args.refresh_licenses:
        # **埋まらなかった穴を名前で出す。** 件数だけでは「どのホストで refresh すべきか」が
        # 分からない（pywin32 等は Windows でしか読めない）。
        summary, gaps = refresh_license_ledger()
        return _report_refresh(LICENSE_LEDGER, summary, [f"未解決: {gap}" for gap in gaps])
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--output", type=Path, help="書き出し先（省略時は stdout）")
    parser.add_argument(
        "--build-kind",
        default="slim",
        choices=("fat", "slim"),
        help="配布形態（#1843 の決定 10。既定 slim）",
    )
    parser.add_argument("--summary", action="store_true", help="人間向けの要約を stderr へ出す")
    parser.add_argument(
        "--refresh-licenses",
        action="store_true",
        help=f"ホストから license を読んで {LICENSE_LEDGER.name} を更新する（人の作業。生成はしない）",
    )
    parser.add_argument(
        "--notices",
        type=Path,
        metavar="DIR",
        help=f"{NOTICES_FILENAME} と {LICENSE_TEXTS_DIRNAME}/ を DIR へ書く（配布ビルドは spec が呼ぶ）",
    )
    parser.add_argument(
        "--corresponding-sources",
        action="store_true",
        help="告知が提供を約束している GPL / LGPL のソース一覧を TSV で出す（release workflow 用）",
    )
    parser.add_argument(
        "--refresh-license-texts",
        action="store_true",
        help=f"SPDX の標準本文を {LICENSE_TEXTS.name}/ へ vendor する（人の作業。生成はしない）",
    )
    parser.add_argument(
        "--refresh-portable-git",
        action="store_true",
        help=f"PortableGit の同梱物を列挙して {PORTABLE_GIT_INVENTORY.name} を更新する（人の作業。生成はしない）",
    )
    parser.add_argument(
        "--diff-bundle",
        type=Path,
        metavar="WORKPATH",
        help="PyInstaller の --workpath の TOC を読み、詰めた distribution と出荷集合の差を出す（生成はしない）",
    )
    args = parser.parse_args()

    if args.diff_bundle:
        # **同梱だが SBOM に無い**（申告漏れ）が 1 件でもあれば非ゼロで終わる（#2159 意思決定 1）。
        return diff_bundle(args.diff_bundle)

    if args.corresponding_sources:
        # `asset` 1 行 ＋ `source` n 行の TSV。**shell が読める形で出す** —— release 側に
        # JSON パーサを持ち込むと、対象を選ぶ規則が YAML の中でもう一度書かれることになる。
        sbom = build_sbom(build_kind=args.build_kind)
        version = sbom["metadata"]["component"].get("version") or ""
        print(f"asset\t{CORRESPONDING_SOURCES_ASSET.format(version=version)}")
        for entry in corresponding_sources(sbom):
            print(f"source\t{entry['url']}\t{entry['sha256']}")
        return 0

    if args.notices:
        import sys

        target = write_notices(args.notices, build_kind=args.build_kind)
        print(f"{target} を書いた（本文は {target.parent / LICENSE_TEXTS_DIRNAME}）", file=sys.stderr)
        return 0

    if (code := _dispatch_refresh(args)) is not None:
        return code

    sbom = build_sbom(build_kind=args.build_kind)
    text = json.dumps(sbom, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")

    if args.summary:
        _print_sbom_summary(sbom)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
