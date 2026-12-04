#!/usr/bin/env python3
"""依存の既知脆弱性を週次で走査し、発見を GitHub Issue で受け取る（#2132 / #2134）。

**なぜ要るか**: 憲章 3（minimum deps / minimum license）の検査は #2127 / #2128 で
PR ゲートとして着地したが、それは「誰かが PR を出したとき」しか動かない。依存の腐りは
repo の commit ではなく**外部 advisory DB の現在の中身**で進むので、PR が無い週は何も
測られない。ここが埋めるのはその穴であって、license の検査は PR ゲートのままにする
（入る瞬間に止めるのが #2128 の設計意図で、週 1 の検知に落とすと後退する）。

**doggies を import しない。標準ライブラリだけで完結させる。**
``gen_sbom.py`` と同じ理由で、CI が ``uv pip install -e .``
（codex の git ビルドを含む依存ツリー全部）を払わずに走れるようにする。依存解決の失敗が
「脆弱性が出た」と区別できない偽アラームになるのを避ける。``gen_sbom`` は同じ制約で書かれて
いるので **import してよい**（出荷集合の定義を 2 箇所に持たないために、むしろ import する）。

## 何を走査するか

走査対象は **SBOM が数える 3 本の lockfile と同じ集合**である（``SOURCES``）。「同梱物」の
定義を SBOM の 1 箇所に保つため（憲章 3「同梱物は SBOM で数える」）で、dev の含有も
``gen_sbom.py`` の「何を出荷集合とみなすか」の表に従う。対象外にした lockfile は
``OUT_OF_SCOPE_LOCKFILES`` に**名前と理由を書いて残す** —— 黙って落とすと「対象外」と
「見落とし」を区別できない（憲章 5）。

Python の出荷集合だけはツールに任せられない。``uv.lock`` を読める audit ツールが無く、
かつ「root の ``dependencies`` の推移閉包・root の extra は入れず、依存が要求する extra は辿る」という定義は
``gen_sbom._shipped_python_packages()`` にしか無いためで、``emit-requirements`` が
その関数の出力をそのまま ``name==version`` へ書き出して pip-audit に食わせる。
同じ関数を呼ぶので、SBOM と走査対象は**原理的にずれない**。

出荷集合は uv.lock の resolution fork で同名の版違いを持ちうる（onnxruntime の win32 / 他）。
pip-audit は 1 つの要求ファイルに同名が 2 行あると走査せずに終了するので、
``emit-requirements`` は同名の i 番目の版を ``requirements-i.txt`` へ振り分けて書き、
workflow はファイルごとに pip-audit を回して ``requirements-i.json`` を置く（#2297）。
``report --pip-audit-dir`` は要求ファイルを正本にして、対の JSON が 1 本でも欠けたら赤にする。
走らなかった分割ファイルを「該当なし」と区別できなくなるため。

## 発見は失敗ではない

finding があっても exit 0 で返す（#2132 意思決定 2）。赤くするのはツール・ネットワーク・
GitHub API の失敗だけで、その赤だけが Slack へ流れる。受け取り口を Issue に一本化しないと、
毎週 Slack が鳴って「無視する習慣」ができる（canary の docstring と同じ懸念）。
audit 系ツールはどれも finding があると非 0 で終了するので、**workflow 側は exit code を
握りつぶし、成否の判定はこのスクリプトが「JSON を読めたか」で行う**。

## 受け取り口は 1 本の rolling Issue

発見は **常に 1 本の Issue** に集約する（#2134 意思決定 1。#2132 の「1 advisory = 1 Issue」を
差し替えた）。初回の実測で 54 件立つことが分かり、直す行為（版を上げる）はパッケージ単位で
一度に複数 advisory を消すので、Issue を 54 本並べても優先順位は「一覧を眺めて決める」に
帰着する。一覧そのものが Issue なら一手で済む。advisory 単位の細かい記録は Dependabot
alerts が既に持っているので、同じ粒度を Issue で二重に持たない。

その Issue の本文が **run ごとに書き換わる一覧**で、末尾に 2 つの機械マーカーを置く:

- ``<!-- dep-scan: rolling -->`` —— この Issue が受け取り口であることの目印
- ``<!-- dep-scan-keys: {ecosystem}/{name}@{version}/{advisory} ... -->`` —— 前回の鍵集合

``gh issue list --state all --label dependencies`` で取得した本文と**ローカルで**照合し
（GitHub の search index 遅延に依存しないため）、鍵集合の差分がゼロなら本文もコメントも
触らない。差分があったときだけ本文を置換し、新規 / 解消を id 付きでコメントする
（意思決定 5。変化の無い週に通知を飛ばして「無視する習慣」を作らない）。0 件になったら
close し、閉じた後に発見が出たら**同じ Issue を開き直す**（履歴を 1 箇所に保つ）。
rolling Issue が複数 open していたら**番号最小の 1 本だけ**を使い、残りは名前を log に
残して触らない（意思決定 4。人為ミスで監視を止めない）。
rolling Issue と見なすのは**マーカー AND 題が ``ROLLING_TITLE`` と完全一致 AND author が
workflow の bot** の 3 条件を満たす Issue だけ（#2137。マーカーを引用しただけの人の Issue を乗っ取らない）。

won't-fix を Issue の状態で表すことはできなくなった（close しても開き直す）。無視したい
advisory の表現（ignore リスト）は、最初の won't-fix が出た時点で別 Issue にする
（意思決定 2。新規ファイルは要件が出てから）。

severity のしきい値は持たない（意思決定 5）。ツール間で severity の語彙が揃う保証が無い
ので、全件起票して severity は**出力にあるものだけ**載せる。無いものを ``unknown`` へ
丸めない。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

logger = logging.getLogger("dep_scan")


class DepScanError(Exception):
    """走査を続行できない失敗（ツール出力が読めない / gh が落ちた）。

    finding の存在はここに来ない。**赤くするのは機械の失敗だけ**（意思決定 2）。
    """


@dataclass(frozen=True)
class Source:
    """走査単位。``lockfile`` は repo root 相対で、SBOM が数える 3 本と一致する。"""

    id: str
    ecosystem: str
    lockfile: str
    #: dev 依存を走査に含めるか。``gen_sbom.py`` の出荷集合の表が正本。
    dev_included: bool

    @property
    def audit_flags(self) -> tuple[str, ...]:
        """ツールへ渡す走査範囲の指定。

        **dev の含有はこの 1 箇所が正本**で、workflow の起動引数はテストがこの値と
        突き合わせる。同じ事実を yaml と Python が別々に持つと、片方だけ直したときに
        「SBOM に載っているのに走査されない依存」が静かに生まれる。
        """
        if self.ecosystem == "npm" and not self.dev_included:
            return ("--omit=dev",)
        return ()


#: SBOM が数える 3 本（``gen_sbom.py`` の「何を出荷集合とみなすか」）と同じ集合。
SOURCES: tuple[Source, ...] = (
    # 出荷集合は gen_sbom._shipped_python_packages()（root dependencies の推移閉包。
    # root の extra は入れず、依存の extra は辿る）
    Source(id="pypi", ecosystem="pypi", lockfile="uv.lock", dev_included=False),
    # vite が dist/ へ載せるのは prod のみ。dev は配布物に載らない
    Source(id="desktop", ecosystem="npm", lockfile="desktop/package-lock.json", dev_included=False),
    # Cargo.lock は dev-dependencies を区別せず、tauri の build がリンクする
    Source(id="desktop-tauri", ecosystem="cargo", lockfile="desktop/src-tauri/Cargo.lock", dev_included=True),
)

#: **意図的に走査しない** lockfile。黙って落とすと「対象外」と「見落とし」を区別できない
#: ので、名前と理由をここに残す（憲章 5）。
OUT_OF_SCOPE_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("rust/doggies-systap/Cargo.lock", "SBOM に無い（同梱物の定義は SBOM が持つ。#2132 意思決定 3）"),
)

#: advisory id の綴りから canonical な advisory ページを導く。導けないものに URL を
#: でっち上げない（``None`` のまま持つ）。
_ADVISORY_URL_RULES: tuple[tuple[str, str], ...] = (
    ("GHSA-", "https://github.com/advisories/{id}"),
    ("RUSTSEC-", "https://rustsec.org/advisories/{id}.html"),
    ("PYSEC-", "https://osv.dev/vulnerability/{id}"),
    ("CVE-", "https://osv.dev/vulnerability/{id}"),
)

#: log に出す advisory の一行要約の上限。cargo / pip-audit の description は数十行ある
#: ことがあり、そのまま流すと log が読めなくなる。Issue 本文には載せない（意思決定 3。
#: 説明は advisory の URL で辿れるし、54 件ぶん貼ると本文の上限に早く近づく）。
_SUMMARY_MAX = 300


def _advisory_url(advisory_id: str, tool_url: str | None = None) -> str | None:
    """advisory ページの URL。綴りから導けるものを優先する。

    ツールが返す ``url`` は advisory ページとは限らない（cargo-audit は upstream の
    issue を指す）。canonical なページを先に当て、綴りが未知のときだけツールの値を使う。
    """
    for prefix, template in _ADVISORY_URL_RULES:
        if advisory_id.startswith(prefix):
            return template.format(id=advisory_id)
    return tool_url or None


def _summarize(text: str | None) -> str:
    if not text:
        return ""
    flat = " ".join(text.split())
    return flat if len(flat) <= _SUMMARY_MAX else flat[: _SUMMARY_MAX - 1] + "…"


@dataclass(frozen=True)
class Finding:
    """正規化した 1 件の発見。

    ``severity`` / ``url`` / ``fix_versions`` は **ツール出力に無ければ「無い」まま持つ**。
    ``unknown`` へ丸めると、語彙の揃わない severity を揃っているかのように見せてしまう。
    """

    source_id: str
    ecosystem: str
    name: str
    version: str
    lockfile: str
    advisory: str
    url: str | None = None
    aliases: tuple[str, ...] = ()
    severity: str | None = None
    fix_versions: tuple[str, ...] = ()
    #: 修正版の版が分からないが「修正はある」ことだけツールが言う場合（npm audit）。
    fix_available: bool | None = None
    summary: str = ""

    @property
    def key(self) -> str:
        """rolling Issue の本文に残す機械キー。変化検出はこれだけを見る。"""
        return f"{self.ecosystem}/{self.name}@{self.version}/{self.advisory}"

    @property
    def component(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def fix_text(self) -> str:
        if self.fix_versions:
            return ", ".join(f"`{v}`" for v in self.fix_versions)
        if self.fix_available:
            return "あり（版はツール出力に無い。advisory を参照）"
        return "修正版なし"

    @property
    def row(self) -> str:
        """rolling Issue の表の 1 行（意思決定 3 の 4 列。説明文は載せない）。"""
        advisory = f"[{self.advisory}]({self.url})" if self.url else f"`{self.advisory}`"
        severity = f"`{self.severity}`" if self.severity else "（ツール出力に無い）"
        return f"| `{self.component}` | {advisory} | {severity} | {self.fix_text} |"


def _source(source_id: str) -> Source:
    for source in SOURCES:
        if source.id == source_id:
            return source
    raise DepScanError(f"未知の走査対象 id: {source_id}（既知: {[s.id for s in SOURCES]}）")


# ---------------------------------------------------------------------------
# 走査対象の書き出し（pypi）
# ---------------------------------------------------------------------------


def _load_gen_sbom() -> Any:
    """``scripts/gen_sbom.py`` を spec から直接ロードする。

    ``scripts/`` は package ではない。``gen_sbom`` は doggies を import しないので、
    ここから読んでも依存ツリーを払わずに済む（この読み込み方自体がその性質を示す）。
    """
    path = Path(__file__).resolve().parent / "gen_sbom.py"
    spec = importlib.util.spec_from_file_location("dep_scan_gen_sbom", path)
    if not (spec and spec.loader):
        raise DepScanError(f"gen_sbom.py を読み込めない: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def shipped_python_requirements() -> list[str]:
    """Python の走査対象を ``name==version`` で返す（SBOM の出荷集合そのもの）。"""
    packages, stats = _load_gen_sbom()._shipped_python_packages()
    if not packages:
        raise DepScanError(f"uv.lock から出荷集合を読めない: {stats}")
    logger.info("pypi 走査対象: %d 件（uv.lock の locked %s 件から）", len(packages), stats.get("locked_total"))
    # 鍵は name@version（uv.lock の resolution fork で同名が複数あるため。#2159）。
    # 走査対象は版ごとに 1 行にする —— 同名の版違いは別の脆弱性を持ちうる。
    return [f"{meta['name']}=={meta.get('version', '')}" for meta in packages.values()]


#: ``emit-requirements --out-dir`` が書く要求ファイル。pip-audit の結果は同じ stem の ``.json``（#2297）。
REQUIREMENTS_GLOB = "requirements-*.txt"


def split_requirements(lines: Sequence[str]) -> list[list[str]]:
    """同名の i 番目の版を i 番目の組へ振り分ける。どの組の中でも同名は 1 行だけになる。"""
    groups: list[list[str]] = []
    seen: dict[str, int] = {}
    for line in lines:
        name = line.partition("==")[0]
        index = seen.get(name, 0)
        seen[name] = index + 1
        if index == len(groups):
            groups.append([])
        groups[index].append(line)
    return groups


def emit_requirements(out_dir: Path) -> list[Path]:
    """出荷集合を、pip-audit が受け付ける（同名が 1 行だけの）要求ファイル群に書き出す。"""
    stale = sorted(out_dir.glob(REQUIREMENTS_GLOB.replace(".txt", ".*")))
    if stale:
        # 分割数が減ったときに前回の残りを集計すると、SBOM と走査対象がずれる（憲章 4: 上書きしない）。
        raise DepScanError(f"出力先に前回の要求ファイルが残っている: {', '.join(p.name for p in stale)}（{out_dir}）")
    groups = split_requirements(shipped_python_requirements())
    split_names = sorted({line.partition("==")[0] for group in groups[1:] for line in group})
    logger.info(
        "pypi 要求ファイル: %d 本（同名の版違いで分けた名前: %s）",
        len(groups),
        ", ".join(split_names) or "なし",
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index, group in enumerate(groups, start=1):
        path = out_dir / f"requirements-{index}.txt"
        path.write_text("\n".join(group) + "\n", encoding="utf-8")
        logger.info("%s: %d 行", path.name, len(group))
        paths.append(path)
    return paths


def pip_audit_outputs(directory: Path) -> list[Path]:
    """要求ファイルごとの pip-audit 出力（対の ``.json``）を返す。要求ファイルが無ければ走査の失敗。"""
    requirements = sorted(directory.glob(REQUIREMENTS_GLOB))
    if not requirements:
        raise DepScanError(f"pip-audit の要求ファイルが無い: {directory}/{REQUIREMENTS_GLOB}")
    outputs = [path.with_suffix(".json") for path in requirements]
    logger.info("pip-audit 出力: %d 本（%s）", len(outputs), ", ".join(path.name for path in outputs))
    # .json が欠けていても読めなくても、読む段で DepScanError になる（_load_json）。
    return outputs


# ---------------------------------------------------------------------------
# ツール出力の正規化
# ---------------------------------------------------------------------------


def _load_json(path: Path, tool: str) -> Any:
    """ツールの JSON 出力を読む。読めないことは**走査の失敗**として扱う（AC-5）。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DepScanError(f"{tool} の出力を読めない: {path} ({exc})") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        head = raw[:200].replace("\n", " ")
        raise DepScanError(f"{tool} の出力が JSON として読めない: {path} ({exc}) head={head!r}") from exc


