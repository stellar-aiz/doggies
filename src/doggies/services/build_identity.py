"""実行コードの同定子（``build``、#2232）。

``doctor_env.snapshot()``（RunLog の ``env_snapshot``）が「どの版の doggies が走ったか」を
events.jsonl だけで確定できるようにするための probe。#2230 の事後解析は同症状の run 同士を
比べるのに `git reflog` の checkout 時刻と run 開始時刻を突き合わせるしかなく、時間を溶かした。

``doctor_env.py`` は ``max-module-lines`` の上限に近く（#2232 実装時点で既に 1100 行超）、
``services/desktop_applog.py`` と同じ「probe 本体は別 module、doctor_env はそれを呼ぶだけ」
の分割方針に倣ってここへ切り出した。
"""

from __future__ import annotations

import functools
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from doggies.services.plugin_store import build_plugins

#: git 呼び出しのタイムアウト（秒）。``RunLog.__enter__`` / ``doctor_env.snapshot()`` は
#: 「subprocess を起こさない」契約を持つが、editable install の commit 同定という受益のため、
#: この 1 本だけ例外として許す（bounded）。ローカル checkout の abbreviated commit 取得は
#: 通常数 ms で終わるため、「run 開始を遅くしない」契約からの逸脱を最小に抑える値にする
#: （stall した / network mount の worktree でも 0.5 秒より長く run 開始を止めない）。
_GIT_PROBE_TIMEOUT_SECONDS = 0.5

#: ``--version`` / ビルド時の版数取得（``git_sha_and_date``）のタイムアウト（秒）。run 開始の
#: hot path ではなく人が待っている / ビルドが 1 回だけ呼ぶ経路なので、``_GIT_PROBE_TIMEOUT_SECONDS``
#: より緩い値を持つ。ここを 0.5 秒にすると cold な FS のビルドマシンで ``build_info.json`` が
#: 黙って ``unknown`` になり、配布ビルドが自分の版を名乗れなくなる（#2238）。
_GIT_VERSION_TIMEOUT_SECONDS = 5.0


#: hook（``pre-push`` 等）が子プロセスへ注入する、repo の位置を指す env（#2239）。
_GIT_LOCATION_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def scrubbed_git_env() -> dict[str, str]:
    """git の子プロセスに渡す env（repo の位置を指す ``GIT_*`` を外したもの）。

    doggies の git 呼び出しはすべてこれを通す（``_run_git`` と ``services/plugin_git``）。
    """
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}


#: confined 子へ host の版を渡す env（#3707）。値は ``{"root": str, "git": dict | None, "git_error": str | None}``
#: の JSON。``confinement.child_env()`` が doggies 自身の値として足し、子の ``probe_build()`` が読む。
BUILD_GIT_ENV = "DOGGIES_BUILD_GIT"

#: ``git_error`` に添える git の stderr の長さの上限（#3707）。
_GIT_ERROR_MAX_CHARS = 200


def _run_git(root: Path, *args: str, timeout: float) -> str | None:
    """``root`` に対して git を 1 回呼び、stdout（strip 済み）を返す。引けなければ ``None``。

    **doggies の版数取得の git 呼び出しはすべてここを通る**（#2238 で ``doggies._git_sha_and_date`` と
    ``_probe_git_commit`` の 2 本を統合）。失敗の中身（stderr・終了コード）が要る ``plugin add / update``
    （``services/plugin_git``、#2311）は別の runner を持つが、env の規律は ``scrubbed_git_env`` で共有する。
    同じ罠への対策を 1 箇所に集めるのが目的で、
    「何を取るか」（コマンドと必要情報）は呼び出し側が決める:

    - **``GIT_DIR`` / ``GIT_WORK_TREE`` を子プロセス env から外す。** git は worktree から
      起動した hook（``pre-push`` 等）の子プロセスへこれらを注入するため、``-C root`` 指定
      だけでは ``root`` が git repo でなくても親側の ``GIT_DIR`` を辿って発見してしまい、
      ``root`` の実態と無関係な commit を返す（worktree 経由の ``git push`` 時にのみ再現。
      #2232 実装時に本 repo の worktree で実測）。
    - **必ず timeout を付ける。** 値は呼び出し側の速度契約で決まる（run 開始の hot path か
      どうか）ので引数に取るが、「付け忘れられない」ことはこの関数が機構的に保証する。
    - **失敗はすべて ``None``**（git 不在・非 0 終了・timeout・OSError）。best-effort の probe
      であり、版数が引けないことで run やビルドを止めない。失敗の理由が要る呼び手は
      ``_run_git_with_reason`` を使う（#3707）。
    """
    return _run_git_with_reason(root, *args, timeout=timeout)[0]


