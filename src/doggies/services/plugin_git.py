"""``doggies plugin add / update`` と ``doggies connector add`` の git 操作（#2311、#2495）。

認証は利用者の git / gh に任せる（#2310 §0「利用者は git と gh を持っている」）。doggies は
資格情報を扱わない。``<host>/<owner>/<repo>``（``commands/plugin.parse_repo_spec`` が作る正規の形）は
ssh → https の順に試す（#2561）。どちらも利用者に聞き返さない（desktop から起動すると端末が無く止まるため）。

子プロセスの env から ``GIT_DIR`` 等を外す（``services/build_identity.scrubbed_git_env``）。
worktree から起動された hook の配下で動くと、``-C`` を付けても親の repo を操作してしまうため（#2239）。
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.services.build_identity import scrubbed_git_env
from doggies.services.plugin_store import PluginError

#: clone / fetch の上限（秒）。回線の細い端末を想定して長めに取るが、無限には待たない。
_NETWORK_TIMEOUT_SECONDS = 900.0
#: ローカルだけで完結する操作（rev-parse / checkout）の上限（秒）。
_LOCAL_TIMEOUT_SECONDS = 60.0


#: ``<host>/<owner>/<repo>``。scheme も ``user@`` も持たず、host に ``.`` がある（手元のパスと区別する）。
HOSTED_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)$"
)
#: 取得元の URL（``https://`` ``ssh://`` と scp 形式 ``git@host:owner/repo``）から host と path を取る。
_URL_RE = re.compile(r"^(?:https?|ssh|git)://(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$")
_SCP_RE = re.compile(r"^(?:[^@/:]+@)?(?P<host>[^/:]{2,}):(?!//)(?P<path>.+)$")
#: ssh の試行。鍵のパスフレーズや host key の確認を聞き返さず、つながらない・途中で止まったら早めに諦めて
#: https へ進む（clone 全体の上限 900 秒を待たない。転送が続いている間は切らない）。
_SSH_ENV = {
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
}
#: https の試行。資格情報が無ければ聞き返さずに失敗させる。
_HTTPS_ENV = {"GIT_TERMINAL_PROMPT": "0"}


class GitError(PluginError):
    """git 操作の失敗（``git_not_found`` / ``git_clone_failed`` など）。"""


def _git(
    args: list[str], *, cwd: Path | None, timeout: float, detail_code: str, env_extra: dict[str, str] | None = None
) -> str:
    if shutil.which("git") is None:
        raise GitError("git_not_found", "git が見つかりません。git を入れてから実行してください")
    env = scrubbed_git_env()
    # 利用者が ssh の起動を自分で決めているなら（GIT_SSH_COMMAND）、それを優先する。
    env.update({k: v for k, v in (env_extra or {}).items() if k not in env})
    try:
        proc = subprocess.run(  # noqa: S603, S607
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(detail_code, f"git {args[0]} が {timeout:.0f} 秒で終わりませんでした") from exc
    except OSError as exc:
        raise GitError(detail_code, f"git {args[0]} を起動できません: {exc}") from exc
    if proc.returncode != 0:
        tail = proc.stderr.strip()[-2000:]
        raise GitError(detail_code, f"git {args[0]} が失敗しました（exit {proc.returncode}）", stderr=tail)
    return proc.stdout.strip()


def canonical_hosted(spec: str) -> str | None:
    """``<host>/<owner>/<repo>[.git]`` なら正規の形（``.git`` なし）、そうでなければ ``None``。"""
    base = spec.removesuffix(".git")
    return base if HOSTED_RE.match(base) else None


def clone(url: str, dest: Path) -> dict[str, Any] | None:
    """``url`` を ``dest``（空のディレクトリ）へ clone する。

    ``<host>/<owner>/<repo>`` は ssh（``git@host:owner/repo.git``）→ https の順に試し、取得の記録
    ``{url: 使った URL, failed: [先に落ちた試行]}`` を返す（lifecycle の ``requested.fetch``。URL はここで組んだ
    もので資格情報を含まない）。ssh は理由を問わず落ちたら https へ進む（鍵が無い・host key が未登録・ssh が
    無い、のどれでも https で取れる見込みがある）。それ以外（URL・手元のパス）は 1 回だけ試し、``None`` を返す。
    """
    match = HOSTED_RE.match(url)
    if match is None:
        _clone_one(url, dest, None)
        return None
    host, owner, repo = match["host"], match["owner"], match["repo"]
    attempts = ((f"git@{host}:{owner}/{repo}.git", _SSH_ENV), (f"https://{host}/{owner}/{repo}.git", _HTTPS_ENV))
    failed: list[dict[str, Any]] = []
    for candidate, env_extra in attempts:
        try:
            _clone_one(candidate, dest, env_extra)
        except GitError as exc:
            if exc.detail_code == "git_not_found":
                raise
            failed.append({"url": candidate, "message": exc.message, "stderr": exc.stderr or None})
            _empty(dest)
            continue
        return {"url": candidate, "failed": failed}
    raise GitError(
        "git_clone_failed",
        f"{url} を ssh でも https でも取得できません（repo を読む権限と、git の認証を確かめてください）",
        stderr="\n".join(f"[{f['url']}] {f['stderr'] or f['message']}" for f in failed),
    )


def _clone_one(url: str, dest: Path, env_extra: dict[str, str] | None) -> None:
    _git(
        ["clone", "--quiet", url, str(dest)],
        cwd=None,
        timeout=_NETWORK_TIMEOUT_SECONDS,
        detail_code="git_clone_failed",
        env_extra=env_extra,
    )


def _empty(dest: Path) -> None:
    """失敗した clone が残した中身を消し、``dest`` を空のディレクトリに戻す（次の試行のため）。"""
    if dest.exists():
        remove_checkout(dest)
    dest.mkdir(parents=True)


def fetch(checkout: Path) -> None:
    _git(
        ["fetch", "--quiet", "--tags", "--prune", "origin"],
        cwd=checkout,
        timeout=_NETWORK_TIMEOUT_SECONDS,
        detail_code="git_fetch_failed",
    )


def resolve_commit(checkout: Path, ref: str | None) -> str:
    """``ref`` を commit SHA に解決する。省略時は remote の既定 branch（``origin/HEAD``）。

    branch 名は ``origin/<ref>`` を先に試す。clone 直後の local branch は既定 branch 1 本しか無く、
    update 後は local branch が古いままなので、remote 側を正にする。
    """
    candidates = ["origin/HEAD"] if ref is None else [f"origin/{ref}", ref]
    for candidate in candidates:
        try:
            return _git(
                ["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
                cwd=checkout,
                timeout=_LOCAL_TIMEOUT_SECONDS,
                detail_code="ref_not_found",
            )
        except GitError as exc:
            if exc.detail_code != "ref_not_found":
                raise
    raise GitError("ref_not_found", f"ref {ref or 'origin/HEAD'} を commit に解決できません")


def checkout_detached(checkout: Path, sha: str) -> None:
    _git(
        ["checkout", "--quiet", "--detach", sha],
        cwd=checkout,
        timeout=_LOCAL_TIMEOUT_SECONDS,
        detail_code="git_checkout_failed",
    )


def source_key(url: str) -> str:
    """取得元を比べるための形。リモートは ``<host>/<path>`` に揃え、https と ssh の違いを区別しない（#2561）。

    末尾の ``/`` と ``.git`` の有無も区別しない。手元のパスと ``file://`` はそのまま。
    """
    base = url.rstrip("/").removesuffix(".git")
    match = _URL_RE.match(base) or (None if "://" in base else _SCP_RE.match(base))
    return f"{match['host'].lower()}/{match['path']}" if match else base


def same_source(a: str | None, b: str) -> bool:
    """取得元が同じか（:func:`source_key` で比べる）。"""
    return a is not None and source_key(a) == source_key(b)


def remove_checkout(path: Path) -> None:
    """clone した作業ツリーを消す。

    git の object（読み取り専用）も消せるよう、失敗したら書き込み可にしてやり直す（Windows）。

    リンク（``--link`` の symlink・ジャンクション）は ``OSError`` で拒み、何も消さない。呼び手の判定が崩れても
    利用者の作業フォルダへ削除を及ぼさない最後の砦（rmtree はジャンクションに対して黙って戻り、偽の成功になる。
    #2999 意思決定 D3）。
    """
    if paths.is_link(path):
        raise OSError(f"リンクは clone として消しません（先を残します）: {path}")

    def _onexc(func: Any, target: str, _exc: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE)
        func(target)

    shutil.rmtree(path, onexc=_onexc)