def normalize_pip_audit(payload: Any, source: Source) -> list[Finding]:
    """``pip-audit -f json`` の出力を正規化する。severity は出力に無いので持たない。"""
    findings: list[Finding] = []
    for dep in payload.get("dependencies", []):
        if reason := dep.get("skip_reason"):
            logger.warning("pypi: %s を走査できなかった（%s）", dep.get("name"), reason)
            continue
        for vuln in dep.get("vulns", []) or []:
            advisory = vuln.get("id", "")
            findings.append(
                Finding(
                    source_id=source.id,
                    ecosystem=source.ecosystem,
                    name=dep.get("name", ""),
                    version=dep.get("version", ""),
                    lockfile=source.lockfile,
                    advisory=advisory,
                    url=_advisory_url(advisory),
                    aliases=tuple(vuln.get("aliases", []) or []),
                    fix_versions=tuple(vuln.get("fix_versions", []) or []),
                    summary=_summarize(vuln.get("description")),
                )
            )
    return findings


def _npm_lockfile_versions(payload: Any) -> dict[str, str]:
    """``package-lock.json`` の ``node_modules/...`` パス → 版。"""
    return {path: meta.get("version", "") for path, meta in (payload.get("packages") or {}).items()}


def normalize_npm_audit(payload: Any, source: Source, lockfile_versions: dict[str, str]) -> list[Finding]:
    """``npm audit --json``（auditReportVersion 2）の出力を正規化する。

    **版はレポートから取れない。** npm が返すのは脆弱な *range* と ``nodes``（lockfile 内の
    パス）だけなので、版は ``nodes`` のパスで ``package-lock.json`` を引いて確定する。
    range から実版を解くには semver 実装が要り、stdlib 縛りを破ることになる。機械キーが
    ``name@version`` である以上、ここを曖昧にはできない。

    ``via`` が文字列の項目は「他の package の脆弱性の影響を受ける」という波及の記録であって
    advisory ではないので finding にしない（advisory 側で既に 1 件起票されている）。
    """
    findings: list[Finding] = []
    for name, vuln in (payload.get("vulnerabilities") or {}).items():
        advisories = [via for via in vuln.get("via", []) if isinstance(via, dict)]
        if not advisories:
            logger.info("npm(%s): %s は波及のみ（固有の advisory 無し）", source.id, name)
            continue
        nodes = vuln.get("nodes") or []
        versions = []
        for node in nodes:
            if (version := lockfile_versions.get(node)) is None:
                logger.warning("npm(%s): %s の版を %s から引けない（node=%s）", source.id, name, source.lockfile, node)
                continue
            versions.append(version)
        if not versions:
            logger.warning("npm(%s): %s の版を 1 つも確定できず、起票しない", source.id, name)
            continue
        fix = vuln.get("fixAvailable")
        fix_versions: tuple[str, ...] = ()
        if isinstance(fix, dict) and fix.get("name") == name and fix.get("version"):
            fix_versions = (fix["version"],)
        for version in versions:
            for via in advisories:
                findings.append(
                    Finding(
                        source_id=source.id,
                        ecosystem=source.ecosystem,
                        name=name,
                        version=version,
                        lockfile=source.lockfile,
                        advisory=_npm_advisory_id(via),
                        url=via.get("url"),
                        severity=via.get("severity") or vuln.get("severity"),
                        fix_versions=fix_versions,
                        fix_available=bool(fix),
                        summary=_summarize(via.get("title")),
                    )
                )
    return findings


