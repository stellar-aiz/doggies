"""Linux bubblewrap enforcement（#941 / epic #935 S3）。

dog プロセスを ``bwrap``（unprivileged user namespace）配下で走らせ、#869 の兄弟クライアント
漏洩を mount namespace で塞ぐ。ADR ``20260702`` の Linux 行「同等維持」に従い、read は
**allowlist** モデル（docker と同じ「物理的に存在しない」保証。seatbelt の denylist モデルは
踏襲しない）。

- bind 集合: project(rw) + doggies 自身のランタイム（``sys.executable`` の install root。
  ``claude_agent_sdk/_bundled/claude`` 含む, ro）+ 実行に必要な最小限のシステムパス（bwrap/Flatpak
  標準イディオム: ``/usr`` ro-bind + merged-usr symlink + ``/proc`` ``/dev`` + DNS/TLS 用の
  ``/etc`` 選択 bind）+ session tmp(rw)。tenant tree・資格情報 dir は一切 bind しないため、
  confined プロセスの mount namespace 内には**物理的に存在しない**（denylist と違い「deny 判定」
  ではなく「そもそも無い」）。**bind する root の導出は ``_bind_roots`` が唯一の点**で、実装
  （``confinement_args`` の ``--ro-bind``/``--bind``）と宣言（``confinement_plan`` の
  ``read_roots``/``write_roots``）が同じそこを通る（#1641）。
- fail-closed: 非 Linux・``bwrap`` 不在では実行しない（unsandboxed に落とさない）。

end-to-end の実 dog 実行（Claude/Codex 完走）は本 issue のスコープ外。契約レベルの confinement
保証（sibling read が ENOENT）のみを対象とする（#941）。

seam（``confinement`` の Enforcement registry）へは本モジュール自身が import 時に自己登録する
（末尾の ``register_enforcement(enforcement())``）。``confinement/__init__.py`` 側は bare import でこの
モジュールの読み込みをトリガーするだけで、attribute access は行わない（#958）。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

from doggies.services.confinement import child_stderr
from doggies.services.runlog_recovery import close_session, open_session

import click

from doggies.services import confinement

log = logging.getLogger(__name__)

ENFORCEMENT_NAME = "bwrap"

# merged-usr（Debian/Ubuntu 標準）で /lib 等が usr/lib への symlink になっているディレクトリ名。
# host が非 merged-usr（実ディレクトリ）の場合は _base_system_args が ro-bind へフォールバックする。
_USR_MERGED_DIRS: tuple[str, ...] = ("lib", "lib64", "bin", "sbin")

# 存在すれば ro-bind する任意のシステムパス（DNS 解決・TLS 証明書検証に必要）。
_OPTIONAL_SYSTEM_BINDS: tuple[str, ...] = ("/etc/resolv.conf", "/etc/ssl", "/etc/nsswitch.conf")


def _bwrap_bin() -> str | None:
    """host の ``bwrap`` 実行パス。パッケージのインストール場所は distro 依存のため PATH 解決する。"""
    return shutil.which("bwrap")


def _base_system_args() -> list[str]:
    """bwrap/Flatpak の標準イディオムで confined プロセスに最小限の実行環境を与える引数群。

    project/venv/session-tmp の bind はここに含めない（呼び出し側が project 固有の値で追加する）。
    """
    args = ["--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev"]
    for name in _USR_MERGED_DIRS:
        host_path = Path(f"/{name}")
        if host_path.is_symlink() or not host_path.exists():
            # merged-usr: host でも /lib 等は usr/lib への symlink。新 namespace 内で再現する
            # （symlink はターゲットの実在有無に関わらず張れる）。
            args += ["--symlink", f"usr/{name}", f"/{name}"]
        else:
            # 非 merged-usr distro: 実ディレクトリとして別途 bind する。
            args += ["--ro-bind", str(host_path), str(host_path)]
    for p in _OPTIONAL_SYSTEM_BINDS:
        if Path(p).exists():
            args += ["--ro-bind", p, p]
    return args


def _runtime_root() -> Path:
    """doggies 自身が動いている Python 環境のルート（venv でも system install でも成立）。

    ``sys.prefix`` は Python 標準ライブラリが「このインタプリタが属する環境のルート」を返す
    ために用意する専用 API（venv 作成時に ``pyvenv.cfg``/site 初期化で設定され、``sys.executable``
    の実体がシンボリックリンクかコピーかに依存しない）。旧実装
    （``Path(sys.executable).resolve().parent.parent``）は uv が管理する venv で
    ``sys.executable`` がシンボリックリンクのため ``.resolve()`` がリンク先（uv の共有 Python
    本体）へ飛んでしまい、venv 自体を指せない不具合があった（#972 実測）。
    ``claude_agent_sdk/_bundled/claude`` を含む site-packages がこの配下にあるため、ここを
    ro-bind すると bundled CLI もそのまま使える（ADR の venv ro+exec 要件）。
    """
    return Path(sys.prefix)


def _doggies_bin() -> Path:
    """dog を起動する実行ファイルのパス（#970 / 凍結対応は #1620）。

    **凍結配布（PyInstaller onefile）では ``sys.executable`` 自身**（下記 console script の話は
    非凍結の場合）。凍結では ``_runtime_root()`` が展開先の ``_MEIPASS`` を指し、そこに
    ``bin/doggies`` は**存在しない**（2026-08-05 実測: ``exists() == False``）。判定と置き場の
    grant は ``confinement.frozen_dog_entrypoint`` / ``frozen_entrypoint_roots`` が 3 enforcement
    共通で持つ。

    ``doggies`` は console script（``pyproject.toml`` の ``[project.scripts] doggies =
    "doggies.cli:cli"``）として配布され、``doggies`` package に ``__main__.py`` が無いため
    ``python -m doggies`` は動かない（実測: "No module named doggies.__main__"）。console
    script は venv レイアウト上 ``sys.executable`` と同じ ``bin/`` 配下に置かれ、そこは
    ``_runtime_root()`` として既に ro-bind 済みのため、sandbox 内から確実にアクセスできる
    （PATH 検索に頼らない。bwrap は project 外の PATH 解決に依存できる保証が無いため）。
    ``_runtime_root()`` が既に持つ「venv レイアウト」前提を再利用し、独立に導出しない。
    """
    if (frozen := confinement.frozen_dog_entrypoint()) is not None:
        return Path(frozen[0])
    return _runtime_root() / "bin" / "doggies"


def _interpreter_roots() -> list[Path]:
    """venv の interpreter が連鎖の途中で通る綴りすべての install root（#1609 で複数化）。

    導出は ``confinement.interpreter_roots`` が正本（3 enforcement 共有）。venv の ``bin/python``
    は base interpreter への symlink であるのが標準（PEP 405）で、console script
    （``_doggies_bin()``）の shebang 行はこの symlink パスをそのまま書くため、exec 時に kernel が
    連鎖を辿る。**``.resolve()`` 1 発だと uv の別名ディレクトリが namespace に存在せず
    ``execvp ... No such file or directory`` になる**（#1609、実 bwrap で実測）。

    実体が ``_runtime_root()`` の外にある場合に bind が要るのは #972（GH Actions の
    hostedtoolcache で顕在化）。ローカル開発機では ``/usr`` 配下に収まり
    ``_base_system_args()`` の bind で偶然カバーされることがある。

    **凍結配布では空を返す**（#1620）。理由は seatbelt 側の同名関数と同じ。
    """
    if getattr(sys, "frozen", False):
        return []
    return confinement.interpreter_roots(runtime_root=_runtime_root())


def _own_asset_roots() -> list[Path]:
    """bind / grant 対象の doggies 自身の資産 root（``src/`` と ``core/``。不在のものは落とす）。#1621。

    何を返すか・なぜ要るかは ``assets.own_asset_roots`` の docstring が正本で、seatbelt も
    **同じ関数**を通る。ここが足すのは ``_skills_root`` と同じ 1 点だけ:

    - **不在のものを落とす**。bwrap は実在しない source path の bind で**起動ごと失敗する**
      （``_OPTIONAL_SYSTEM_BINDS`` と同じ流儀）

    この絞り込みを共有側（``assets.own_asset_roots``）へ持ち上げないのは **軸 B**（enforcement 固有の
    性質。``confinement`` の docstring の 3 軸）による —
    SBPL は存在しない path の allow を書いても害が無いので、seatbelt には要らない条件である。共有側に
    ``existing_only=`` のような knob を生やして吸収してはならない。

    宣言（plan）と実装（bind）が同じ導出を通ることは、#1641 以降 ``_bind_roots`` が担う
    （この関数はそこから 1 度だけ呼ばれる）。
    """
    # 関数ローカル import の理由は ``confinement.user_skills_dir`` のコメントを参照。
    from doggies.assets import own_asset_roots

    return [root for root in own_asset_roots(runtime_root=_runtime_root()) if root.is_dir()]


def _skills_root(backend_name: str, *, home: Path | None) -> Path | None:
    """bind / grant 対象の user scope skills root（不在なら ``None``）。#1518。

    **不在時に ``None`` を返す**のは bwrap が実在しない source path の bind で起動ごと失敗する
    ため（``_OPTIONAL_SYSTEM_BINDS`` と同じ流儀）。host は spawn 直前に ``install_user_skills``
    を呼ぶので実運用では常在する。宣言（plan）と実装（bind）が同じ導出を通ることは、#1641 以降
    ``_bind_roots`` が担う（この関数はそこから 1 度だけ呼ばれる）。
    """
    root = confinement.user_skills_dir(backend_name, home=home)
    return root if root.is_dir() else None


class _BindRoot(NamedTuple):
    """confined プロセスへ持ち込む root 1 つ。``writable`` が ``--bind`` / ``--ro-bind`` を決める。"""

    root: Path
    writable: bool


def _bind_roots(
    project: Path,
    session_tmp: Path,
    *,
    backend_name: str = "claude",
    home: Path | None = None,
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> list[_BindRoot]:
    """confined プロセスへ持ち込む root を **mount 順**に並べた、bwrap の唯一の導出（#1641）。

    ``bind_roots`` は利用者が承認した project 外の rw root（#2442。``--bind``）。実在しないものは落とす
    （軸 B）。意味は ``confinement.run_confined`` が正本。

    ``confinement_args``（実装 = ``--ro-bind`` / ``--bind``）と ``confinement_plan``（宣言 =
    ``read_roots`` / ``write_roots``）が**この 1 関数**を通る。別々に導出すると、片方だけ更新
    しても誰も落ちない：plan は本番から 1 度も呼ばれないので挙動は壊れず、**契約スイートが
    偽の安心を作る**形でだけ症状が出る（#1625 の ``session_tmp`` が実例で、``can_read`` が
    ``False`` を宣言している間もスイートは緑だった）。同じクラスの食い違いは windows が #1552、
    seatbelt が #1605、bwrap が #1625 と 3 回起きている。seatbelt の ``read_roots()`` が前例で、
    bwrap は ro/rw の打ち分けがあるぶん ``(root, writable)`` の並びを返す。

    **戻り値の順序は仕様である。** bwrap は引数順にマウントを積むので、後から重ねたものが勝つ。
    凍結 entrypoint の置き場を project の後に置いてあるのはそのため（``_hardlink_mask_args``
    の mask が project bind より後でなければ消えるのと同じ理由）。

    **``_base_system_args()`` の OS baseline（``/usr`` 等）はここに含めない。** ここが表すのは
    doggies 固有の grant だけで、plan もそれに従う（``ConfinementPlan`` の docstring 参照）。

    ``tool_roots`` は verb が申告した managed tool root（#1733。意味は
    ``confinement.run_confined`` が正本）。ro でのみ持ち込むので ``write_roots`` には現れない。

    ``project`` / ``session_tmp`` は**渡されたまま**返す（解決は呼び出し側の責務）。``plan`` 側は
    ``can_read`` が「roots は解決済み」を前提に ``is_relative_to`` で判定するので resolve 済みを
    渡し、``confinement_args`` 側は ``_hardlink_mask_args`` の走査結果と prefix を揃えるため
    受け取った値をそのまま渡す。
    """
    roots = [
        # doggies 自身が動いている Python 環境（``claude_agent_sdk/_bundled/claude`` を含む
        # site-packages がこの配下にある。ADR の venv ro+exec 要件）。
        _BindRoot(_runtime_root(), False),
    ]
    for asset_root in _own_asset_roots():
        # editable install（doggies 自身の実配布方式）では、package の実体（src/）も persona /
        # schema（core/）も _runtime_root() の外（git checkout 側）にある。bind しないと
        # ``import doggies`` が sandbox 内で解決できず（#970 実測: ModuleNotFoundError）、
        # stages.py の import 時に load_stage_manifest が落ちる（2026-08-04 の本番障害）。
        roots.append(_BindRoot(asset_root, False))
    for interpreter_root in _interpreter_roots():
        # venv の bin/python は base interpreter への symlink（PEP 405）。console script の
        # shebang がこの symlink を辿るため、実体（_runtime_root() の外）も ro-bind しないと
        # exec 時の shebang 解決が sandbox 内で ENOENT になる（#972 実測: GH Actions CI）。
        #
        # **連鎖の途中の綴りも bind する**（#1609）。uv は python store に minor 版の別名
        # ディレクトリを作り venv はそれを経由するので、解決済み root だけ bind すると別名が
        # namespace に存在せず ``execvp ... No such file or directory`` になる（実 bwrap で実測）。
        roots.append(_BindRoot(interpreter_root, False))
    skills_root = _skills_root(backend_name, home=home)
    if skills_root is not None:
        # host が install した user scope の skills を **ro** で持ち込む（#1518）。bwrap は
        # ``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME`` を redirect しないので、子は host と同じパスを
        # 探す（実測 2026-08-04: claude は ``$HOME/.claude/skills``、codex は
        # ``$HOME/.agents/skills`` を含む和集合）。bind していないと mount namespace 内に
        # そもそも存在せず、犬は ``Unknown skill`` のまま完走していた。**ro** なので
        # epic #935 の ``skills(ro)`` は namespace レベルで保たれる。
        roots.append(_BindRoot(skills_root, False))
    # 檻へ注入する物（``~/.doggies/injections/{dog}/``）はここで持ち込まない。使う verb が自分の犬の分だけを
    # ``tool_roots`` で申告し、下のループで ro-bind される（#2502）。
    for tool_root in tool_roots:
        # verb が申告した managed tool root（#1733）。**ro-bind** なので read + exec は通り、
        # 子が tool を改竄して以後の run を汚す経路は塞がれたままになる。
        #
        # **不在のものは落とす**（**軸 B**。``_own_asset_roots`` / ``_skills_root`` と同じ流儀）:
        # bwrap は実在しない source path の bind で起動ごと失敗する。tool は verb の setup が
        # 入れるものなので、未 setup の端末では実在しない方が通常である。この絞り込みを共有側
        # （seam）へ持ち上げてはならない — SBPL は存在しない path の allow を書いても害が無い。
        #
        # **resolve する**: HOME 由来の ro root という点で ``_skills_root``
        # （``confinement.user_skills_dir`` が resolve 済みを返す）と同じ性質なので同じ扱いにする。
        # ``project`` / ``session_tmp`` を渡されたまま返すのは ``_hardlink_mask_args`` と prefix を
        # 揃えるためで、tool root にその制約は無い。
        if tool_root.is_dir():
            roots.append(_BindRoot(tool_root.resolve(), False))
    # 唯一の rw。epic #935 の不変則が書き込みを許す 2 つ（project と per-run の session tmp）。
    roots.append(_BindRoot(project, True))
    roots.append(_BindRoot(session_tmp, True))
    for bind_root in bind_roots:
        if bind_root.is_dir():
            roots.append(_BindRoot(bind_root.resolve(), True))
    for root in confinement.frozen_entrypoint_roots():
        # 凍結配布では配布バイナリ自身が entrypoint なので、その置き場を ro-bind しないと
        # mount namespace 内に exec 対象が存在しない（#1620）。非凍結では空。
        roots.append(_BindRoot(root, False))
    return roots


def confinement_plan(
    *,
    project: str | Path,
    session_tmp: str | Path,
    backend_name: str = "claude",
    home: Path | None = None,
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> confinement.ConfinementPlan:
    """bwrap の ``ConfinementPlan``（allowlist read モデル）。契約スイートが検証する。

    docker と同じ allowlist（bind したものだけが存在する）。tenant tree・資格情報 dir は
    bind しないため mount namespace 内には物理的に存在しない（ADR の Linux 行「同等維持」）。

    ``read_roots`` / ``write_roots`` は ``confinement_args`` と**同じ ``_bind_roots()``** から取る
    ので、宣言（plan）と実装（bind）がずれない（#1641。理由はそちらの docstring）。``session_tmp``
    が read / write の**両方**に入るのもその帰結である（#1625。実体は ``--bind`` = rw なので、
    read を宣言しないと「書けるが読めない」という実態と食い違う宣言になる。同じ食い違いは
    windows が #1552、seatbelt が #1605 で解消済みで、契約スイートが 3 enforcement 横断で見る）。

    ``backend_name`` は user scope skills root（claude→``~/.claude`` / codex→``~/.agents``）を
    決める。``home`` は canary が fixture の $HOME で検証するための seam（seatbelt の
    ``build_profile(home=)`` と同じ役割で、本番経路は渡さない）。

    ``grants_egress_credential`` は allowlist から導出する（``confinement.grants_egress_credential()``。#1598）。
    """
    proj = Path(project).resolve()
    tmp = Path(session_tmp).resolve()
    binds = tuple(Path(r).resolve() for r in bind_roots)
    roots = _bind_roots(proj, tmp, backend_name=backend_name, home=home, tool_roots=tool_roots, bind_roots=binds)
    return confinement.ConfinementPlan(
        project=proj,
        read_roots=tuple(r.root for r in roots),
        write_roots=tuple(r.root for r in roots if r.writable),
        settings_scrubbed=True,
        grants_egress_credential=confinement.grants_egress_credential(),
    )


def _hardlink_mask_args(project: Path) -> list[str]:
    """project 配下の hardlink を ``--ro-bind /dev/null`` で潰す引数を組む（#1597）。

    project 内の path でも ``st_nlink > 1`` なら他テナントの inode を指しうる。seatbelt は SBPL の
    ``(file-attribute has-multiple-names)`` で実行時に弾けるが、**bwrap には同等の述語が無い**
    （mount namespace は path の可視性を制御するだけで、同一 inode への別 path を分離しない）。
    そこで起動前に走査し、該当 path へ個別にマウントを被せる。

    **mask の実体が ``/dev/null`` なのは実測で選んだ**（2026-08-05、debian:stable-slim の実 bwrap、
    非 root uid=1000 でも確認）。read が拒否されるのは bwrap が bind に ``MS_NODEV`` を付けるため
    で、デバイスノードの open が EACCES になる（``cat /dev/null`` が rc=0 だから素通りする、という
    のは**誤った推論**だった）:

    ========================  ========  ========  ========  ==========
    案                        normal_r  hard_r    hard_w    兄弟の中身
    ========================  ========  ========  ========  ==========
    現状（mask なし）         T         **T**     **T**     **破壊**
    ``--ro-bind /dev/null``   T         F         F         保護
    mode-000 の空ファイル     T         **T**     F         保護
    空ディレクトリ            **F**     F         F         保護
    ========================  ========  ========  ========  ==========

    mode-000 案は **root が貫通する**ので却下（コンテナ検証で表面化した）。空ディレクトリ案は
    ファイルの上にディレクトリを bind できず ``bwrap`` ごと起動失敗するので却下。

    **検出しても起動は続ける**（#1597 意思決定 2）。fail-closed で拒否すると、正当な hardlink が
    1 つでもある project で犬が一切動かなくなる。不変則は mask で満たせるので拒否まで倒さない。

    **残存リスク: TOCTOU。** 起動後に張られた hardlink は捕まえられない。confined 子自身は
    hardlink を作れない（実測: ``os.link`` が ``PermissionError errno=1``）ので、成立するのは
    「実行中に外部ツールが張る」場合に限られる。macOS は SBPL が動的評価なのでこの差が無い。

    走査は project 配下のみで、symlink は辿らない（``followlinks=False``）。symlink 経由の脱出は
    sandbox が解決先で判定するため別途塞がれている（canary #14）。走査コストは線形で、実測では
    21,245 ファイルが 77ms だった。
    """
    masked: list[Path] = []
    for parent, _dirs, files in os.walk(project, followlinks=False):
        for name in files:
            path = Path(parent) / name
            try:
                info = path.lstat()
            except OSError:
                # 走査中に消えた / 読めない。**ここで ``.exists()`` を使わない**のは、confined 下で
                # ``Path.exists()`` が EPERM を握りつぶさず送出するため（#1640）。
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                masked.append(path)
    confinement.record_hardlink_masked(masked)
    args: list[str] = []
    for path in masked:
        args += ["--ro-bind", "/dev/null", str(path)]
    return args


def confinement_args(
    bwrap_bin: str,
    project: Path,
    session_tmp: Path,
    *,
    backend_name: str = "claude",
    home: Path | None = None,
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> list[str]:
    """``bwrap`` の ``--`` 手前部分（confinement 本体）を組み立てる。

    ``build_bwrap_command`` と実行時テスト（``test_bwrap.py``）の両方がこれを呼ぶことで、
    「本番が実際に実行する隔離引数」と「テストが検証する引数」を単一の定義に保つ。以前は
    3 箇所（本関数相当 + テスト 2 箇所）で手書き複製しており、``--unshare-all``（mount/user
    namespace を作る隔離の要）が本番側から抜けてもテストが検知できない穴があった。

    bind する root は ``confinement_plan``（宣言）と**同じ ``_bind_roots()``** から取る（#1641）。
    ここに直接 root を足してはならない — 足すなら ``_bind_roots`` へ足す（宣言も同時に効く）。
    OS baseline（``_base_system_args()``）だけは plan に現れないのでここに残る。

    ``backend_name`` / ``home`` / ``tool_roots`` の意味は ``confinement_plan`` と同じ
    （#1518 / #1733）。
    """
    args = [bwrap_bin, *_base_system_args()]
    for root, writable in _bind_roots(
        project, session_tmp, backend_name=backend_name, home=home, tool_roots=tool_roots, bind_roots=bind_roots
    ):
        args += ["--bind" if writable else "--ro-bind", str(root), str(root)]
    # **project の bind より後**に置く（bwrap は引数順にマウントを積むので、先に置くと
    # project の bind に上書きされて mask が消える）。
    args += _hardlink_mask_args(project)
    args += [
        "--chdir",
        str(project),
        "--die-with-parent",
        "--unshare-all",
        "--share-net",
    ]
    return args


def build_bwrap_command(
    bwrap_bin: str,
    inner_argv: list[str],
    project: Path,
    session_tmp: Path,
    *,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> list[str]:
    """``bwrap <args> -- <doggies argv>`` を組み立てる（argv の /work を実 project に読み替え）。

    argv は container 規約（``/work``）で来るため、host 実行では実 project パスへ差し替える
    （seatbelt と同型の暫定 shim。#958 で seam 全体が中立化されれば不要になる）。
    doggies バイナリは ``_doggies_bin()``（sys.executable と同じ bin/ 配下、ro-bind 済み）を
    直接指定する（``python -m doggies`` は ``__main__.py`` 不在のため動かない。#970）。
    """
    translated = [str(project) if a == confinement.PROJECT_PLACEHOLDER else a for a in inner_argv]
    args = confinement_args(
        bwrap_bin, project, session_tmp, backend_name=backend_name, tool_roots=tool_roots, bind_roots=bind_roots
    )
    return [*args, "--", str(_doggies_bin()), *translated]


def child_tmp_env(session_tmp: Path) -> dict[str, str]:
    """子の一時領域を per-run の ``session_tmp`` へ向ける env（#1622 / #1674）。

    ``TMPDIR``/``TMP``/``TEMP``: write allowlist は「project + session tmp」に絞られており、host から
    継承した ``TMPDIR`` は mount namespace 内に bind されていないため、その値はもはや書けない。
    向け直さないと node 系（claude CLI の ``os.tmpdir()``）はフォールバックが無く EPERM で落ち、
    Python 系の ``tempfile`` は候補リストの末尾（= cwd = **project**）へ黙って書く（seatbelt 側 #1552 の
    実測と同型）。後者は OneDrive 同期下の client フォルダを汚すので、失敗より質が悪い。

    ``CLAUDE_CODE_TMPDIR``（#1674）: bundled Claude CLI は Bash tool の作業領域 root を
    ``CLAUDE_CODE_TMPDIR ?? "/tmp"`` から引くので、``TMPDIR`` を向け直してもここには効かない。
    **bwrap には seatbelt と同じ穴がある**が、症状の出方は違う: ``_base_system_args`` は ``/tmp`` を
    bind も tmpfs 化もしないため、``/tmp/claude-<uid>`` は EPERM ではなく namespace の一時 root へ落ち、
    **成功したように見えて host には何も残らない**（``_rt_10`` が記録する bwrap の性質と同型）。
    どちらの enforcement でも「CLI の作業領域が session tmp の外に出る」ことが不変則違反なので、
    同じ 1 行で塞ぐ。

    seatbelt にも同名・同値の関数があるが**共有しない**（ADR ``20260702`` §重複と集約の posture の
    軸 B。適用実績 #5 が同じ辞書について既に「集約しない」と裁定済み）。上記のとおり値は同じでも
    理由が違い、windows は同じ形にそもそも乗れない。canary の runtime probe が製品の値を写さずに
    引く入口でもある（検証項目 #21）。
    """
    tmp = str(session_tmp)
    return {"TMPDIR": tmp, "TMP": tmp, "TEMP": tmp, "CLAUDE_CODE_TMPDIR": tmp}


def _confined_env(session_tmp: Path, backend_name: str = "claude") -> dict[str, str]:
    """confined 子へ渡す env（#1598 / #1622）。``run_bwrap`` / ``launch_bwrap`` の唯一の env 構築点。

    host env の引き継ぎと ``IN_CONTAINER_ENV`` sentinel は ``confinement.child_env``（allowlist）が持つ。
    #1598 以前はこの 1 行（``{**os.environ, ...}``）が ``run_bwrap`` と ``launch_bwrap`` に
    **ベタ書きで 2 つ**あり、seatbelt が ``seatbelt._confined_env`` に寄せているのと非対称だった。
    2 箇所へ散らさないためにここを唯一の点とする。

    子の一時領域（Bash tool の作業領域を含む）を per-run の ``session_tmp`` へ向け直すのは
    ``child_tmp_env``（理由はそちらの docstring）。allowlist 化そのものは #1598 で済んでいたが、
    ``TMPDIR`` の向け直しはそこでは未着手だった（#1622 の背景）。
    """
    return confinement.child_env(child_tmp_env(session_tmp), backend_name)


def _ensure_available() -> str:
    """fail-closed: 非 Linux / ``bwrap`` 不在では confine できないので実行を止める。bwrap の実行パスを返す。"""
    if sys.platform != "linux":
        raise click.ClickException(
            f"bwrap enforcement は Linux 専用です（現在: {sys.platform}）。DOGGIES_CONFINEMENT を見直してください。"
        )
    bwrap_bin = _bwrap_bin()
    if bwrap_bin is None:
        raise click.ClickException(
            "bwrap（bubblewrap）が見つかりません。`apt-get install bubblewrap` 等で導入してください。"
        )
    return bwrap_bin


def _conversation_session_tmp(conversation_id: str) -> Path:
    """会話に紐づく session tmp（同じ ``conversation_id`` なら同じディレクトリ）。#1662。

    seatbelt の同名関数と**同じ形だが別実装**である（ADR §重複と集約の posture の**軸 B**）:
    bwrap の session tmp は ``tempfile.mkdtemp(prefix="doggies-bwrap-")`` で作られ、seatbelt の
    ``doggies-sessions`` 階層を持たない。置き場の規約が enforcement 固有なので、共有すると
    どちらかの流儀を壊す。

    ``conversation_id`` を直接ディレクトリ名にせずハッシュへ畳むのは、外から来る値を
    ファイル名にすると traversal（``../``）を許す形になるため。
    """
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:16]
    session_tmp = Path(tempfile.gettempdir()) / f"doggies-bwrap-conv-{digest}"
    session_tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
    return session_tmp


def run_bwrap(
    argv: list[str],
    *,
    project_dir: str | Path,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
    conversation_id: str | None = None,
    **_kwargs: object,
) -> int:
    """dog を bwrap 配下で同期実行し exit code を返す（旧 docker one-shot 経路相当。#980 で削除済み）。

    ``backend_name`` は user scope skills root の bind 先を決める（``confinement_args`` / #1518）。
    #1518 以前は ``**_kwargs`` が seam から渡る ``backend_name`` を黙って握り潰しており、
    seatbelt（``run_seatbelt(..., backend_name=...)``）と非対称だった。
    ``tool_roots`` は verb が申告した managed tool root（#1733）で、ro-bind として持ち込む。
    ``**_kwargs`` は docker 専用 pass-through の受け皿（詳細は ``confinement.run_confined`` 参照）。
    """
    bwrap_bin = _ensure_available()
    project = Path(project_dir).resolve()
    # 会話に紐づく session tmp は run をまたいで残す（#1662。意味と代償は
    # ``confinement.run_confined`` の docstring が正本）。破棄すると次のターンの
    # ``--resume`` が LLM CLI の session state を失う。
    keep_session_tmp = conversation_id is not None
    session_tmp_dir = (
        str(_conversation_session_tmp(conversation_id))
        if keep_session_tmp
        else tempfile.mkdtemp(prefix="doggies-bwrap-")
    )
    try:
        session_tmp = Path(session_tmp_dir)
        cmd = build_bwrap_command(
            bwrap_bin,
            argv,
            project,
            session_tmp,
            backend_name=backend_name,
            tool_roots=tool_roots,
            bind_roots=bind_roots,
        )
        log.info("bwrap: %s", " ".join(cmd))
        # stderr は tee して親の RunLog に残す（#2078）。stdout は --json wire なので触らない。
        env = _confined_env(session_tmp, backend_name) | open_session(project, session_tmp)
        return child_stderr.run_with_stderr_tee(cmd, cwd=project, env=env)
    finally:
        close_session(project, Path(session_tmp_dir))
        if not keep_session_tmp:
            shutil.rmtree(session_tmp_dir, ignore_errors=True)


class BwrapWorker:
    """bwrap の persistent worker ハンドル（``ConfinedWorker`` Protocol 準拠。#981 S5b）。

    bwrap は ``--unshare-all`` で新規 PID namespace を作り、自身がその namespace の pid1 相当として
    振る舞う（bubblewrap の標準挙動）。よって asyncio subprocess ハンドルへ直接 ``SIGTERM``/``SIGKILL``
    を送るだけで、bwrap が namespace 内の実プロセス（worker 本体、``_listen_worker`` の既存
    ``loop.add_signal_handler`` がグレースフル停止を担う）へ転送する。docker の ``docker stop``
    が PID1 へ SIGTERM を送る現行の仕組みと同型で、Windows のような別ユーザー/セッション境界が
    無いため、新規の stop-sentinel は不要（worker 側の変更ゼロで載る）。
    """

    def __init__(self, *, name: str, proc: asyncio.subprocess.Process, project: Path, session_tmp_dir: str) -> None:
        self._name = name
        self._project = project
        self._proc = proc
        self._session_tmp_dir = session_tmp_dir

    @property
    def name(self) -> str:
        return self._name

    async def astop(self) -> None:
        """``SIGTERM`` を送る。worker の既存シグナルハンドラが猶予内で graceful に畳む。"""
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    async def kill(self) -> None:
        """2 回目の停止要求用 escape hatch。``SIGKILL`` で namespace ごと即座に落とす。"""
        with contextlib.suppress(ProcessLookupError):
            self._proc.kill()

    async def wait(self) -> int:
        """bwrap プロセスの exit を待ち、exit code を返す。session tmp は exit 後に必ず削除する。"""
        try:
            return await self._proc.wait()
        finally:
            await asyncio.to_thread(close_session, self._project, Path(self._session_tmp_dir))
            shutil.rmtree(self._session_tmp_dir, ignore_errors=True)


async def launch_bwrap(
    argv: list[str],
    *,
    project_dir: str | Path,
    name: str,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    **_kwargs: object,
) -> BwrapWorker:
    """persistent worker を bwrap 配下で detached 起動し、停止 API を持つハンドルを返す（#981 S5b）。

    ``run_bwrap`` と同じ confinement 引数（``build_bwrap_command``）を使うが、同期 ``subprocess.run``
    ではなく ``asyncio`` の detached subprocess として起動する（worker は listen セッションの全寿命を
    生きる）。停止は ``BwrapWorker.astop``/``kill`` が直接 signal を送るだけで、docker の
    ``PersistentContainer`` のような専用 stop コマンドは不要。

    ``backend_name`` / ``tool_roots`` は ``run_bwrap`` と同じ（user scope skills root の bind 先
    / verb が申告した managed tool root。#1518 / #1733）。
    ``**_kwargs``（``hydrate_globs``/``image`` 等）は中立契約の pass-through 受け皿で、現在
    どの enforcement も消費しない（詳細は ``confinement.launch_confined`` 参照）。
    """
    bwrap_bin = _ensure_available()
    project = Path(project_dir).resolve()
    session_tmp_dir = tempfile.mkdtemp(prefix="doggies-bwrap-")
    try:
        session_tmp = Path(session_tmp_dir)
        cmd = build_bwrap_command(
            bwrap_bin, argv, project, session_tmp, backend_name=backend_name, tool_roots=tool_roots
        )
        log.info("bwrap launch: %s", " ".join(cmd))
        # NOTE: stderr は継承のまま。#2078（confined 子の stderr を親の RunLog へ tee）は
        # one-shot ``run`` のみが対象で、launch は意思決定 #4 で別 Issue へ送っている
        # （worker の寿命と RunLog の寿命が一致しない）。同じ穴がここに残っている。
        env = _confined_env(session_tmp, backend_name) | await asyncio.to_thread(open_session, project, session_tmp)
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(project), env=env)
    except BaseException:
        await asyncio.to_thread(close_session, project, Path(session_tmp_dir))
        shutil.rmtree(session_tmp_dir, ignore_errors=True)
        raise
    return BwrapWorker(name=name, proc=proc, project=project, session_tmp_dir=session_tmp_dir)


def enforcement() -> confinement.Enforcement:
    """seam registry へ登録する bwrap Enforcement。

    ``launch``（persistent worker/listen）は ``launch_bwrap`` が担う（#981 S5b）。
    """
    return confinement.Enforcement(
        name=ENFORCEMENT_NAME,
        run=run_bwrap,
        launch=launch_bwrap,
        plan=confinement_plan,
        # 子は user scope へ **install できない**（#1565）: ``~/.claude`` / ``~/.agents`` を rw で
        # bind しないので、子側の ``install_user_skills`` は書き込めない。install は host の責務。
        # 読む方は #1518 で ``skills/`` だけを ``--ro-bind`` して届くようになった。
        child_owns_user_scope=False,
        session_tmp=_conversation_session_tmp,
    )


# self-registration（#958）: confinement/__init__.py はこのモジュールを bare import するだけで、実際の登録は
# ここが担う。register_enforcement/Enforcement は confinement/__init__.py の早い段階で定義済みのため、
# どちらが import の起点でも安全に解決できる。
confinement.register_enforcement(enforcement())
