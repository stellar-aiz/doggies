#!/usr/bin/env python3
"""``make release`` — 全配布先の version を対話的に統一更新し、commit + tag して push を確認する。

かつて release-desktop skill（prose runbook）が担っていたリリース手順を決定論化したもの。
人手の sed だと lockfile を取りこぼす（#1256 で package-lock 忘れの working-tree 汚染事故）ため、
version 更新はすべてここへ集約する。

対話フロー（引数なしの ``make release``）:

  1. 現在の version（CLI / desktop）を提示する
  2. 次の version の入力を待つ（``0.8.0`` でも ``v0.8.0`` でも可。先頭 v は落として正規化）
  3. **全配布先**の version を新版へ統一更新する:
       CLI    : pyproject.toml / src/doggies/__init__.py / uv.lock（doggies エントリ）
       desktop: package.json（+ package-lock.json は npm version で integrity 込み同期）/
                tauri.conf.json5 / Cargo.toml / Cargo.lock（doggies-desktop エントリ）
  4. その版で commit（``chore(release): vX.Y.Z``）し、annotated tag ``vX.Y.Z`` を打つ
  5. ``git push origin <branch> --tags しますか？ [y/n/q]`` と確認し、y でのみ push する
     （push＝外向きのリリース発火。``v*`` タグで desktop-release.yml が起動する）

非対話（CI・テスト）向けに引数も受ける:
    python scripts/release.py 0.8.0            # prompt を出さずその版で実行
    python scripts/release.py 0.8.0 --files-only  # ファイル更新 + 検証だけ（git 操作なし）

**内部ツール（rust/doggies-systap・swift/doggies-speech）は対象外**: 配布物（CLI・desktop）へ
バンドルされる部品で独自 version を持つため、リリース版数には連動させない。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# CLI（Python 配布物）
_PYPROJECT = _ROOT / "pyproject.toml"
_INIT = _ROOT / "src" / "doggies" / "__init__.py"
_UV_LOCK = _ROOT / "uv.lock"

# desktop（Tauri 配布物）
_DESKTOP = _ROOT / "desktop"
_PACKAGE_JSON = _DESKTOP / "package.json"
_PACKAGE_LOCK = _DESKTOP / "package-lock.json"
_TAURI = _DESKTOP / "src-tauri" / "tauri.conf.json5"
_CARGO_TOML = _DESKTOP / "src-tauri" / "Cargo.toml"
_CARGO_LOCK = _DESKTOP / "src-tauri" / "Cargo.lock"

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def _git(*args: str, capture: bool = False) -> str:
    result = subprocess.run(["git", *args], cwd=_ROOT, check=True, text=True, capture_output=capture)
    return (result.stdout or "").strip() if capture else ""


def _sub_once(path: Path, pattern: str, replacement: str, *, label: str) -> None:
    """``pattern`` を 1 回だけ置換する（0 件 / 2 件以上は異常として止める）。"""
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, replacement, text, count=1)
    if count != 1:
        raise SystemExit(f"release: {label} の version 行を一意に特定できませんでした（{path}）")
    path.write_text(new_text, encoding="utf-8")


def _cli_version() -> str:
    match = re.search(r'(?m)^version = "([^"]+)"', _PYPROJECT.read_text(encoding="utf-8"))
    return match.group(1) if match else "?"


def _desktop_version() -> str:
    return json.loads(_PACKAGE_JSON.read_text(encoding="utf-8"))["version"]


def _update_versions(new: str) -> None:
    # --- CLI ---
    _sub_once(_PYPROJECT, r'(?m)^(version = ")[^"]+(")', rf"\g<1>{new}\g<2>", label="pyproject.toml")
    _sub_once(_INIT, r'(__version__ = ")[^"]+(")', rf"\g<1>{new}\g<2>", label="src/doggies/__init__.py")
    _sub_once(_UV_LOCK, r'(name = "doggies"\nversion = ")[^"]+(")', rf"\g<1>{new}\g<2>", label="uv.lock")
    # --- desktop（JS 側は npm version が package.json + package-lock.json を integrity 込みで同期）---
    subprocess.run(
        ["npm", "version", new, "--no-git-tag-version", "--allow-same-version"],
        cwd=_DESKTOP,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    _sub_once(_TAURI, r'("version"\s*:\s*")[^"]+(")', rf"\g<1>{new}\g<2>", label="tauri.conf.json5")
    _sub_once(_CARGO_TOML, r'(?m)^(version = ")[^"]+(")', rf"\g<1>{new}\g<2>", label="Cargo.toml")
    _sub_once(
        _CARGO_LOCK,
        r'(name = "doggies-desktop"\nversion = ")[^"]+(")',
        rf"\g<1>{new}\g<2>",
        label="Cargo.lock",
    )


#: 更新対象ファイル → その現在値を読む関数（検証・commit add に使う）。
def _observed(version_file: Path) -> str | None:
    text = version_file.read_text(encoding="utf-8")
    patterns = {
        _PYPROJECT: r'(?m)^version = "([^"]+)"',
        _INIT: r'__version__ = "([^"]+)"',
        _UV_LOCK: r'name = "doggies"\nversion = "([^"]+)"',
        _PACKAGE_JSON: r'"version"\s*:\s*"([^"]+)"',
        _PACKAGE_LOCK: r'"version"\s*:\s*"([^"]+)"',
        _TAURI: r'"version"\s*:\s*"([^"]+)"',
        _CARGO_TOML: r'(?m)^version = "([^"]+)"',
        _CARGO_LOCK: r'name = "doggies-desktop"\nversion = "([^"]+)"',
    }
    match = re.search(patterns[version_file], text)
    return match.group(1) if match else None


_FILES = (_PYPROJECT, _INIT, _UV_LOCK, _PACKAGE_JSON, _PACKAGE_LOCK, _TAURI, _CARGO_TOML, _CARGO_LOCK)


def _verify(new: str) -> None:
    bad = []
    for path in _FILES:
        value = _observed(path)
        mark = "ok" if value == new else "MISMATCH"
        print(f"  [{mark}] {path.relative_to(_ROOT)}: {value}")
        if value != new:
            bad.append(str(path.relative_to(_ROOT)))
    if bad:
        raise SystemExit(f"release: 同期に失敗したファイルがあります: {bad}")


def _commit_and_tag(new: str) -> str:
    tag = f"v{new}"
    _git("add", *(str(p) for p in _FILES))
    _git("commit", "-m", f"chore(release): {tag}")
    _git("tag", "-a", tag, "-m", tag)
    return tag


def _prompt_push(tag: str) -> None:
    branch = _git("rev-parse", "--abbrev-ref", "HEAD", capture=True)
    prompt = f"git push origin {branch} --tags しますか？ [y/n/q] "
    while True:
        try:
            answer = input(prompt).strip().lower()
        except EOFError:  # 非対話（TTY 無し）では push しない
            answer = "n"
        if answer == "y":
            _git("push", "origin", branch, "--tags")
            print(f"push 完了（{branch} + tags）。v* タグで desktop-release.yml が起動します。")
            return
        if answer in ("n", ""):
            print(f"push を保留しました。手動で: git push origin {branch} --tags")
            return
        if answer == "q":
            print(f"中止。commit / tag は作成済みです（取り消すなら: git reset --hard HEAD~1 && git tag -d {tag}）。")
            return


def main(argv: list[str]) -> int:
    files_only = "--files-only" in argv
    positional = [a for a in argv[1:] if not a.startswith("-")]

    if not files_only:
        dirty = _git("status", "--porcelain", capture=True)
        if dirty:
            raise SystemExit("release: 作業ツリーが clean ではありません。commit/stash してから実行してください。")
        # NOTE(#1785): 「main にいない / ローカル main が origin/main を ff していない」場合の
        # 前提チェック（stale commit への tag 防止）は別途設計する。現状は commit 先を現ブランチとし、
        # push は現ブランチを明示して y/n/q 確認するに留める（外向き操作は y まで起きない）。

    print(f"現在の version: CLI={_cli_version()}  desktop={_desktop_version()}")
    if positional:
        raw = positional[0]
    else:
        raw = input("次の version を入力（例 0.8.0 または v0.8.0）: ").strip()

    new = raw[1:] if raw[:1] in ("v", "V") else raw
    if not _SEMVER.match(new):
        raise SystemExit(f"release: version 形式が不正です（MAJOR.MINOR.PATCH）: {raw!r}")

    print(f"→ 全配布先（CLI + desktop）を v{new} へ統一更新します")
    _update_versions(new)
    _verify(new)

    if files_only:
        print("release: ファイル更新 + 検証のみ（--files-only）。git 操作はしません。")
        return 0

    tag = _commit_and_tag(new)
    print(f"commit + annotated tag {tag} を作成しました。")
    _prompt_push(tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