def _npm_advisory_id(via: dict[str, Any]) -> str:
    """npm advisory の id。GHSA を鍵にしたいので URL から拾い、無ければ npm の番号。"""
    url = via.get("url") or ""
    if match := re.search(r"(GHSA-[0-9a-z-]+)", url):
        return match.group(1)
    return f"NPM-{via.get('source', 'unknown')}"


def normalize_cargo_audit(payload: Any, source: Source) -> list[Finding]:
    """``cargo audit --json`` の出力を正規化する。

    ``warnings``（unmaintained / unsound / yanked）は脆弱性ではないので起票しない。
    件数だけ log に残す（落としたことを残す）。
    """
    for kind, items in (payload.get("warnings") or {}).items():
        if items:
            logger.info("cargo: warning %s が %d 件（脆弱性ではないので起票しない）", kind, len(items))
    findings: list[Finding] = []
    for item in (payload.get("vulnerabilities") or {}).get("list", []):
        advisory = item.get("advisory") or {}
        package = item.get("package") or {}
        advisory_id = advisory.get("id", "")
        findings.append(
            Finding(
                source_id=source.id,
                ecosystem=source.ecosystem,
                name=package.get("name", ""),
                version=package.get("version", ""),
                lockfile=source.lockfile,
                advisory=advisory_id,
                url=_advisory_url(advisory_id, advisory.get("url")),
                aliases=tuple(advisory.get("aliases", []) or []),
                fix_versions=tuple((item.get("versions") or {}).get("patched", []) or []),
                summary=_summarize(advisory.get("title")),
            )
        )
    return findings