def _run_git_with_reason(root: Path, *args: str, timeout: float) -> tuple[str | None, str | None]:
    """``_run_git`` と同じ呼び方で ``(stdout, 失敗の理由)`` を返す（#3707）。

    理由は ``git_missing`` / ``timeout`` / ``exit_<code>: <stderr の 1 行目>`` / 例外の型名 /
    ``empty_output``。成功なら理由は ``None``。
    """
    if shutil.which("git") is None:
        return None, "git_missing"
    env = scrubbed_git_env()
    try:
        proc = subprocess.run(  # noqa: S603, S607
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    if proc.returncode != 0:
        lines = (proc.stderr or "").strip().splitlines()
        reason = f"exit_{proc.returncode}: {lines[0]}" if lines else f"exit_{proc.returncode}"
        return None, reason[:_GIT_ERROR_MAX_CHARS]
    out = proc.stdout.strip()
    return (out, None) if out else (None, "empty_output")


@functools.lru_cache(maxsize=4)
def git_sha_and_date(root: Path) -> tuple[str | None, str | None]:
    """``root`` の HEAD の ``(短縮 sha 12 桁, commit 日時 ISO)`` を返す。引けなければ各 ``None``。

    ``doggies.build_info()``（``--version`` 表示の editable dev fallback）と
    ``scripts/gen_build_info.write_build_info()``（ビルド時の焼き込み）が共有する唯一の実装。
    ``probe_build()`` 用の ``_probe_git_commit()`` とは**必要情報が違う**（こちらは日付が要り
    dirty は要らない、あちらは dirty が要り日付は要らない）ので 2 コマンドのままにし、
    共通化するのは ``_run_git`` の規律（``GIT_*`` 除去・timeout）だけに留める（#2238 意思決定 3）。

    ``@lru_cache`` は現在の呼び出し元（``--version`` / ビルド 1 回）では効果を発揮しないが、
    1 プロセスから複数回呼ばれるようになっても git 呼び出しが増えない防御として置く
    （``probe_build()`` と同じ扱い）。
    """
    return (
        _run_git(root, "rev-parse", "--short=12", "HEAD", timeout=_GIT_VERSION_TIMEOUT_SECONDS),
        _run_git(root, "show", "-s", "--format=%cI", "HEAD", timeout=_GIT_VERSION_TIMEOUT_SECONDS),
    )


def _is_editable_install(dist: importlib.metadata.Distribution) -> bool:
    """editable install かどうか（#2232）。

    第一候補は ``direct_url.json``（PEP 660、``dir_info.editable``）。無い / editable を
    示さない場合は ``_editable_impl_doggies.pth`` の実在で判定する（``uv tool`` 配布の
    実機で実測）。**パス自体はここでは読まない** —— editable なら実行中パッケージの
    ``__file__`` そのものがソースツリーを指す（``doggies.build_info()`` の editable dev
    fallback と同じ前提。``git_sha_and_date()`` の docstring 参照）ので、git 対象は
    ``doggies.__file__`` から求め、パスの独自解決（url decode / pth 内容パース）を
    重複実装しない。
    """
    try:
        raw = dist.read_text("direct_url.json")
    except OSError:
        raw = None
    if raw:
        try:
            direct_url = json.loads(raw)
        except json.JSONDecodeError:
            direct_url = None
        if isinstance(direct_url, dict) and direct_url.get("dir_info", {}).get("editable"):
            return True

    # ``locate_file`` の型は ``Traversable``（``is_file`` を持たない）だが、実際の
    # distribution 実装（``PathDistribution``）は常に ``pathlib.Path`` を返すので
    # ``Path(...)`` で包み直して具体型にする。
    return Path(str(dist.locate_file("_editable_impl_doggies.pth"))).is_file()


@functools.lru_cache(maxsize=4)
def _probe_git_commit(root: Path) -> tuple[dict[str, Any] | None, str | None]:
    """``root`` 配下の git commit と、取れなかった理由（1 回の subprocess で commit と dirty を両方取る、#2232）。

    ``git describe --always --dirty --exclude '*'`` を使うのは「git 呼び出しは 1 回」の制約を
    機構的に満たすため（``rev-parse`` + ``status --porcelain`` の 2 回呼びを避ける）。
    ``--exclude '*'`` で全タグを候補から外し、常に ``--always`` の abbreviated commit
    フォールバックを踏ませる —— これが無いと doggies 自身がタグ付きリポジトリ（本 repo）では
    ``v0.12.2-61-gde0835d`` のようなタグ相対の記述になり、「HEAD の short sha」という契約
    （AC-1）を満たさない。

    ``GIT_DIR`` / ``GIT_WORK_TREE`` の除去・timeout・失敗の ``None`` 畳みは ``_run_git``
    が持つ（#2238 で版数取得と統合）。host の ``probe_build()`` と ``build_git_handoff()`` が同じ
    root を引くので、git を 1 プロセス 1 回に抑えるため root ごとに cache する（#3707）。
    """
    out, error = _run_git_with_reason(
        root, "describe", "--always", "--dirty", "--abbrev=7", "--exclude", "*", timeout=_GIT_PROBE_TIMEOUT_SECONDS
    )
    if out is None:
        return None, error
    dirty = out.endswith("-dirty")
    commit = out[: -len("-dirty")] if dirty else out
    return {"commit": commit, "dirty": dirty}, None


def _distribution() -> importlib.metadata.Distribution | None:
    try:
        return importlib.metadata.distribution("doggies")
    except importlib.metadata.PackageNotFoundError:
        return None


def _editable_root(dist: importlib.metadata.Distribution | None) -> Path | None:
    """editable install なら実行中の ``doggies`` パッケージのディレクトリ、そうでなければ ``None``。"""
    if dist is None or not _is_editable_install(dist):
        return None
    import doggies as _doggies_pkg

    return Path(_doggies_pkg.__file__).resolve().parent


def build_git_handoff() -> dict[str, str]:
    """confined 子へ渡す host の版 ``{BUILD_GIT_ENV: json}`` を返す。editable でなければ ``{}``（#3707）。

    子は ``.git/`` を読めない（``assets.own_asset_roots()``）ので、隔離の前に host が取って渡す。
    host は env を読まずに自分で git を呼ぶ（起動元に残った値を配らない）。取れなかった理由も渡す。
    """
    root = _editable_root(_distribution())
    if root is None:
        return {}
    git, git_error = _probe_git_commit(root)
    return {BUILD_GIT_ENV: json.dumps({"root": str(root), "git": git, "git_error": git_error})}


def _handed_git(root: Path) -> tuple[dict[str, Any] | None, str | None] | None:
    """host が渡した版のうち、``root`` と同じ checkout のものだけを返す。無ければ ``None``（#3707）。

    子が PATH 上の別の checkout の doggies で動いたとき（``confined_entrypoint`` の ``source: path``）に
    host の版を書くと、版の取り違えを「一致」と記録してしまうので、場所が違えば使わない。
    """
    raw = os.environ.get(BUILD_GIT_ENV)
    if not raw:
        return None
    try:
        handed = json.loads(raw)
        handed_root, git, git_error = handed["root"], handed["git"], handed["git_error"]
    except (ValueError, TypeError, KeyError):
        return None
    return (git, git_error) if handed_root == str(root) else None


def _probe_playwright_browser() -> dict[str, Any] | None:
    """playwright 同梱 ``chromium-headless-shell`` の revision（#2232）。

    ``playwright`` は import せず ``find_spec`` で物理パスだけ得る（同梱 driver の解決に
    import の副作用を持ち込まない）。browser 未導入・パッケージ未導入は ``None``。
    """
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.submodule_search_locations:
        return None
    browsers_json = None
    for location in spec.submodule_search_locations:
        candidate = Path(location) / "driver" / "package" / "browsers.json"
        if candidate.is_file():
            browsers_json = candidate
            break
    if browsers_json is None:
        return None
    try:
        data = json.loads(browsers_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    for entry in data.get("browsers", []):
        if entry.get("name") == "chromium-headless-shell" and entry.get("revision") is not None:
            return {"name": "chromium-headless-shell", "revision": str(entry["revision"])}
    return None


@functools.lru_cache(maxsize=1)
def probe_build() -> dict[str, Any]:
    """実行コードの同定子（#2232）。``doctor_env.snapshot()`` から呼ばれる。

    ``@lru_cache`` は現在の唯一の呼び出し元（``snapshot()``、run 開始に 1 回）では効果を
    発揮しないが、将来 1 プロセス内で複数回呼ばれるようになっても git 呼び出しを高々 1 回に
    抑える防御として残す（コストはゼロ引数関数のキャッシュ 1 件のみ）。取得はすべて
    best-effort —— 失敗は該当キーを ``None`` に畳み、``snapshot()`` 全体の速度契約
    （run 開始を遅くしない）を崩さない。
    """
    dist = _distribution()
    version = dist.version if dist is not None else None

    root = _editable_root(dist)
    git_info: dict[str, Any] | None = None
    git_error: str | None = None
    if root is not None:
        # confined 子は ``.git/`` を読めないので、host が渡した同じ checkout の版を使う（#3707）
        handed = _handed_git(root)
        git_info, git_error = handed if handed is not None else _probe_git_commit(root)

    try:
        playwright_version = importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        playwright_version = None
    browser = _probe_playwright_browser() if playwright_version is not None else None

    # plugin の同定子（#2311）。subprocess を起こさずファイルだけを読む。置き場が読めない（confined 子）
    # ときは ``plugins: None`` と理由を残し、上の同定子を巻き添えにしない。1 コマンド = 1 プロセスなので
    # ``lru_cache`` の中に置いても、同じプロセスの中で置き場が変わることは無い。
    try:
        plugins, plugins_error = build_plugins()
    except Exception as exc:  # noqa: BLE001 — plugin の probe の失敗で build 全体を落とさない
        plugins, plugins_error = None, f"{type(exc).__name__}: {exc}"

    return {
        "doggies": version,
        "editable": root is not None,
        "git": git_info,
        "git_error": git_error,
        "playwright": playwright_version,
        "browser": browser,
        "plugins": plugins,
        "plugins_error": plugins_error,
    }
