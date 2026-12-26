"""Windows の既定 confinement: 直接ファイルツールを検査する tool-gate。

子は通常権限のプロセスとして起動し、LLM backend の hook が plan の read/write roots を
検査する。isolation_class="tool-layer"。Bash と任意コード実行は OS で隔離しないため、
全ファイルアクセスの読み取り隔離を保証しない。採用理由と制限は ADR に記録する。

config home と一時領域を session_tmp へ向け、Claude には skills を Skill ごとの Junction で届ける
（Codex は host の skills を自分で探す）。会話では安定した session_tmp を使い resume 状態を維持する。
run と launch は同じ起動準備を共有する。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path


from doggies.services import confinement
from doggies.services.confinement import child_stderr
from doggies.services.llm import auth_relay
from doggies.services.runlog import merge_handoffs, record_or_handoff
from doggies.services.runlog_recovery import close_session, open_session

log = logging.getLogger(__name__)

ENFORCEMENT_NAME = "windows-tool-gate"


def _conversation_session_tmp(conversation_id: str) -> Path:
    """会話に紐づく安定 session tmp（同じ ``conversation_id`` なら同じディレクトリ）。#1662。

    ``bwrap._conversation_session_tmp`` と同型。per-run の ``mkdtemp`` と違い**消さずに残す**ことで、
    LLM CLI の resume 状態（``$CLAUDE_CONFIG_DIR/doggies-claude-home/projects/*.jsonl``。config home は
    ``_child_env`` が session_tmp 配下へ向ける）がターンをまたいで残り、husky chat 等の
    多ターン会話の ``claude --resume <session_id>`` が成立する。これが無いと 2 ターン目が 1 ターン目の
    セッションを resume できず ``No conversation found with session ID`` で落ちる（実機で確認）。
    ``conversation_id`` を直接ディレクトリ名にせず hash へ畳むのは、外から来る値をパスに焼かないため。
    """
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:16]
    session_tmp = Path(tempfile.gettempdir()) / f"doggies-toolgate-conv-{digest}"
    session_tmp.mkdir(parents=True, exist_ok=True)
    return session_tmp


_WINDOWS_SYSTEM_ENV = (
    "SystemRoot",
    "SystemDrive",
    "windir",
    "ComSpec",
    "PATHEXT",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL",
    "PROCESSOR_REVISION",
)
_WINDOWS_PROFILE_ENV = ("LOCALAPPDATA", "USERPROFILE", "APPDATA")


def _runtime_root() -> Path:
    """doggies 自身が動いている Python 環境のルート。"""
    return Path(sys.prefix)


def _base_install_roots() -> list[Path]:
    """venv の base install root。導出は共通の interpreter_roots に従う。"""
    if Path(sys.base_prefix) == Path(sys.prefix):
        return []
    return confinement.interpreter_roots(runtime_root=_runtime_root())


def _own_asset_roots() -> list[Path]:
    """子が読む doggies の資産 root。実在するディレクトリだけを宣言する。"""
    from doggies.assets import own_asset_roots

    return [root for root in own_asset_roots(runtime_root=_runtime_root()) if root.is_dir()]


def _existing_tool_roots(tool_roots: tuple[Path, ...]) -> list[Path]:
    """実在する managed tool root を正規化する。"""
    return [root.resolve() for root in tool_roots if root.is_dir()]


def plan(
    *,
    project: str | Path,
    session_tmp: str | Path,
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> confinement.ConfinementPlan:
    """直接ファイルツールの read/write allowlist を宣言する。

    session_tmp は必須。project と承認済み bind は rw、runtime と資産は ro とする。
    この宣言は任意コード実行の OS 隔離を保証しない。
    """
    proj = Path(project).resolve()
    tmp = Path(session_tmp).resolve()
    read_roots = [proj, tmp, _runtime_root()]
    read_roots += _base_install_roots()
    read_roots += _own_asset_roots()
    # 凍結配布では配布バイナリ自身が entrypoint なので、その置き場を宣言する（#1620）。非凍結では空。
    read_roots += confinement.frozen_entrypoint_roots()
    # 檻へ注入する物（``~/.doggies/injections/{dog}/``）は、使う verb が自分の犬の分を ``tool_roots`` で
    # 申告する（#2502）。ここで置き場全体を開けると、他の犬の注入物まで読める。
    read_roots += _existing_tool_roots(tool_roots)
    # 利用者が承認した bind（#2442）は project と同じく rw。
    binds = tuple(Path(r).resolve() for r in bind_roots if Path(r).is_dir())
    read_roots += list(binds)
    return confinement.ConfinementPlan(
        project=proj,
        read_roots=tuple(read_roots),
        write_roots=(proj, tmp, *binds),
        settings_scrubbed=True,
        # env の allowlist から宣言を導出する。
        grants_egress_credential=confinement.grants_egress_credential(),
    )


def _extended_path(path: Path) -> str:
    """子に見せるパスを変えず、Windows のファイル操作だけ長いパスに対応する。"""
    if sys.platform != "win32":
        return str(path)
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def _remove_session_tmp(path: Path) -> None:
    """長いパスを含む単発セッションを削除し、失敗はログへ残す。"""
    try:
        shutil.rmtree(_extended_path(path))
    except FileNotFoundError:
        pass
    except OSError:
        log.exception("Failed to remove Windows session temporary directory")


def _create_junction(target: Path, link: str) -> None:
    """``link`` に ``target`` への Junction を作る。管理者権限も Developer Mode も要らない（#382）。"""
    if sys.platform != "win32":
        raise OSError("Junction は Windows だけで作れる")
    import _winapi

    # 長いパス形式（\\?\）は link 側だけに使う。target に使うと読めない Junction になる（#382 実測）。
    _winapi.CreateJunction(str(target), link)


def _placed_by_doggies(entry: os.DirEntry, host_names: list[str]) -> bool:
    """会話側 skills の entry が Doggies の置いた物か。Junction と、host と同名のコピー（``.`` 始まりは除く）。"""
    if entry.is_junction():
        return True
    return not entry.name.startswith(".") and entry.name in host_names and entry.is_dir(follow_symlinks=False)


def _bridge_child_skills(
    config_home: Path, backend_name: str = "claude", *, home: Path | None = None
) -> dict[str, list[str]]:
    """host の user scope skills を、Skill ごとの Junction で子の config home へ届ける（#382）。

    会話ごとに実体をコピーしない。Skill は host の現行版を読む。``.`` で始まる entry（manifest・
    trash・Provider の生成物）は Skill ではないので渡さない。ルートは子の実ディレクトリのままにし、
    Provider が子側に書く物（Codex の ``.system`` 等）が host に届かないようにする。
    Junction を作れない Skill だけコピーする。前のターンがコピーした同名の Skill は Junction へ
    置き換え、host から消えた Skill の Junction は外す。それ以外の entry には触らない。

    Codex には何も届けない。Codex は ``CODEX_HOME`` とは別に host の ``~/.agents/skills`` を
    自分で探す（Windows 実測。``USERPROFILE`` を差し替えても実ユーザーの領域を読む）ので、
    会話側に置くと同名が二重に並ぶ。前の版が置いた物（Junction と、host と同名のコピー）だけを外す。
    返り値は RunLog の ``child_skills_bridged`` に載せる Skill 名の内訳。
    """
    source = confinement.user_skills_dir(backend_name, home=home)
    linked: list[str] = []
    copied: list[str] = []
    unlinked: list[str] = []
    if not source.is_dir():
        return {"junction": linked, "copied": copied, "unlinked": unlinked}
    host_names = sorted(e.name for e in os.scandir(source) if e.is_dir() and not e.name.startswith("."))
    names = [] if backend_name == "codex" else host_names
    destination = _extended_path(config_home / "skills")
    try:
        os.makedirs(destination, exist_ok=True)
        with os.scandir(destination) as entries:
            stale = [entry for entry in entries if entry.name not in names and _placed_by_doggies(entry, host_names)]
        for entry in stale:
            if entry.is_junction():
                os.rmdir(entry.path)  # Junction だけを外す。host の実体には触れない
            else:
                shutil.rmtree(entry.path)  # 前の版が Codex の会話へ置いたコピー（会話内の物）
            unlinked.append(entry.name)
        for name in names:
            link = os.path.join(destination, name)
            if os.path.isjunction(link):
                linked.append(name)
                continue
            if os.path.lexists(link):
                shutil.rmtree(link)  # 前のターンのコピー（会話内の物）
            try:
                _create_junction(source / name, link)
                linked.append(name)
            except OSError as exc:
                log.warning("Skill の Junction を作れないためコピーします: %s (%s)", name, exc)
                shutil.copytree(_extended_path(source / name), link)
                copied.append(name)
    except (OSError, shutil.Error):
        log.exception("Failed to bridge user skills while preparing Windows session")
        raise
    return {"junction": linked, "copied": copied, "unlinked": unlinked}


def _child_env(session_tmp: Path, backend_name: str = "claude") -> dict[str, str]:
    """子 LLM CLI の env を allowlist と config-home リダイレクトで構築する。

    config home と TEMP/TMP を session_tmp 配下へ向ける（Claude の skills は _prepare が Junction で届ける）。
    Codex の通常ログインは _prepare が認証 relay で配送する。
    Windows の system/profile 変数は CLI 互換のため引き継ぐ。
    """
    if backend_name == "codex":
        config_dir = session_tmp / "doggies-codex-home"
        overrides = {"CODEX_HOME": str(config_dir)}
    else:  # claude（既定）: 未知の backend もここに落ちる
        config_dir = session_tmp / "doggies-claude-home"
        overrides = {"CLAUDE_CONFIG_DIR": str(config_dir)}
    config_dir.mkdir(parents=True, exist_ok=True)
    # 子の一時領域（Bash tool の作業領域含む）も session_tmp 配下へ向ける（#1552 / #1674）。
    overrides["TEMP"] = str(session_tmp)
    overrides["TMP"] = str(session_tmp)
    # Skill は host の実体を Junction で読むので、同梱スクリプトの import が host 側に
    # __pycache__ を作らないようにする（#382）。
    overrides["PYTHONDONTWRITEBYTECODE"] = "1"
    # Windows の system 環境変数を host から補う。カスタム env ブロックに SystemRoot が無いと
    # CreateProcess が 203（ERROR_ENVVAR_NOT_FOUND）で落ち、DLL ローダも動かない（実機 #1768）。
    # enforcement 固有の性質なので cross-platform の PASSTHROUGH_ENV でなくここで補う（ADR 軸B）。
    # user プロファイル変数も CLI 互換のため引き継ぐ。OS 隔離の保証ではない。
    for name in (*_WINDOWS_SYSTEM_ENV, *_WINDOWS_PROFILE_ENV):
        value = os.environ.get(name)
        if value is not None:
            overrides.setdefault(name, value)
    return confinement.child_env(overrides, backend_name)


def _translate_argv(argv: list[str], project: Path) -> list[str]:
    """PROJECT_PLACEHOLDER を実 project パスへ置換する。"""
    return [str(project) if a == confinement.PROJECT_PLACEHOLDER else a for a in argv]


def _doggies_entrypoint() -> tuple[list[str], str]:
    """自分の実行環境を優先して子の実行コマンドを選ぶ（#3244）。

    凍結バイナリ、同じ runtime の doggies.exe、PATH、module の順に解決する。
    """
    if (frozen := confinement.frozen_dog_entrypoint()) is not None:
        return frozen, "frozen"
    local = Path(sys.executable).with_name("doggies.exe")
    if local.is_file():
        return [str(local)], "runtime"
    found = shutil.which("doggies")
    if found:
        return [found], "path"
    return [sys.executable, "-m", "doggies"], "module"


def _warn_foreign_entrypoint(entrypoint: list[str], source: str) -> None:
    """自分の実行環境の外（PATH）の doggies を子に使うときは、host の stderr に残す（#3244）。

    RunLog の ``confined_entrypoint`` は子が書き写すので、書き写しを持たない古い版の子でも分かるように。
    """
    if source == "path":
        log.warning(
            "confined の子を自分の実行環境の外の doggies で起動します（版が違いうる）: %s（実行環境: %s）",
            entrypoint[0],
            sys.prefix,
        )


def run(
    argv: list[str],
    *,
    project_dir: str | Path,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    conversation_id: str | None = None,
    **kwargs: object,
) -> int:
    """dog を**通常の（sandbox なしの）子プロセス**として起動し exit code を返す（one-shot）。

    OS レベルの sandbox は使わない。gate の実体は
    子の env に焼く ``TOOL_GATE_ROOTS_ENV``（S3 の backend hook が読む）であり、本関数はその
    plan の計算・env の組み立て・子プロセスの spawn だけを担う。

    ``conversation_id`` を渡すと**会話に紐づく安定 session tmp**（``_conversation_session_tmp``）を
    使い、LLM CLI の resume 状態がターンをまたいで残る（husky chat 等の多ターン会話の ``--resume``
    が成立する。#1662。bwrap と同型）。省略時は run ごとに ``mkdtemp`` で作って捨てる。``**kwargs`` は
    ``hydrate_globs`` / ``image`` 等、本 enforcement が使わない pass-through 引数を吸収する
    （``confinement.run_confined`` の契約）。
    """
    del kwargs
    project = Path(project_dir).resolve()
    # 会話継続（#1662）: 安定 dir は次ターンのために消さない。単発は per-run で作って捨てる。
    if conversation_id:
        session_tmp = _conversation_session_tmp(conversation_id)
        ephemeral = False
    else:
        session_tmp = Path(tempfile.mkdtemp(prefix="doggies-toolgate-"))
        ephemeral = True
    relay = None
    try:
        session = open_session(project, session_tmp)
        cmd, env, relay = _prepare(
            argv, project, session_tmp, session, backend_name=backend_name, tool_roots=tool_roots
        )
        log.info("windows-tool-gate: launching unsandboxed confined process for project=%s", project)
        # stderr は tee して親の RunLog に残す（#2078）。stdout は --json wire なので触らない。
        return child_stderr.run_with_stderr_tee(cmd, cwd=project, env=env)
    finally:
        if relay is not None:
            relay.close()
        close_session(project, session_tmp)
        # 安定 dir（会話継続）は次ターンのため残す。単発 dir だけ #1552 の寿命規律で捨てる。
        if ephemeral:
            _remove_session_tmp(session_tmp)


def _prepare(
    argv: list[str],
    project: Path,
    session_tmp: Path,
    session: dict[str, str],
    *,
    backend_name: str,
    tool_roots: tuple[Path, ...],
) -> tuple[list[str], dict[str, str], auth_relay.CredentialRelay | None]:
    """子プロセスの (cmd, env, relay) を組む。``run``（one-shot）と ``launch``（persistent）で共有する。
    ``session`` は ``open_session`` が返した、子の RunLog の置き場と回収の記録。

    共通の _child_env を使う（config-home リダイレクト・TEMP/TMP・Windows system/profile env の
    補完・PASSTHROUGH_ENV allowlist・IN_CONTAINER_ENV sentinel）。ここで足すのは skills の
    Junction 橋渡し（Claude だけ）と、host の skills の読み取り許可を含む roots の直列化。
    ここを 1 箇所にするのは、canary（launch layer）の観測が run 経路で行われるため — 構築が
    分裂すると「run は検査済みなのに launch は別物」という穴が開く。

    Codex の通常ログインの配送（#2831）もここで始める。呼び出し側は子の終了時に relay を閉じる。
    """
    gate_plan = plan(project=project, session_tmp=session_tmp, tool_roots=tool_roots)
    translated = _translate_argv(argv, project)
    entrypoint, source = _doggies_entrypoint()
    _warn_foreign_entrypoint(entrypoint, source)
    env = _child_env(session_tmp, backend_name)
    config_home = Path(env["CODEX_HOME" if backend_name == "codex" else "CLAUDE_CONFIG_DIR"])
    skills = _bridge_child_skills(config_home, backend_name)
    # 子をどの実行ファイルで起動したか（#3244）と、skills をどう届けたか（#382）。
    # host に RunLog が無ければ子の RunLog が書き写す（#3144）。
    env |= session
    env |= merge_handoffs(
        session,
        record_or_handoff("confined_entrypoint", enforcement=ENFORCEMENT_NAME, source=source, path=entrypoint[0]),
        record_or_handoff("child_skills_bridged", backend=backend_name, **skills),
    )
    # hook は Junction を実体へ解決して判定するので、host の skills を読み取りだけ許す（#382）。
    # 書き込みは許さない。読める範囲はコピーしていたときに子へ見せていた範囲と同じ。
    skills_root = confinement.user_skills_dir(backend_name)
    read_roots = (*gate_plan.read_roots, skills_root) if skills_root.is_dir() else gate_plan.read_roots
    env[confinement.TOOL_GATE_ROOTS_ENV] = confinement.serialize_tool_gate_roots(read_roots, gate_plan.write_roots)
    # Windows の Claude は env で渡す（通常ログインの配送は #2827 で決める）ので、配るのは Codex だけ（#2831）
    relay = confinement.start_auth_relay(env, backend_name, backends=("codex",))
    return [*entrypoint, *translated], env, relay


class ToolGateWorker:
    """windows-tool-gate の persistent worker ハンドル（``ConfinedWorker`` Protocol 準拠。#1909 G1）。

    停止規律が bwrap/seatbelt（signal 直送）と違う: Windows の ``terminate()`` は
    TerminateProcess（即死・graceful 経路なし）なので、``astop`` は worker が enforcement
    非依存で polling している stop センチネル（``session_dir/listen-worker.stop``、
    ``listen_ipc.watch_stop_sentinel``）を touch する。worker はそれを検知して会議を畳み、
    自然終了する。``kill`` が TerminateProcess の escape hatch（2 回目の停止要求）。
    退役した専用ユーザー方式（windows.py。〜#1767 S5b）の ``WindowsWorker`` と同じ停止設計。
    """

    def __init__(
        self,
        *,
        name: str,
        proc: "asyncio.subprocess.Process",
        project: Path,
        session_tmp: Path,
        session_dir: Path | None,
        relay: auth_relay.CredentialRelay | None = None,
    ) -> None:
        self._name = name
        self._project = project
        self._proc = proc
        self._session_tmp = session_tmp
        self._session_dir = session_dir
        self._relay = relay

    @property
    def name(self) -> str:
        return self._name

    async def astop(self) -> None:
        """graceful 停止を要求する（センチネル touch。session_dir 不明時のみ terminate へ降格）。"""
        if self._session_dir is not None:
            with contextlib.suppress(OSError):
                (self._session_dir / confinement.STOP_SENTINEL_FILENAME).touch()
                return
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    async def kill(self) -> None:
        """即時停止（TerminateProcess）。graceful を待てない 2 回目のシグナル用。"""
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    async def wait(self) -> int:
        """worker の exit を待ち、exit code を返す。認証の見張りと session tmp は exit 後に必ず畳む。"""
        try:
            return await self._proc.wait()
        finally:
            if self._relay is not None:
                await asyncio.to_thread(self._relay.close)
                self._relay = None
            await asyncio.to_thread(close_session, self._project, self._session_tmp)
            _remove_session_tmp(self._session_tmp)


async def launch(
    argv: list[str],
    *,
    project_dir: str | Path,
    name: str,
    session_dir: str | Path | None = None,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    **_kwargs: object,
) -> ToolGateWorker:
    """persistent worker（listen の advice / pre-meeting）を detached 起動する（#1909 G1）。

    ``run`` と同じ ``_prepare``（plan・argv 置換・env 構築）を使い、同期 ``subprocess.run`` の
    代わりに asyncio の detached subprocess として起動する（worker は listen セッションの全寿命を
    生きる）。bwrap の ``launch_bwrap`` と同型で、違いは停止規律（signal でなくセンチネル。
    ``ToolGateWorker`` の docstring 参照）だけ。

    ``session_dir`` は listen broker が ``session_ts`` から計算済みの値を渡す（graceful stop の
    センチネル置き場）。``**_kwargs``（``hydrate_globs``/``image``）は中立契約の pass-through
    受け皿で、本 enforcement は消費しない。
    """
    project = Path(project_dir).resolve()
    session_tmp = Path(tempfile.mkdtemp(prefix="doggies-toolgate-"))
    relay = None
    try:
        session = await asyncio.to_thread(open_session, project, session_tmp)
        cmd, env, relay = _prepare(
            argv, project, session_tmp, session, backend_name=backend_name, tool_roots=tool_roots
        )
        log.info("windows-tool-gate: launching persistent worker for project=%s", project)
        # NOTE: stderr は継承のまま。#2078（confined 子の stderr を親の RunLog へ tee）は
        # one-shot ``run`` のみが対象で、launch は意思決定 #4 で別 Issue へ送っている
        # （worker の寿命と RunLog の寿命が一致しない）。同じ穴がここに残っている。
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(project), env=env)
    except BaseException:
        if relay is not None:
            await asyncio.to_thread(relay.close)
        await asyncio.to_thread(close_session, project, session_tmp)
        _remove_session_tmp(session_tmp)
        raise
    return ToolGateWorker(
        name=name,
        proc=proc,
        project=project,
        session_tmp=session_tmp,
        session_dir=Path(session_dir) if session_dir is not None else None,
        relay=relay,
    )


def enforcement() -> confinement.Enforcement:
    """seam registry へ登録する windows-tool-gate Enforcement。

    ``launch``（persistent worker/listen）は #1909 G1 で実装した（``run`` と同じ ``_prepare`` を
    共有し、停止はセンチネル経由。``ToolGateWorker`` 参照）。``child_owns_user_scope`` は
    ``False``: 子は ``_child_env`` の config-home
    リダイレクトを共有するので、host のユーザープロファイルへは書かない（skills は Skill ごとの
    Junction で読み取りとして橋渡しされる）。``isolation_class="tool-layer"`` が本 enforcement の核心の宣言 —
    ``"os-kernel"``（既定）ではなく、tool 層（S3 の backend hook）だけが直接ファイルツールを
    gate する弱い分離であることを表す。
    """
    return confinement.Enforcement(
        name=ENFORCEMENT_NAME,
        run=run,
        launch=launch,
        plan=plan,
        child_owns_user_scope=False,
        isolation_class="tool-layer",
        session_tmp=_conversation_session_tmp,
    )


# self-registration（#958 パターン）: confinement/__init__.py はこのモジュールを bare import するだけで、
# 実際の登録はここが担う。register_enforcement/Enforcement は confinement/__init__.py の早い段階で
# 定義済みのため、どちらが import の起点でも安全に解決できる。
confinement.register_enforcement(enforcement())