def dedupe(findings: list[Finding]) -> list[Finding]:
    """同じ鍵の finding を 1 件に畳む（同一 advisory が複数経路で出ることがある）。"""
    seen: dict[str, Finding] = {}
    for finding in findings:
        if finding.key in seen:
            logger.info("同一 run 内の重複を畳んだ: %s", finding.key)
            continue
        seen[finding.key] = finding
    return list(seen.values())


#: CLI 入力と走査対象を対応づける id。``collect()`` と入力の事前検査で共有する。
PYPI_SOURCE_ID = "pypi"
CARGO_SOURCE_ID = "desktop-tauri"

# ---------------------------------------------------------------------------
# GitHub Issue
# ---------------------------------------------------------------------------

#: 起票に付けるラベル。**新しいラベルを作らない**（repo に無いラベルを指定すると gh が失敗する）。
ISSUE_LABELS = ("dependencies", "system")

#: rolling Issue の題。run が本文を書き換えるだけなので、題は発見の中身に依存しない。
ROLLING_TITLE = "deps: 既知脆弱性のある依存（週次スキャン）"

#: 「この Issue が受け取り口である」ことの目印。本文のどこにあってもよい。
ROLLING_MARKER = "<!-- dep-scan: rolling -->"

#: rolling Issue を作った author の綴り（#2137）。``gh issue list --json author`` の ``author.login``
#: での綴りで、REST API では ``github-actions[bot]`` と綴る。workflow が ``GITHUB_TOKEN`` で起票する
#: から、この綴りになる。token を変えたら綴りも変わる。``author.is_bot`` だけでは判定しない
#: （dependabot など別の bot も通るため）。
ROLLING_AUTHOR = "app/github-actions"

