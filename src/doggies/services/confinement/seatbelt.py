"""macOS Seatbelt enforcement（#940 / epic #935 S2、#1544 で deny-default へ反転）。

dog プロセスを ``sandbox-exec`` の生成 profile 配下で走らせ、#869 の兄弟クライアント漏洩を
kernel 権限で塞ぐ。ADR ``20260702`` §macOS profile posture（2026-08-04 再改訂）に従う:

- **read = deny-default + 列挙した readable root のみ**: ``project`` / ``skills`` /
  ``runtime``（venv・interpreter）/ ``session_tmp`` / **doggies 自身の資産**
  （``src/`` と ``core/``。import root と persona・schema。``assets.own_asset_roots`` が唯一の
  宣言で、bwrap も同じ関数を通る。#1621）。**列挙し忘れたものは読めない**（列挙漏れが
  fail-open だった denylist 方式の逆）。

  **「4 つ」と数えないこと。** epic #935 の不変則は 4 要素で書かれているが、**実装が必要と
  する root はそれと一致しない**（2026-08-04 の本番障害。経緯の正本は
  ``assets.own_asset_roots`` の docstring）。
- **write = project + session tmp のみ**。session tmp は **run ごとに作って run 終了時に破棄する**
  （``_new_session_tmp``。#1552）。複数ターンの会話の session tmp だけは会話ごとに
  ``~/.doggies/conversations`` 配下へ置いて残す（``_conversation_session_tmp``。#1662 / #2610）。
- profile は手書きせず本モジュールが設定源（project / home）から生成する。
- fail-closed: ``sandbox-exec`` 不在・非 macOS では実行しない（unsandboxed に落とさない）。

#940 spike の「pure deny-default は実用不可」という結論は、正確には **「最小限の allow-set を
備えない*素朴な* ``(deny default)`` は起動できない」** だった（素朴な形が dyld init 中に abort
すること自体は現行 OS でも再現する）。前者への一般化が誤りで、本モジュールは 3 か月以上
``(allow default)`` + 明示 denylist で動き、#1534 の祖先漏洩を生んだ。訂正の全文・何を取り違えて
いたか・2026-08-04 の実測（debug log の新旧比較、Mach/XPC 経由の confused deputy が閉じたこと）は
**ADR ``20260702`` §macOS profile posture（2026-08-04 再改訂）が正本**。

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
import sys
import tempfile
from pathlib import Path

import click

from doggies import paths
from doggies.services import confinement
from doggies.services.ca_bundle import ca_bundle_env
from doggies.services.confinement import _seatbelt_base_policy as base_policy
from doggies.services.confinement import child_stderr
from doggies.services.llm import auth_relay, claude_credentials
from doggies.services.runlog_recovery import close_session, open_session

log = logging.getLogger(__name__)

ENFORCEMENT_NAME = "seatbelt"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# 資格情報ディレクトリ（home 相対）。deny-default（#1544）では既定で読めないが、profile 末尾の
# backstop deny として重ねている（位置と根拠は ``build_profile`` のコメント）。
_CREDENTIAL_DIRS: tuple[str, ...] = (".ssh", ".aws", ".gnupg", ".config/gcloud", ".kube", ".docker")

# confined LLM CLI の設定ホームを向けるディレクトリ名（session_tmp 配下）。#987（claude）/ #989（codex）。
CLAUDE_CONFIG_DIRNAME = "doggies-claude-home"
CODEX_CONFIG_DIRNAME = "doggies-codex-home"

# run ごとの session tmp を束ねる固定名の親ディレクトリ（``{TMPDIR}/doggies-sessions``）。#1552。
SESSIONS_DIRNAME = "doggies-sessions"

# codex が起動時に読む read-only な user config。実 ~/.codex から redirect 先へ seed する。
# state（SQLite / sessions / cache）は codex が新規作成し、認証は配送の骨格が配る。#989 / #2876。
_CODEX_SEED_FILE = "config.toml"


def _sbpl_string(path: Path) -> str:
    """SBPL の文字列リテラルへ安全に変換する。"""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def credential_dirs(home: Path | None = None) -> list[Path]:
    """deny 対象の資格情報 dir（存在有無に依らず path を返す。profile は存在しない path も deny してよい）。"""
    base = home or Path.home()
    return [(base / d) for d in _CREDENTIAL_DIRS]


def _runtime_root() -> Path:
    """doggies 自身のランタイム（venv）。LLM CLI もこの中にいる。

    ``claude_agent_sdk`` / ``openai_codex`` は CLI バイナリを wheel に同梱し
    （``claude_agent_sdk/_bundled/claude`` 等）、``_find_cli()`` は **bundled → PATH** の順で
    解決する。したがって実運用で exec される LLM CLI はここに収まる（ADR ``20260702``
    §claude CLI 配布との独立性の「接点は 1 つだけ: sandbox allowlist に doggies venv
    （``_bundled/`` 含む）の read+exec を含めること」がこれ）。
    """
    return Path(sys.prefix).resolve()


def _interpreter_roots() -> list[Path]:
    """venv の interpreter が連鎖の途中で通る綴りすべての install root（#1609 で複数化）。

    導出は ``confinement.interpreter_roots`` が正本（3 enforcement 共有）。**単一の
    ``.resolve()`` では uv の別名ディレクトリを落とし、exec が EPERM になる**（#1609 実測）。

    **凍結配布では空を返す**（#1620）。凍結の ``sys.executable`` は venv の ``bin/python`` では
    なく配布バイナリそのものなので、``parent.parent`` は「バイナリを置いたディレクトリの**親**」
    という無意味な path になる。実測（2026-08-05）では ``/Applications/doggies-desktop.app/
    Contents`` 相当が read 許可になっていた。凍結時に必要なのはバイナリ 1 つが居るディレクトリ
    だけで、それは ``read_roots`` が ``frozen_entrypoint_roots`` から明示的に grant する。
    """
    if getattr(sys, "frozen", False):
        return []
    return confinement.interpreter_roots(runtime_root=_runtime_root())


def read_roots(
    project: Path,
    session_tmp: Path,
    *,
    home: Path | None = None,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
) -> list[Path]:
    """confined プロセスが read してよい root **のみ**（deny-default の allowlist。#1544）。

    epic #935 の不変則 ``project(rw) + skills(ro) + runtime(ro+exec) + セッション tmp(rw)`` を
    出発点に、**doggies 自身が起動時に読む資産**（``core/``）を加えたもの。これ以外は
    ``(deny default)`` が既定で拒否する。

    **不変則の 4 要素を「そのまま列挙すればよい」と読まないこと。** 不変則は「何を守るか」の
    宣言で、ここが答えるのは「何を grant するか」であり、両者は一致しない（経緯は
    ``assets.own_asset_roots`` の docstring）。**新しい root を足すときは、不変則の側ではなく
    「confined 子が実際に読むもの」から出発すること。**

    **``build_profile``（実装）と ``confinement_plan``（宣言）が同じこの関数を通る。** 別々に
    導出すると宣言と実装がずれ、plan は「読めない」と言っているのに profile では読める（あるいは
    その逆）という、#1543 の canary が最も検知しにくい形の乖離が生まれる（bwrap が #1518 AC-10 で
    確立した流儀に揃えている）。

    doggies 自身の資産（``src/`` / ``core/``）は ``assets.own_asset_roots`` が唯一の宣言で、
    bwrap も**同じ関数**を通る（#1621）。実在しないものを落とさないのは、SBPL が存在しない
    path の allow を書いても害が無いためである（bwrap 側は落とす。理由はそちらの
    ``_own_asset_roots``）。

    ``tool_roots`` は verb が申告した managed tool root（#1733。意味は
    ``confinement.run_confined`` が正本）。**必ず ``resolve()`` する** — 未解決のまま allow を
    書くとカーネルが照合しない綴りを名指しすることになる（``confinement.user_skills_dir`` の
    docstring と同じ罠）。write 側（``build_profile`` の ``file-write*`` 行 /
    ``confinement_plan`` の ``write_roots``）には**入れない**。
    """
    # 関数ローカル import の理由は ``confinement.user_skills_dir`` のコメントを参照。
    from doggies.assets import own_asset_roots

    roots = [
        project.resolve(),
        session_tmp.resolve(),
        confinement.user_skills_dir(backend_name, home=home),
        # 檻へ注入する物（``~/.doggies/injections/{dog}/``）はここで開けない。使う verb が自分の犬の分だけを
        # ``tool_roots`` で申告する（#2502。husky chat の ``chat_tool_roots``）。plugin の本体
        # ``~/.doggies/plugins`` も ``~/.claude/plugins`` も grant しない。
        _runtime_root(),
    ]
    roots += _interpreter_roots()
    roots += own_asset_roots(runtime_root=_runtime_root())
    roots += confinement.frozen_entrypoint_roots()
    roots += [root.resolve() for root in tool_roots]
    return list(dict.fromkeys(roots))  # 順序保持で dedupe


def _sessions_root() -> Path:
    """run ごとの session tmp を束ねる固定名の親（``{TMPDIR}/doggies-sessions``）。#1552。

    #1552 がこの中間ディレクトリを置いた当初の理由は「profile が **自分以外の run の**
    session tmp だけを名指しで deny できるようにするため」だったが、**その deny は #1544 の
    deny-default 化で不要になり削除した**（grant しなければ読めないので、名指しの deny は
    冗長）。現在この 1 段が担うのは「run ごとの一時領域が TMPDIR 直下に散らばらず、実体を
    1 か所で観測・掃除できる」ことだけである。
    """
    return Path(tempfile.gettempdir()).resolve() / SESSIONS_DIRNAME


def _new_session_tmp() -> Path:
    """この run 専用の session tmp を作る（呼び出し側が run 終了時に必ず削除する）。#1552。

    #1552 以前はここが ``tempfile.gettempdir()`` そのもの（= TMPDIR 全体）で、その直下の**固定名**
    ディレクトリへ LLM CLI の config home（``.credentials.json`` を含む）を作っていた。結果として
    全 run・全クライアントが単一の state・キャッシュ・資格情報を共有しており、epic #935 の不変則が
    言う「セッション tmp」（= 1 実行 = 1 confined 環境）が成立していなかった。
    """
    root = _sessions_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        # 共有 TMPDIR（``/tmp`` 等）で他者が同名を symlink へすり替えている。資格情報を seed する
        # 場所なので unsandboxed に落とさず fail-closed で止める（このモジュールの既定姿勢）。
        raise click.ClickException(f"{root} が symlink です。TMPDIR の状態を確認してください。")
    return Path(tempfile.mkdtemp(prefix="run-", dir=root))  # root は解決済みなので再 resolve 不要


def build_profile(
    *,
    project: str | Path,
    session_tmp: str | Path,
    home: Path | None = None,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> str:
    """設定源から SBPL profile 文字列を生成する（deny-default read / write=project+session tmp+bind）。

    ``bind_roots`` は利用者が承認した project 外の rw root（#2442。意味は ``confinement.run_confined``
    が正本）。**空なら 1 行も増えない**。あれば :func:`bind_grant_lines` が writable root の後・
    project の hardlink deny の前に載る（資格情報の backstop より前なので、backstop は最後のまま最強）。

    SBPL は **最終マッチ勝ち**なので、並び順そのものが仕様である（各段の理由は以下のコード
    コメント。ここでは順序だけ示す）: ``(version 1)`` → vendored base policy + platform defaults
    （upstream 逐語）→ network → readable root と traversal → writable root → 資格情報の
    backstop deny。

    **``(deny file-write*)`` は書かない。** deny-default では write も既定拒否なので不要であり、
    かつ base policy が ``/dev/null`` / ``/dev/tty`` / ``/dev/ttys*`` に必要な write を allow して
    いるので、その後ろに blanket deny を置くと全部殺してしまう。
    """
    proj = Path(project).resolve()
    tmp = Path(session_tmp).resolve()

    lines = ["(version 1)", base_policy.BASE_POLICY, base_policy.PLATFORM_DEFAULTS]

    # network: ``(deny default)`` は file だけでなく network も閉じるため、開け直さないと LLM API へ
    # 到達できない（実測: DNS が gaierror、``(allow network*)`` で TLS 確立）。
    # **これは「network を開けた」行ではなく、``(allow default)`` 時代と同じ network 姿勢を維持する
    # ための等価行である。** deny-default 化によって network 隔離が得られたと読んではならない。
    # network を絞るのは #1598 の領分で、``os.environ`` 丸ごと継承（egress 資格情報が子へ渡る）と
    # 併せて扱う。
    lines.append("(allow network*)")

    # read: epic #935 の 4 root だけを grant する。列挙し忘れたものは (deny default) が拒否する。
    # verb が申告した managed tool root（#1733）もここに含まれ、同じ 3 行で read + exec
    # （``file-map-executable``）+ traversal を得る。write 行は下（proj / tmp 固定）なので、
    # tool root へ write が漏れることは構造的に無い。
    for root in read_roots(proj, tmp, home=home, backend_name=backend_name, tool_roots=tool_roots):
        lines.append(f"(allow file-read* file-test-existence (subpath {_sbpl_string(root)}))")
        lines.append(f"(allow file-map-executable (subpath {_sbpl_string(root)}))")  # venv の .so を dlopen
        # 各 root へ至る traversal（stat/fstat）を通す。塞ぐと confined プロセスは起動時に
        # EPERM crash / initialize timeout で必ず落ちる（#985）。
        #
        # ここが ``subpath`` **ではなく** ``path-ancestors`` なのが #1544 の効きどころ: 旧 profile は
        # 祖先ツリー**全体**へ ``file-read-metadata`` を配っており、兄弟クライアントのファイル名と
        # サイズが stat で見えていた。``path-ancestors`` は祖先の**鎖**（``/`` → … → root）だけを
        # 許すので、#985 を満たしたまま兄弟には metadata すら渡らない。
        lines.append(f"(allow file-read-metadata file-test-existence (path-ancestors {_sbpl_string(root)}))")

    # write: project / この run の session tmp / device のみ。
    # 注意: session tmp は「呼び出し側が渡す具体的な TMPDIR subpath」に絞る。``/private/var/folders``
    # 全体を許すと、そこに同居する別ツリー（tenant tree 等）まで書けてしまう（#940 実測で判明）。
    lines.append(f'(allow file-write* (subpath {_sbpl_string(proj)}) (subpath {_sbpl_string(tmp)}) (subpath "/dev"))')

    # 利用者が承認した bind（#2442）。host が ``bind_consent`` で判定した正準パスだけが届く。
    for bind_root in bind_roots:
        lines.extend(bind_grant_lines(bind_root))

    # hardlink 経由の脱出を塞ぐ（#1597）。project 内の path でも、**複数の名前を持つ inode**
    # （``st_nlink > 1``）なら他テナントの実体を指しうるので read も write も拒否する。
    #
    # SBPL は path ベースなので、``{project}/hard.md`` が兄弟クライアントの inode を指していても
    # 上の ``(allow … (subpath {project}))`` が通してしまう。symlink は sandbox が解決先で判定する
    # ので #869 のとおり拒否されるが、hardlink には「解決先」が無く両 path が対等に inode を指す。
    #
    # **``require-all`` で project subpath に限定するのが必須**（2026-08-05 実測）。素朴に
    # ``(deny file-read* (file-attribute has-multiple-names))`` と書くと **system バイナリを巻き込む**:
    # ``/usr/bin`` の 343/884・``/bin`` の 6/37・``/usr/lib`` の 15/498 が ``st_nlink > 1`` で、
    # ``/usr/bin/stat``（nlink=2）が読めなくなり canary の probe 自身が壊れる。granted root 側
    # （``.venv`` / ``core/`` / ``src/`` / skills / uv python store）は macOS では全て nlink=1 だった
    # （APFS では uv が ``clonefile`` を使うため hardlink にならない）。
    #
    # ``has-multiple-names`` は dyld shared cache から抽出した述語で、Apple 自身が
    # ``/System/Library/Sandbox/Profiles/com.apple.SubmitDiagInfo.sb:71`` で使っている。
    #
    # bwrap には同等の述語が無いため、Linux は起動前スキャン + ``--ro-bind /dev/null`` で潰す
    # （``bwrap._hardlink_mask_args``）。**macOS 側に走査を持たないのは意図的**で、SBPL は動的評価
    # なので TOCTOU が無く、走査コストもゼロで済む（#1597 意思決定 3）。
    lines.append(
        f"(deny file-read* file-write* "
        f"(require-all (subpath {_sbpl_string(proj)}) (file-attribute has-multiple-names)))"
    )

    # 凍結配布（PyInstaller onefile）の bootloader は展開の排他制御に **SysV セマフォ**を使う（#1620）。
    # deny-default はこれも拒否するので、開けないと子は起動前に落ちる:
    #
    #     [PYI-47452:ERROR] Failed to initialize sync semaphore!
    #     semctl: Operation not permitted
    #
    # **非凍結では開けない**（必要なのは bootloader だけで、開発経路の姿勢を変える理由が無い）。
    # 不変則への影響が無いことは実測で確認した（2026-08-05）: 開けた状態でも兄弟クライアントの
    # read は拒否されたままである。セマフォは IPC primitive であって FS への到達手段ではない。
    #
    # ``_MEIPASS2`` を渡して親の展開を再利用させる案は**効かなかった**（実測。この版の bootloader は
    # onefile で無条件にセマフォを取る）。展開先自体は ``_confined_env`` の ``TMPDIR`` redirect
    # （#1552）で session tmp に落ちるので、write 側は既に解決している。
    #
    # **#1657（onefile → onedir）でこの許可は不要になった可能性が高いが、まだ外していない。**
    # onedir の bootloader は実行時展開をしないので排他制御も要らない見込みだが、**未実測**であり、
    # gate 条件（凍結なら開ける）を変えるには「開けなくても起動する」ことを実機で確認する必要が
    # ある。#1657 のスコープ外として据え置き、マージ後に別 Issue で棚卸しする。
    # stellar:debt(scope) onedir 化で不要になった見込みの carve-out。
    # upgrade: 凍結ビルドで本行を落として confined run が起動することを実測し、条件ごと削除する。
    if confinement.frozen_dog_entrypoint() is not None:
        lines.append("(allow ipc-sysv-sem)")

    # 資格情報 dir の backstop（**profile の最後 = 最強**）。deny-default なので構造的には不要だが、
    # readable root のうち ``skills`` と ``runtime`` は **``$HOME`` 配下に住む**（``~/.claude/skills`` /
    # ``~/.local/share/uv/python`` 等）。将来これらの導出がうっかり広がると ``~/.ssh`` を巻き込む。
    #
    # **この行は不変則の主たる守り手ではない。** 守っているのは canary の検証項目 #9（資格情報 dir が
    # 読めない）で、それは plan レイヤ = ``read_roots`` だけを見るので、この SBPL の deny には
    # 気づかない。つまり root を広げれば canary は赤くなり、そのうえで実行時はここが押さえる、という
    # 二重化である。**root を足すときに「backstop があるから安全」と読んで canary を無視しないこと。**
    for cred in credential_dirs(home):
        lines.append(f"(deny file-read* (subpath {_sbpl_string(cred.resolve())}))")
    return "\n".join(lines) + "\n"


def bind_grant_lines(root: Path) -> list[str]:
    """承認した bind（#2442）を project と同じ形の rw root として開ける SBPL。

    **並びが仕様**（最終マッチ勝ち）: allow（read / write / 存在確認）→ 祖先の鎖の metadata → hardlink の deny。
    名前の denylist（``.env`` 等）は**置かない**（#2442 意思決定 1。列挙は完全にならない。承認画面が
    「配下の秘密も含めて rw」と明記する）。hardlink の deny は project に張る #1597 と同じ形で、**この bind の
    allow より後**に置く（project 用の 1 行は project にしか効かない）。``.git`` は作業ツリーの外（#2421
    意思決定 16）なので、spike（PR #2424）にあった ``.git/config`` / ``.git/hooks`` の行も無い。
    """
    r = _sbpl_string(root.resolve())
    return [
        f"(allow file-read* file-write* file-test-existence (subpath {r}))",
        f"(allow file-map-executable (subpath {r}))",
        f"(allow file-read-metadata file-test-existence (path-ancestors {r}))",
        f"(deny file-read* file-write* (require-all (subpath {r}) (file-attribute has-multiple-names)))",
    ]


def confinement_plan(
    *,
    project: str | Path,
    session_tmp: str | Path,
    backend_name: str = "claude",
    home: Path | None = None,
    tool_roots: tuple[Path, ...] = (),
    bind_roots: tuple[Path, ...] = (),
) -> confinement.ConfinementPlan:
    """seatbelt の ``ConfinementPlan``（**allowlist** read モデル）。契約スイートが検証する。

    #1544 で ``"denylist"`` から反転した。``read_roots`` は ``build_profile`` と**同じ**
    ``read_roots()`` から取るので、宣言（plan）と実装（profile）がずれない。``grants_egress_credential``
    も同様に allowlist から導出する（``confinement.grants_egress_credential()``。#1598）。

    ``session_tmp`` は必須引数（#1653）。省略を許すと ``{TMPDIR}`` 全体が read root に入り、
    他 run の session tmp（``{TMPDIR}/doggies-sessions/run-*``）まで宣言上 readable になる。
    bwrap が #1650（#1641）で先に必須化しており、本関数はそれと同じ形に揃える。

    ``tool_roots`` は verb が申告した managed tool root（#1733）。read だけに現れ、
    ``write_roots`` は ``project`` / ``session_tmp`` のままである。

    """
    proj = Path(project).resolve()
    tmp = Path(session_tmp).resolve()
    binds = tuple(Path(r).resolve() for r in bind_roots)
    return confinement.ConfinementPlan(
        project=proj,
        read_roots=(*read_roots(proj, tmp, home=home, backend_name=backend_name, tool_roots=tool_roots), *binds),
        write_roots=(proj, tmp, *binds),
        settings_scrubbed=True,
        grants_egress_credential=confinement.grants_egress_credential(),
    )


def build_sandbox_exec_command(profile_path: str | Path, inner_argv: list[str], project: Path) -> list[str]:
    """``sandbox-exec -f <profile> <doggies argv>`` を組み立てる（argv の /work を実 project に読み替え）。

    argv は container 規約（``/work``）で来るため、host 実行では実 project パスへ差し替える。
    doggies バイナリは ``_doggies_entrypoint`` が解決する（解決順の理由はそちらの docstring）。
    """
    doggies_bin = _doggies_entrypoint()
    translated = [str(project) if a == confinement.PROJECT_PLACEHOLDER else a for a in inner_argv]
    return [SANDBOX_EXEC, "-f", str(profile_path), *doggies_bin, *translated]


def _doggies_entrypoint() -> list[str]:
    """host 上で dog を起動する実行コマンド。**自分の venv の console script を最優先する。**

    deny-default（#1544）では「exec するものが readable root の中にいる」ことが要件になった。
    PATH を先に見ると、複数の doggies が入っている環境（開発 worktree ＋ ``uv tool install``
    したグローバル）で **host プロセスとは別の venv** を掴み、その venv も editable source root も
    grant されていないため子が起動できない（実測: ``ModuleNotFoundError: No module named 'doggies'``）。

    console script は venv レイアウト上 ``sys.executable`` と同じ ``bin/`` 配下にあり、そこは
    ``_runtime_root()`` として grant 済みなので、この順にすると exec 対象が必ず readable root に入る
    （``bwrap._doggies_bin`` が「PATH 検索に頼らない」としているのと同じ理由）。console script を
    ``_runtime_root()`` から導くのは、grant する綴り（解決済み）と exec する綴りを一致させるため
    （``user_skills_dir`` が #1518/#1455 で踏んだ正規化差を持ち込まない）。

    **凍結配布（PyInstaller onefile）では ``sys.executable`` 自身が dog の entrypoint である**
    （#1620）。凍結では ``sys.prefix`` が展開先の ``_MEIPASS`` で console script を含まず、
    エンドユーザーの PATH にも ``doggies`` は無い（desktop アプリが sidecar として spawn する）。
    2026-08-05 に実測した凍結時の挙動:

    - **PATH に dev install が無い**（エンドユーザー機）→ 末尾の ``python -m doggies`` へ落ち、
      ``doggies -m doggies`` という**不正な argv** になる（``doggies`` package に ``__main__.py``
      が無いので、そもそも ``-m`` 形式は成立しない。bwrap/#970 と windows が実 CI で実測済み）
    - **PATH に editable install がある**（開発機）→ ``shutil.which`` が **別の doggies** を掴む。
      exec は ``rc=71 Operation not permitted`` で拒否されるが、仮に grant されていたら
      **凍結配布のはずが dev の editable install が走る**（失敗より質が悪い silent wrong-binary）

    ``sys.frozen`` を最優先に見るのはこの 2 つを同時に塞ぐためで、``paths.py`` が凍結解決の
    正本としている ``sys._MEIPASS`` 判定と同じ姿勢である。exec 対象を readable root に入れる
    のは ``read_roots`` 側の責務（凍結時は ``Path(sys.executable).parent`` を明示的に grant する）。
    """
    if (frozen := confinement.frozen_dog_entrypoint()) is not None:
        return frozen
    local = _runtime_root() / "bin" / "doggies"
    if local.is_file():
        return [str(local)]
    found = shutil.which("doggies")
    if found:
        return [found]
    return [sys.executable, "-m", "doggies"]


def _conversation_session_tmp(conversation_id: str) -> Path:
    """会話に紐づく session tmp（同じ ``conversation_id`` なら同じディレクトリ）。#1662。

    **run ごとではなく会話ごと**にすることで、LLM CLI の session state（``--resume`` が読む
    ``$CLAUDE_CONFIG_DIR/projects/*.jsonl``）が次のターンまで残る。素の ``_new_session_tmp`` では
    ``finally`` で破棄されるため 2 ターン目の resume が state を見つけられない（2026-08-07 実測）。

    **``conversation_id`` を直接ディレクトリ名にしない。** LLM CLI が払う UUID は現状 path 安全だが、
    外から来る値をそのままファイル名にすると traversal（``../``）を許す形になる。ハッシュに畳めば
    値の形に関わらず安全で、長さも一定になる。

    親は ``$TMPDIR`` ではなく ``~/.doggies/conversations``（#2610）。``$TMPDIR`` 配下では OS の掃除で
    消え、``No conversation found with session ID`` で会話が再開できなくなった（2026-10-20 実測）。
    **呼び出し側は削除しない**（会話の終了を知らないため。desktop 停止時の ``run-*`` 残置と同型）。
    """
    root = paths.conversations_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink():
        raise click.ClickException(f"{root} が symlink です。~/.doggies の状態を確認してください。")
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:16]
    session_tmp = root / f"conv-{digest}"
    session_tmp.mkdir(mode=0o700, exist_ok=True)
    return session_tmp


def _seed_codex_home(codex_home: Path) -> None:
    """実 ``~/.codex`` から ``config.toml`` だけを redirect 先へ seed する（#989）。

    seatbelt の write-deny は codex の ``~/.codex`` への SQLite state 書き込みを塞ぐため CODEX_HOME を
    書込可能な ``session_tmp`` 配下へ逃がす。state は codex が redirect 先へ新規作成する。
    認証（``auth.json``）はここでは写さない。refresh token の無い写しを ``_start_auth_relay`` が配り、
    host が更新する（#2876。以前は refresh token ごとコピーしていた）。
    """
    src = confinement.codex_home() / _CODEX_SEED_FILE
    if src.is_file():
        # 会話の session tmp は run をまたいで残り、子が書ける。置き換えは symlink を辿らない書き方で行う。
        delivery = auth_relay.PinnedDelivery(codex_home, _CODEX_SEED_FILE)
        try:
            delivery.write(src.read_text(encoding="utf-8"))
        finally:
            delivery.close()


def _read_claude_credentials() -> str | None:
    """通常 Claude CLI と同じ正本を読む（#2851）。"""
    return claude_credentials.read_credentials()


def _seed_claude_home(claude_home: Path, *, enabled: bool = True) -> None:
    """access-only を初期配送する。旧会話の refresh token も置き換える。"""
    delivery = auth_relay.PinnedDelivery(claude_home, claude_credentials.FILENAME)
    try:
        os.fchmod(delivery.fd, 0o700)
        creds = _read_claude_credentials() if enabled else None
        if creds is None:
            delivery.clear()
        else:
            projected, _expiry = claude_credentials.access_projection(creds)
            delivery.write(projected)
    except (auth_relay.CredentialError, OSError) as exc:
        outcome = str(exc) if isinstance(exc, auth_relay.CredentialError) else "delivery_failed"
        auth_relay.emit("claude", outcome)
        raise click.ClickException(
            f"Claude の認証を準備できません（{outcome}）。"
            "host の Claude Code のログイン状態と Keychain を確認してください。"
        ) from None
    finally:
        delivery.close()


def _start_auth_relay(env: dict[str, str], backend_name: str) -> auth_relay.CredentialRelay | None:
    """通常ログインだけを、host の実行寿命に結びつける（Claude #2851 / Codex #2876）。"""
    config = env.get("CLAUDE_CONFIG_DIR")
    # 未ログインで監視を新設しない（初期配送が写しを置かなかった）。従来の CLI の認証案内へ委ねる。
    if backend_name == "claude" and not (config and (Path(config) / claude_credentials.FILENAME).is_file()):
        return None
    return confinement.start_auth_relay(env, backend_name)


def child_config_home(session_tmp: Path) -> Path:
    """confined な Claude CLI の ``CLAUDE_CONFIG_DIR``（この run の session tmp 配下）。

    ``_confined_env`` と canary の probe の双方がここを起点にするので、綴りを 2 箇所に持たない。
    """
    return session_tmp / CLAUDE_CONFIG_DIRNAME


def _link_child_skills_root(config_home: Path, *, home: Path | None = None) -> None:
    """子の Claude CLI が読む skills root を host の user scope へ **symlink** する（#1518）。

    実測（2026-08-04、実 CLI 2.1.221 の debug log）: Claude CLI は ``CLAUDE_CONFIG_DIR`` が
    立っていると skills を **``$CLAUDE_CONFIG_DIR/skills`` からしか読まない**（``~/.claude/skills``
    は一切参照しない）。``_confined_env`` がその redirect を張っている以上、host が
    ``~/.claude/skills`` へ install した skill は子から見えず、犬は ``Unknown skill`` のまま
    turn を完走していた（63 run / 復帰 0）。

    **実体コピーではなく symlink である**ことが要点。``session_tmp`` は丸ごと write-allow
    （``build_profile``）なので、コピーすると子が自分の skill を書き換えられてしまい epic #935 の
    ``skills(ro)`` が壊れる。Seatbelt は symlink を**解決した実パス**で subpath 判定するため、
    リンクが write-allow 領域にあっても解決先（``~/.claude/skills``）が write-allow の外なら
    write は deny される（実測: ``READ rc=0`` / ``WRITE Operation not permitted``）。

    この「host 所有の install 先を、子が自分のものとして扱う subtree へ別名で持ち込む」構図が
    安全である根拠は **canary の検証項目 #3**（``_rt_03_skill_not_writable``）が握っている。
    Claude CLI が将来 ``$CLAUDE_CONFIG_DIR/skills`` へ書くようになったら、まずそこが赤くなる
    （codex はまさにそれをするので symlink していない。``_confined_env`` のコメント参照）。
    CLI を上げたときの再確認先はこの項目である。
    """
    target = confinement.user_skills_dir("claude", home=home)
    link = config_home / "skills"
    if not target.is_dir():
        # host は spawn 直前に ``install_user_skills`` を呼ぶので実運用では起きない
        # （``listen.py`` / ``lead.py`` / ``post_meeting.py``）。dangling symlink を残すと CLI 側の
        # 挙動が未検証なので、張らない方に倒す。ただし**黙って落とすと #1518 が直したはずの
        # 「skill が 0 件」と見分けが付かない**ので、原因を切り分けられるログを必ず残す。
        log.warning("user scope の skills が無いため子へ配送しません（#1518）: %s", target)
        return
    if link.is_symlink():
        # semantic canary（``test_canary_semantic.py``）は ``SeatbeltProbe.create`` で 1 回張った
        # あと ``child_env()`` 経由で ``_confined_env`` を呼ぶため、同じ config home に対して
        # 2 回目が来る。この guard が無いと ``FileExistsError`` で落ちる（load-bearing）。
        return
    link.symlink_to(target, target_is_directory=True)
    log.debug("子の skills root を user scope へ symlink しました（#1518）: %s -> %s", link, target)


def child_tmp_env(session_tmp: Path) -> dict[str, str]:
    """子の一時領域を **この run の session tmp** へ向ける env（#1552 / #1674）。

    write allowlist が「project + session tmp」に絞られた結果、host から継承した ``TMPDIR`` はもう
    書けない。向け直さないと node 系（claude CLI の ``os.tmpdir()``）はフォールバックが無く EPERM で
    落ち、Python 系は候補リストの末尾（= cwd = **project**）へ黙って temp を書く（実測）。後者は
    OneDrive 同期下の client フォルダを汚すので、失敗より質が悪い。``TMPDIR``/``TMP``/``TEMP`` の
    3 つを立てるのは、参照する名前がランタイムごとに違うため（Python: TMPDIR/TEMP/TMP、
    node: TMPDIR/TMP/TEMP）。

    **``CLAUDE_CODE_TMPDIR`` は上の 3 つとは別系統である**（#1674）。bundled Claude CLI は Bash tool
    の作業領域 root を ``path.join(process.env.CLAUDE_CODE_TMPDIR ?? "/tmp", ``claude-${uid}``)`` で
    引くので、``TMPDIR`` を向け直してもここには効かない。結果、confined 子の中では **Bash tool が
    1 つも起動しなかった** — ``echo`` のような自明なコマンドでも
    ``EPERM: mkdir '/tmp/claude-<uid>/<cwd スラグ>'`` になる。「project 外へのアクセスが deny された」
    のではなく tool の harness 自体が起動できない状態で、``shepherd post-meeting-minutes`` が Bash を
    宣言しながら実際には使わないため 5 か月不可視だった。

    **posture の後退にはならない**: ``CLAUDE_CODE_TMPDIR`` は CLI 自身が差し替えを想定している knob で、
    向け先の session tmp は 0700・既に ``.credentials.json`` を置いている場所と同じ信頼境界にある。

    **関数として切り出してある**のは、canary の runtime probe（検証項目 #21）が製品の値を**写さずに**
    引けるようにするため（``child_config_home`` と同じ理由。``_confined_env`` は実 Keychain を読む
    ``_seed_claude_home`` を含むので、日常スイートからは呼べない）。

    ``bwrap`` にも同名・同値の関数があるが**共有しない**（ADR ``20260702`` §重複と集約の posture の
    軸 B。適用実績 #5 が同じ辞書について既に「集約しない」と裁定済み）。値が同じでも理由が違い
    （seatbelt は SBPL の write allowlist から外れるため、bwrap は host の TMPDIR が mount namespace に
    bind されていないため）、windows は ``CreateProcessWithLogonW`` のコマンドライン長制約で同じ形に
    そもそも乗れない（``windows.build_inner_command`` の docstring）。
    """
    tmp = str(session_tmp)
    return {"TMPDIR": tmp, "TMP": tmp, "TEMP": tmp, "CLAUDE_CODE_TMPDIR": tmp}


def _confined_env(session_tmp: Path, backend_name: str = "claude") -> dict[str, str]:
    """confined LLM CLI へ渡す env（#987 / #989）。

    active backend の設定ホームを書込可能な ``session_tmp`` 配下へ向ける: seatbelt の write 姿勢は
    ``$HOME`` 直下を deny する
    ため、リダイレクトしないと CLI が config/state を書けず初期化に失敗する（claude: ``~/.claude.json``
    の remote 設定再取得ループ → ``initialize`` timeout / codex: ``~/.codex`` の SQLite state 書き込み
    → readonly database）。session_tmp は既に write-allow 済みなので新たな home write 穴を開けず、実
    ``~/.claude.json`` / ``~/.codex`` も汚さない。両 backend とも auth もこのホームから読むため、
    read-only な資格情報を seed する（codex: ``_seed_codex_home`` / claude: ``_seed_claude_home``、
    #1106。config dir を既定位置から外すと macOS の Keychain login が参照されず ``Not logged in`` に
    なるため、subscription 資格情報を redirect 先へ渡す）。

    host env の引き継ぎと ``IN_CONTAINER_ENV`` sentinel は ``confinement.child_env``（allowlist。#1598）が持つ。
    """
    # 子の一時ファイル置き場（Bash tool の作業領域を含む）は **この run の session tmp** へ向ける
    # （#1552 / #1674）。理由は ``child_tmp_env`` の docstring。
    overrides = child_tmp_env(session_tmp)
    inherited = confinement.child_env({}, backend_name)
    if backend_name == "codex":
        codex_home = session_tmp / CODEX_CONFIG_DIRNAME
        codex_home.mkdir(parents=True, exist_ok=True)
        os.chmod(codex_home, 0o700)  # seed する auth を owner-only に保つ
        _seed_codex_home(codex_home)
        overrides["CODEX_HOME"] = str(codex_home)
        # codex CLI（Rust 製）は macOS の trust store を profile 越しに読めない（#1745）。claude CLI は Node 製で
        # CA bundle を自己完結で持つので入れない。
        overrides.update(ca_bundle_env())
        # skills は **配送しない**（#1518。実測 2026-08-04、codex-cli 0.144.4）:
        # ① 不要 — codex の探索は切り替えではなく**和集合**で、``$CODEX_HOME/skills`` に加えて
        #    ``~/.agents/skills`` も読む。後者は ``build_profile`` の readable root に入っている
        #    （``read_roots`` の skills）ので、host が install した skill は子へ届く。#1544 の
        #    deny-default 反転を越えて成立しているのはこの明示 grant のおかげである
        # ② 有害 — codex は起動時に bundled system skills を ``$CODEX_HOME/skills/.system/`` へ
        #    **自分で書く**。ここを ``~/.agents/skills`` へ symlink すると、その write が
        #    ユーザーの実 user scope へ向かう（seatbelt 下では write-deny に当たる）
    else:  # claude（既定）: 未知の backend もここに落ちる
        config_dir = child_config_home(session_tmp)
        session_tmp.mkdir(parents=True, exist_ok=True)
        parent_fd = os.open(session_tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(config_dir.name, mode=0o700, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        _seed_claude_home(
            config_dir,
            enabled=not (inherited.get("ANTHROPIC_API_KEY") or inherited.get("CLAUDE_CODE_OAUTH_TOKEN")),
        )
        # Claude CLI は CLAUDE_CONFIG_DIR が立つと skills をここからしか読まない（#1518。実測）。
        _link_child_skills_root(config_dir)
        overrides["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return {**inherited, **overrides}


def _ensure_available() -> None:
    """fail-closed: 非 macOS / ``sandbox-exec`` 不在では confine できないので実行を止める。"""
    if sys.platform != "darwin":
        raise click.ClickException(
            f"seatbelt enforcement は macOS 専用です（現在: {sys.platform}）。DOGGIES_CONFINEMENT を見直してください。"
        )
    if not Path(SANDBOX_EXEC).exists():
        raise click.ClickException(f"{SANDBOX_EXEC} が見つかりません。seatbelt confinement を適用できません。")


def run_seatbelt(
    argv: list[str],
    *,
    project_dir: str | Path,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    conversation_id: str | None = None,
    bind_roots: tuple[Path, ...] = (),
    **_kwargs: object,
) -> int:
    """dog を Seatbelt profile 配下で同期実行し exit code を返す（旧 docker one-shot 経路相当。#980 で削除済み）。

    end-to-end の実 dog 実行（Claude/Codex 完走）の検証は #940 AC-6（実 macOS UAT）。本関数は
    fail-closed とコマンド生成を担い、profile は project ごとに生成・0600 の temp に書く。

    ``backend_name`` は active backend の config-home リダイレクト先を決める（``_confined_env`` / #989）。
    ``tool_roots`` は verb が申告した managed tool root（#1733）で、profile の read + exec grant に
    載る。``**_kwargs`` は docker 専用 pass-through の受け皿（詳細は
    ``confinement.run_confined`` 参照）。

    ``conversation_id`` を渡すと session tmp が**会話ごと**になり、run をまたいで LLM CLI の
    session state が残る（#1662。意味と代償は ``confinement.run_confined`` の docstring が正本）。
    このとき **run 終了時に破棄しない** — 破棄すると次のターンの ``--resume`` が state を失う。
    """
    _ensure_available()
    project = Path(project_dir).resolve()
    keep_session_tmp = conversation_id is not None
    session_tmp = _conversation_session_tmp(conversation_id) if keep_session_tmp else _new_session_tmp()
    profile = build_profile(
        project=project,
        session_tmp=session_tmp,
        backend_name=backend_name,
        tool_roots=tool_roots,
        bind_roots=bind_roots,
    )
    fd, prof_path = tempfile.mkstemp(prefix="doggies-seatbelt-", suffix=".sb")
    relay = None
    try:
        os.write(fd, profile.encode("utf-8"))
        os.close(fd)
        cmd = build_sandbox_exec_command(prof_path, argv, project)
        log.info("seatbelt: bind_roots=%s", [str(r) for r in bind_roots])
        log.info("seatbelt: %s", " ".join(cmd))
        env = _confined_env(session_tmp, backend_name) | open_session(project, session_tmp)
        # stderr は tee して親の RunLog に残す（#2078）。stdout は --json wire なので触らない。
        relay = _start_auth_relay(env, backend_name)
        try:
            return child_stderr.run_with_stderr_tee(cmd, cwd=project, env=env)
        finally:
            if relay is not None:
                relay.close()
    finally:
        with contextlib.suppress(OSError):
            os.unlink(prof_path)
        close_session(project, session_tmp)
        # 資格情報（``.credentials.json``）を含むので run 終了時に必ず消す（#1552）。
        # **会話に紐づく session tmp は消さない**（#1662）: 次のターンの ``--resume`` が
        # ここの session state を読む。0700 の親（``~/.doggies/conversations``。#2610）配下に残る。
        if not keep_session_tmp:
            shutil.rmtree(session_tmp, ignore_errors=True)


class SeatbeltWorker:
    """seatbelt の persistent worker ハンドル（``ConfinedWorker`` Protocol 準拠。#981 S5b）。

    ``sandbox-exec`` はターゲットコマンドを exec 置換えする（fork せず自身の process image を
    差し替える）ため、asyncio subprocess ハンドルの PID は確定プロセス（worker 本体）そのもの。
    ``SIGTERM``/``SIGKILL`` を直接送るだけで、``_listen_worker`` の既存 ``loop.add_signal_handler``
    がグレースフル停止を担う（docker の ``docker stop`` と同型。専用 stop コマンドは不要）。
    """

    def __init__(
        self,
        *,
        name: str,
        proc: asyncio.subprocess.Process,
        profile_path: str,
        project: Path,
        session_tmp: Path,
        relay: auth_relay.CredentialRelay | None = None,
    ) -> None:
        self._name = name
        self._project = project
        self._proc = proc
        self._profile_path = profile_path
        self._session_tmp = session_tmp
        self._relay = relay

    @property
    def name(self) -> str:
        return self._name

    async def astop(self) -> None:
        """``SIGTERM`` を送る。worker の既存シグナルハンドラが猶予内で graceful に畳む。"""
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    async def kill(self) -> None:
        """2 回目の停止要求用 escape hatch。``SIGKILL`` で即座に落とす。"""
        with contextlib.suppress(ProcessLookupError):
            self._proc.kill()

    async def wait(self) -> int:
        """confined プロセスの exit を待ち、exit code を返す。profile temp / session tmp は exit 後に必ず削除する。

        session tmp を消すのは **exit を観測したここだけ**（``astop``/``kill`` では消さない。#1552）:
        シグナル送出直後は confined プロセスがまだ生きており、graceful shutdown 中の CLI から
        config home を引き抜くことになる。
        """
        try:
            return await self._proc.wait()
        finally:
            if self._relay is not None:
                await asyncio.to_thread(self._relay.close)
                self._relay = None
            with contextlib.suppress(OSError):
                os.unlink(self._profile_path)
            await asyncio.to_thread(close_session, self._project, self._session_tmp)
            shutil.rmtree(self._session_tmp, ignore_errors=True)


async def _prepare_auth_env(
    session_tmp: Path, backend_name: str
) -> tuple[dict[str, str], auth_relay.CredentialRelay | None]:
    """Keychain/更新待ちで event loop を塞がず、キャンセル時にも監視を回収する。"""

    def prepare() -> tuple[dict[str, str], auth_relay.CredentialRelay | None]:
        env = _confined_env(session_tmp, backend_name)
        return env, _start_auth_relay(env, backend_name)

    task = asyncio.create_task(asyncio.to_thread(prepare))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # thread 自体は cancel できないため、取得した資源を回収してから伝播する。
        with contextlib.suppress(Exception):
            _env, relay = await task
            if relay is not None:
                await asyncio.to_thread(relay.close)
        raise


async def launch_seatbelt(
    argv: list[str],
    *,
    project_dir: str | Path,
    name: str,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    **_kwargs: object,
) -> SeatbeltWorker:
    """persistent worker を Seatbelt profile 配下で detached 起動し、停止 API を持つハンドルを返す（#981 S5b）。

    ``run_seatbelt`` と同じ confinement 引数（``build_sandbox_exec_command``）を使うが、同期
    ``subprocess.run`` ではなく ``asyncio`` の detached subprocess として起動する（worker は listen
    セッションの全寿命を生きる）。停止は ``SeatbeltWorker.astop``/``kill`` が直接 signal を送るだけ。

    ``backend_name`` は active backend の config-home リダイレクト先を決める（``_confined_env`` / #989）。
    ``tool_roots`` は ``run_seatbelt`` と同じ（verb が申告した managed tool root。#1733）。
    ``**_kwargs``（``hydrate_globs``/``image`` 等）は中立契約の pass-through 受け皿で、現在
    どの enforcement も消費しない（詳細は ``confinement.launch_confined`` 参照）。
    """
    _ensure_available()
    project = Path(project_dir).resolve()
    session_tmp = _new_session_tmp()
    profile = build_profile(project=project, session_tmp=session_tmp, backend_name=backend_name, tool_roots=tool_roots)
    fd, prof_path = tempfile.mkstemp(prefix="doggies-seatbelt-", suffix=".sb")
    relay = None
    try:
        os.write(fd, profile.encode("utf-8"))
        os.close(fd)
        cmd = build_sandbox_exec_command(prof_path, argv, project)
        log.info("seatbelt launch: %s", " ".join(cmd))
        env, relay = await _prepare_auth_env(session_tmp, backend_name)
        env |= await asyncio.to_thread(open_session, project, session_tmp)
        # NOTE: stderr は継承のまま。#2078（confined 子の stderr を親の RunLog へ tee）は
        # one-shot ``run`` のみが対象で、launch は意思決定 #4 で別 Issue へ送っている
        # （worker の寿命と RunLog の寿命が一致しない）。同じ穴がここに残っている。
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(project), env=env)
    except BaseException:
        if relay is not None:
            relay.close()
        with contextlib.suppress(OSError):
            os.unlink(prof_path)
        await asyncio.to_thread(close_session, project, session_tmp)
        shutil.rmtree(session_tmp, ignore_errors=True)
        raise
    # 起動できた後の session tmp の始末は SeatbeltWorker.wait() が持つ（worker の寿命 = 実行中の犬）。
    return SeatbeltWorker(
        name=name, proc=proc, profile_path=prof_path, project=project, session_tmp=session_tmp, relay=relay
    )


def enforcement() -> confinement.Enforcement:
    """seam registry へ登録する seatbelt Enforcement。

    ``launch``（persistent worker/listen）は ``launch_seatbelt`` が担う（#981 S5b）。
    """
    return confinement.Enforcement(
        name=ENFORCEMENT_NAME,
        run=run_seatbelt,
        launch=launch_seatbelt,
        plan=confinement_plan,
        # 子は user scope へ **install できない**（#1565）: profile が ``$HOME`` 直下を write-deny
        # するので、子側の ``install_user_skills`` は必ず EPERM になる。install は host の責務。
        # 読む方は #1518 で届くようになった（claude は session_tmp 配下の symlink 越し、codex は
        # ``~/.agents/skills`` を直接）が、それは「子が自分の user scope を所有する」ことではない。
        child_owns_user_scope=False,
        session_tmp=_conversation_session_tmp,
    )


# self-registration（#958）: confinement/__init__.py はこのモジュールを bare import するだけで、実際の登録は
# ここが担う。register_enforcement/Enforcement は confinement/__init__.py の早い段階で定義済みのため、
# どちらが import の起点でも安全に解決できる。
confinement.register_enforcement(enforcement())