#: 前回の鍵集合。変化検出はここだけを読む（表の行ではなく鍵一覧が正本）。
_KEYS_RE = re.compile(r"<!--\s*dep-scan-keys:(?P<keys>.*?)-->", re.S)

#: 本文をここまでに収める（意思決定 3）。GitHub の実上限は 65536 で、案内文と鍵一覧の
#: ぶんを残す。**畳むのは表の行だけで、鍵一覧は畳まない** —— 鍵一覧は次回 run の変化検出の
#: 唯一の正本なので、畳むと「解消した」と誤判定して嘘のコメントが飛ぶ。
_BODY_LIMIT = 60000


def _run_gh(args: list[str]) -> str:
    """``gh`` を呼ぶ。失敗は走査の失敗（AC-5）。tests はここを差し替える。"""
    try:
        proc = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    except OSError as exc:
        raise DepScanError(f"gh を起動できない: gh {' '.join(args)} ({exc})") from exc
    if proc.returncode != 0:
        raise DepScanError(f"gh が失敗した: gh {' '.join(args)} (exit {proc.returncode}) {proc.stderr.strip()}")
    return proc.stdout


@dataclass(frozen=True)
class RollingIssue:
    """受け取り口の Issue。``keys`` は**前回の run が本文に残した鍵集合**。"""

    number: int
    state: str
    keys: frozenset[str] = frozenset()

    @property
    def is_open(self) -> bool:
        return self.state.upper() == "OPEN"


def _body_keys(body: str) -> frozenset[str]:
    if not (match := _KEYS_RE.search(body)):
        return frozenset()
    return frozenset(match.group("keys").split())


def find_rolling_issue() -> RollingIssue | None:
    """受け取り口の rolling Issue を 1 本選ぶ（意思決定 4）。

    マーカーを持っていても、題が ``ROLLING_TITLE`` と違うか author が ``ROLLING_AUTHOR`` で
    なければ rolling と見なさず触らない（#2137）。満たさなかった条件の名前だけを log に残す
    （値は出さない）。人が書いた Issue がマーカーの綴りを引用しても乗っ取らないため。

    open が複数あっても**失敗にしない**。番号最小を使い、残りは名前を log に残して触らない
    —— 人為ミス（手で立てた同じマーカーの Issue）で週次の監視を止めないため。open が
    1 本も無ければ closed の番号最小を返し、呼び手がそれを開き直す。

    ``--limit 1000`` は #2132 から据え置く。rolling Issue は 1 本だが、#2132 が advisory
    単位で起票した Issue 群が同じ ``dependencies`` ラベルで混ざっているので、絞ると
    マーカー持ちを取りこぼす。
    """
    raw = _run_gh(
        [
            "issue",
            "list",
            "--state",
            "all",
            "--label",
            ISSUE_LABELS[0],
            "--limit",
            "1000",
            "--json",
            "number,state,title,body,author",
        ]
    )
    try:
        issues = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DepScanError(f"gh issue list の出力が JSON として読めない: {exc}") from exc

    rolling: list[RollingIssue] = []
    for issue in issues:
        body = issue.get("body") or ""
        if ROLLING_MARKER not in body:
            continue
        number = int(issue["number"])
        failed = [
            name
            for name, ok in (
                ("title", issue.get("title") == ROLLING_TITLE),
                ("author", (issue.get("author") or {}).get("login") == ROLLING_AUTHOR),
            )
            if not ok
        ]
        if failed:
            logger.warning(
                "#%d は rolling マーカーを持つが %s が一致しないので、rolling と見なさず触らない",
                number,
                " / ".join(failed),
            )
            continue
        rolling.append(RollingIssue(number=number, state=str(issue.get("state") or ""), keys=_body_keys(body)))
    opened = sorted((r for r in rolling if r.is_open), key=lambda r: r.number)
    closed = sorted((r for r in rolling if not r.is_open), key=lambda r: r.number)
    logger.info(
        "Issue %d 件を読み、rolling Issue を %d 件見つけた（open %s / closed %s）",
        len(issues),
        len(rolling),
        [r.number for r in opened],
        [r.number for r in closed],
    )
    if opened:
        for extra in opened[1:]:
            logger.warning(
                "rolling Issue が複数 open している。#%d は触らない（使うのは #%d）", extra.number, opened[0].number
            )
        return opened[0]
    return closed[0] if closed else None


# ---------------------------------------------------------------------------
# rolling Issue の描画
# ---------------------------------------------------------------------------


def _ecosystem_order() -> tuple[str, ...]:
    """``SOURCES`` の並びから ecosystem の並びを導く（二重に持たない）。"""
    order: list[str] = []
    for source in SOURCES:
        if source.ecosystem not in order:
            order.append(source.ecosystem)
    return tuple(order)


def _grouped(findings: list[Finding]) -> dict[str, list[Finding]]:
    """ecosystem → 決定論に並べた finding。並びは ecosystem → name → version → advisory。"""
    order = _ecosystem_order()

    def rank(finding: Finding) -> tuple[int, str, str, str, str]:
        index = order.index(finding.ecosystem) if finding.ecosystem in order else len(order)
        return (index, finding.ecosystem, finding.name, finding.version, finding.advisory)

    groups: dict[str, list[Finding]] = {}
    for finding in sorted(findings, key=rank):
        groups.setdefault(finding.ecosystem, []).append(finding)
    return groups


def _compose_body(
    header: list[str], sections: dict[str, list[str]], tail: list[str], keep: dict[str, int]
) -> list[str]:
    lines = list(header)
    for ecosystem, rows in sections.items():
        kept = keep[ecosystem]
        lines += [
            "",
            f"## {ecosystem}",
            "",
            "| component@version | advisory | severity | 修正版 |",
            "| --- | --- | --- | --- |",
        ]
        lines += rows[:kept]
        if kept < len(rows):
            lines.append(f"| …他 {len(rows) - kept} 件（run の log 参照） | | | |")
    return lines + tail


def _length(lines: list[str]) -> int:
    return sum(len(line) + 1 for line in lines)


def render_issue_body(findings: list[Finding], run_url: str, *, now: datetime | None = None) -> str:
    """rolling Issue の本文。**同じ発見集合なら表と鍵一覧は必ず同じ**になる。

    先頭の実行日時と run URL だけは run ごとに変わるが、本文を置き換えるのは鍵集合に
    差分があったときだけなので、日時の差だけで Issue が書き換わることはない。
    """
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%d %H:%M UTC")
    groups = _grouped(findings)

    header = [
        "## 集計",
        "",
        "| 項目 | 値 |",
        "| --- | --- |",
        f"| 実行日時 | {stamp} |",
        f"| run | {run_url} |",
        "",
        "| ecosystem | component@version | advisory |",
        "| --- | ---: | ---: |",
    ]
    for ecosystem, items in groups.items():
        header.append(f"| {ecosystem} | {len({item.component for item in items})} | {len(items)} |")
    components = len({(f.ecosystem, f.component) for f in findings})
    header.append(f"| **合計** | **{components}** | **{len(findings)}** |")
    if not findings:
        header += ["", "現在の発見は **0 件**。"]

    tail = [
        "",
        "---",
        "",
        "修正するときは lockfile を上げ、`gen_sbom.py --refresh-licenses` で license 台帳を追従させる。",
        "**この Issue を close しても、発見が残っていれば次回の run が開き直す。**",
        "無視したい advisory の表現（ignore リスト）は別 Issue。",
        "",
        ROLLING_MARKER,
        f"<!-- dep-scan-keys: {' '.join(sorted(f.key for f in findings))} -->",
    ]

    sections = {ecosystem: [item.row for item in items] for ecosystem, items in groups.items()}
    keep = {ecosystem: len(rows) for ecosystem, rows in sections.items()}
    lines = _compose_body(header, sections, tail, keep)
    while _length(lines) > _BODY_LIMIT:
        # 行数が最も多い ecosystem の末尾から 1 行ずつ落とす（同数なら名前順）。最大の
        # ecosystem から減るので偏りが均され、かつ決定論。
        ecosystem = min((e for e, n in keep.items() if n > 0), key=lambda e: (-keep[e], e), default=None)
        if ecosystem is None:
            logger.warning("表を全部畳んでも本文が %d 文字を超える（鍵一覧が大きすぎる）", _BODY_LIMIT)
            break
        keep[ecosystem] -= 1
        lines = _compose_body(header, sections, tail, keep)

    for ecosystem, rows in sections.items():
        if (folded := len(rows) - keep[ecosystem]) > 0:
            logger.warning(
                "本文を %d 文字に収めるため %s の %d 行を畳んだ（全件はこの run の log にある）",
                _BODY_LIMIT,
                ecosystem,
                folded,
            )
    return "\n".join(lines) + "\n"


def render_change_comment(added: list[str], removed: list[str], run_url: str) -> str:
    """変化があった週だけ付くコメント（意思決定 5）。鍵には advisory id が入っている。"""
    lines = [f"前回の run からの変化（今回の run: {run_url}）。"]
    for label, keys in (("新規", added), ("解消", removed)):
        if not keys:
            continue
        lines += ["", f"**{label} {len(keys)} 件**", ""]
        lines += [f"- `{key}`" for key in keys]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# rolling Issue の同期
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _body_file(body: str) -> Iterator[str]:
    with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as handle:
        handle.write(body)
        path = handle.name
    try:
        yield path
    finally:
        os.unlink(path)


def _create_issue(body: str) -> int | None:
    with _body_file(body) as path:
        args = ["issue", "create", "--title", ROLLING_TITLE, "--body-file", path]
        for label in ISSUE_LABELS:
            args += ["--label", label]
        url = _run_gh(args).strip()
    logger.info("rolling Issue を作成した: %s", url)
    if not (match := re.search(r"/(\d+)\s*$", url)):
        logger.warning("作成した Issue の番号を URL から読めない: %r", url)
        return None
    return int(match.group(1))


def _gh_with_body(subcommand: str, number: int, body: str) -> None:
    """``gh issue {edit,comment} <n> --body-file`` —— 本文は gh に渡す瞬間だけ存在する。"""
    with _body_file(body) as path:
        _run_gh(["issue", subcommand, str(number), "--body-file", path])


#: step summary の末尾に出す「何をしたか」。
_ACTION_LABELS = {
    "created": "作成",
    "updated": "更新",
    "unchanged": "変化なし",
    "closed": "close",
    "reopened": "reopen",
}


@dataclass(frozen=True)
class SyncResult:
    """rolling Issue に対して何をしたか。

    ``action`` の値は **同期を試みたときの結果だけ**（``_ACTION_LABELS`` の 5 つ ＋
    「Issue も finding も無かった」の ``none``）。dry-run は同期を試みていないので
    ここには現れず、``report()`` が ``None`` を渡すことで表す。
    """

    action: str
    number: int | None = None
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()

    @property
    def line(self) -> str:
        if self.action == "none":
            return "rolling Issue は無く finding も 0 件のため、GitHub には何も作らなかった。"
        label = _ACTION_LABELS[self.action]
        if self.number is None:
            return f"rolling Issue を {label}（番号は URL から読めなかった）。"
        return f"Issue #{self.number} を {label}。"


def sync_rolling_issue(findings: list[Finding], run_url: str, *, now: datetime | None = None) -> SyncResult:
    """発見を rolling Issue 1 本へ反映する。

    gh の呼び出し順は reopen → edit → comment、close する経路は edit → comment → close。
    途中で落ちたらそこで ``DepScanError`` になり、どの呼び出しかが log に残る。
    """
    current = {finding.key for finding in findings}
    issue = find_rolling_issue()

    if issue is None:
        if not findings:
            logger.info("rolling Issue が無く finding も 0 件。GitHub には何も作らない")
            return SyncResult("none")
        number = _create_issue(render_issue_body(findings, run_url, now=now))
        logger.info("鍵 %d 件で作成した。作成時はコメントしない（意思決定 5）", len(current))
        return SyncResult("created", number, tuple(sorted(current)))

    added = tuple(sorted(current - issue.keys))
    removed = tuple(sorted(issue.keys - current))

    if not issue.is_open and not findings:
        logger.info("closed な rolling Issue #%d に対して finding は 0 件。開き直さない", issue.number)
        return SyncResult("unchanged", issue.number)
    if issue.is_open and not added and not removed:
        logger.info("変化なし（#%d）。鍵 %d 件は前回と同じで、本文もコメントも触らない", issue.number, len(current))
        return SyncResult("unchanged", issue.number)

    action = "updated"
    if not issue.is_open:
        _run_gh(["issue", "reopen", str(issue.number)])
        logger.info("closed だった rolling Issue #%d を開き直した", issue.number)
        action = "reopened"

    _gh_with_body("edit", issue.number, render_issue_body(findings, run_url, now=now))
    logger.info("rolling Issue #%d の本文を置き換えた（鍵 %d 件）", issue.number, len(current))

    if added or removed:
        _gh_with_body("comment", issue.number, render_change_comment(list(added), list(removed), run_url))
        logger.info("変化を #%d にコメントした（新規 %d 件 / 解消 %d 件）", issue.number, len(added), len(removed))
    else:
        # 人が手で close した Issue を開き直した、という経路でだけ起こる。状態は変わったが
        # 発見は変わっていないので通知しない（意思決定 5 の趣旨を reopen にも適用する）。
        logger.info("鍵の差分はゼロなのでコメントしない（#%d）", issue.number)

    if not findings:
        _run_gh(["issue", "close", str(issue.number)])
        logger.info("発見 0 件になったので rolling Issue #%d を close した", issue.number)
        action = "closed"
    return SyncResult(action, issue.number, added, removed)


# ---------------------------------------------------------------------------
# 集計と報告
# ---------------------------------------------------------------------------


@dataclass
class Tally:
    found: int = 0
    added: int = 0


def _run_url() -> str:
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return "（ローカル実行のため run URL 無し）"


def render_summary(tallies: dict[str, Tally], *, result: SyncResult | None) -> str:
    """step summary。``result`` が ``None`` なら dry-run（同期を試みていない）。

    「同期したか」を表すのは ``result`` の有無ひとつで、``file_issues`` を別に渡さない。
    同じ事実を 2 つの値で持つと、片方だけ見る経路が生まれて死んだ枝になる。
    """
    lines = [
        "## dep-scan",
        "",
        "| source | ecosystem | lockfile | 件数 | 新規 | 解消 |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    resolved = len(result.removed) if result else 0
    total = Tally()
    for source in SOURCES:
        tally = tallies.get(source.id, Tally())
        total.found += tally.found
        total.added += tally.added
        # 解消した鍵は「今回の走査に現れなかったもの」で、どの lockfile 由来かを今回の run は
        # 知らない（前回の本文も lockfile を持たない）。判らない
        # 割り当てを捏造せず、合計行にだけ出す。
        lines.append(f"| {source.id} | {source.ecosystem} | `{source.lockfile}` | {tally.found} | {tally.added} | — |")
    lines.append(f"| **合計** | | | **{total.found}** | **{total.added}** | **{resolved}** |")
    lines.append("")
    if result is not None:
        lines.append(f"finding {total.found} 件（新規 {total.added} 件 / 解消 {resolved} 件）。")
        lines.append(result.line)
    else:
        lines.append(f"dry-run（`--file-issues` 無し）のため起票 0。finding は {total.found} 件。")
    lines.append("")
    lines.append("走査対象外の lockfile（SBOM に無いもの）:")
    lines += [f"- `{path}` — {reason}" for path, reason in OUT_OF_SCOPE_LOCKFILES]
    return "\n".join(lines) + "\n"


def _emit_summary(text: str) -> None:
    """stdout と ``GITHUB_STEP_SUMMARY`` の両方へ（``scripts/gen_sbom.py`` の同名関数と同型）。

    **stdout の encoding に依存させない。** Windows の既定 stdout は cp1252 で、日本語の要約を
    ``write()`` すると ``UnicodeEncodeError`` で落ちる（#2159 の Windows レッグで実際に起きた
    穴を gen_sbom 側で塞いだ #2173。dep-scan は今は ubuntu レッグでしか走らないため露見して
    いないだけで、同じ穴が残っていた）。バイト列で書く。
    """
    if stream := getattr(sys.stdout, "buffer", None):
        stream.write(text.encode("utf-8"))
        stream.flush()
    else:  # 差し替えられた stdout（pytest の capsys 等）は buffer を持たないことがある
        sys.stdout.write(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


# ---------------------------------------------------------------------------
# コマンド
# ---------------------------------------------------------------------------


def collect(
    *,
    pip_audit: Sequence[Path],
    npm_audit: list[tuple[str, Path]],
    cargo_audit: Path | None,
    repo_root: Path,
) -> list[Finding]:
    """各ツールの出力を読み、正規化した finding を集める。"""
    findings: list[Finding] = []
    for path in pip_audit:
        findings += normalize_pip_audit(_load_json(path, "pip-audit"), _source(PYPI_SOURCE_ID))
    for source_id, path in npm_audit:
        source = _source(source_id)
        lockfile = repo_root / source.lockfile
        versions = _npm_lockfile_versions(_load_json(lockfile, f"npm lockfile({source_id})"))
        findings += normalize_npm_audit(_load_json(path, f"npm audit({source_id})"), source, versions)
    if cargo_audit is not None:
        source = _source(CARGO_SOURCE_ID)
        findings += normalize_cargo_audit(_load_json(cargo_audit, "cargo audit"), source)
    return dedupe(findings)


def report(
    *,
    pip_audit: Sequence[Path],
    npm_audit: list[tuple[str, Path]],
    cargo_audit: Path | None,
    file_issues: bool,
    repo_root: Path = REPO_ROOT,
) -> int:
    findings = collect(pip_audit=pip_audit, npm_audit=npm_audit, cargo_audit=cargo_audit, repo_root=repo_root)
    logger.info(
        "finding 合計 %d 件（rolling Issue の更新は %s）",
        len(findings),
        "する" if file_issues else "しない（dry-run）",
    )
    # 本文には載せない説明（意思決定 3）も含めて全件 log に残す。Issue が畳まれても
    # run の log には全件ある、という約束をここが支える（憲章 5）。
    for finding in findings:
        logger.info("finding: %s%s", finding.key, f" — {finding.summary}" if finding.summary else "")

    result: SyncResult | None = None
    if file_issues:
        result = sync_rolling_issue(findings, _run_url())
    else:
        logger.info("dry-run（--file-issues 無し）のため GitHub を触らない")

    tallies: dict[str, Tally] = {source.id: Tally() for source in SOURCES}
    source_of = {finding.key: finding.source_id for finding in findings}
    for finding in findings:
        tallies[finding.source_id].found += 1
    for key in result.added if result else ():
        if (source_id := source_of.get(key)) is not None:
            tallies[source_id].added += 1

    _emit_summary(render_summary(tallies, result=result))
    return 0


def _parse_npm_arg(value: str) -> tuple[str, Path]:
    source_id, _, path = value.partition("=")
    if not path:
        raise argparse.ArgumentTypeError(f"--npm-audit は <source-id>=<path> の形式で渡す: {value!r}")
    return source_id, Path(path)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    emit = sub.add_parser("emit-requirements", help="pypi の走査対象を、同名が 1 行だけの要求ファイル群へ書き出す")
    emit.add_argument("--out-dir", type=Path, required=True, help="requirements-<i>.txt を書くディレクトリ")

    scan = sub.add_parser("report", help="ツール出力を正規化し、集計と（任意で）起票を行う")
    scan.add_argument(
        "--pip-audit-dir",
        type=Path,
        required=True,
        help="emit-requirements の出力先。各 requirements-<i>.txt に対の pip-audit -f json 出力（.json）が要る",
    )
    scan.add_argument("--npm-audit", type=_parse_npm_arg, action="append", default=[], metavar="ID=PATH")
    scan.add_argument("--cargo-audit", type=Path, help="cargo audit --json の出力")
    scan.add_argument("--file-issues", action="store_true", help="発見を rolling Issue へ反映する（既定は dry-run）")

    args = parser.parse_args(argv)
    try:
        if args.command == "emit-requirements":
            emit_requirements(args.out_dir)
            return 0

        provided = {PYPI_SOURCE_ID}
        provided.update(source_id for source_id, _ in args.npm_audit)
        if args.cargo_audit is not None:
            provided.add(CARGO_SOURCE_ID)
        missing = [source.id for source in SOURCES if source.id not in provided]
        if missing:
            raise DepScanError(f"走査入力が無い source: {', '.join(missing)}")

        result = report(
            pip_audit=pip_audit_outputs(args.pip_audit_dir),
            npm_audit=args.npm_audit,
            cargo_audit=args.cargo_audit,
            file_issues=args.file_issues,
            repo_root=REPO_ROOT,
        )
        logger.info("走査した source: %s", ", ".join(source.id for source in SOURCES))
        return result
    except DepScanError as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
