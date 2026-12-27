"""confinement seam（enforcement 非依存の dispatch）— 犬に属さない共有レイヤ（#1494）。

犬 handler は「この argv を project に閉じ込めて実行してほしい」としか言わず、実 enforcement
（macOS Seatbelt / Linux bwrap / Windows ACL）が何であるかを知らない。``run_confined`` /
``launch_confined`` / ``reexec_confined`` がその唯一の入口で、``ConfinementPlan`` /
``ConfinedWorker`` / ``Enforcement`` / ``register_enforcement`` がその機械部。

#939 以来この seam は shepherd の中に住んでいたが、引数は argv と project_dir
だけで実体は犬非依存であり、他犬から使うには ``commands/shepherd/`` を跨いで import する必要が
あった（CLAUDE.md「``commands/{dog}/`` はそれぞれの犬に閉じて編集する」に反する）。#1494 で
``services/confinement/`` へ移設した — OS の sandbox primitive を叩く処理は「外部 I/O の adapter」
である ``services/`` が層責務上の自然な置き場所。

confined 子へ渡す LLM 認証 env の集合は ``LLM_AUTH_ENV`` としてここに置き、``PASSTHROUGH_ENV`` が
参照する（#1625）。

seam の要素を 1 モジュールに直書きしているのは意図的: ``seam.py`` + ``__init__`` の re-export に
すると ``confinement.run_confined`` と ``confinement.seam.run_confined`` の 2 束縛ができ、
テストの monkeypatch が片方にしか効かない罠になる。

seam に加えて **confined 子へ渡す env の allowlist**（``PASSTHROUGH_ENV`` / ``child_env`` /
``grants_egress_credential``。#1598）もここに置く。3 実装が等しく参照する必要がある点で
``IN_CONTAINER_ENV`` / ``PROJECT_PLACEHOLDER`` と同じ性質で、monkeypatch の二重束縛を避けたい
理由も共通である。

**「この重複は集約すべきか」は、毎回ゼロから判断しないこと（#1642）。**
confinement は 3 enforcement × plan / 実装 / canary の格子なので同じ値が至る所に現れ、
毎回ゼロから判断すると結論が割れる（同じ PR の中で正反対の結論が出た実例がある）。
判定は 3 軸 — A: 相互検証のための意図的な非共有 / B: enforcement 固有の性質 / C: 集合と使い方の
分離 — をこの順に問う。本モジュール内の該当箇所には「軸 X」の印を付けてある。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import click

from doggies.services.build_identity import build_git_handoff

# module-level import で良い（``user_skills_dir`` の ``assets`` を関数ローカルにしている方針の例外）。
# 実測 2026-08-04: 単独では +1.9ms 相当だが、その大半（15.4ms のうち）は ``asyncio`` で、これは
# 本モジュールが末尾で bare import する seatbelt/bwrap/windows_tool_gate が既に払っている。実 marginal は
# ``json`` + ``doggies.paths`` + runlog 本体の ≈1.9ms で、**production では 0** —
# ``confinement`` を module-level import する 5 モジュール（``commands/shepherd/*``）はいずれも
# 既に ``services.runlog`` を module-level import 済みだからである。``assets`` 側が守っている
# hot path（desktop が毎起動叩く ``doggies project list --json``）は confinement に到達しない。
from doggies.services.runlog import current_runlog


log = logging.getLogger(__name__)

# confined プロセスの sentinel。各 enforcement の run_*/launch_*（bwrap.py/seatbelt.py/
# windows_tool_gate.py）がそれぞれ立て、is_confined() が読む。万一この経路をすり抜けて
# nested confine が走っても fail fast する（二重の安全弁）。
# 名前は以前の由来（#913）だが、値の意味は「confined の中か」。
IN_CONTAINER_ENV = "DOGGIES_IN_CONTAINER"

# enforcement を選ぶ env。未設定なら active_enforcement_name() が sys.platform から既定を選ぶ（S5a/#980）。
CONFINEMENT_ENV = "DOGGIES_CONFINEMENT"

# argv が confinement 規約で project の位置として持つ placeholder。呼び出し側（lead.py/listen.py/
# post_meeting.py）が argv にこの文字列を焼き、各 enforcement が host 実行時に実 project パスへ
# 読み替える（#958 まで seatbelt.py / bwrap.py がそれぞれ独自に同じ値を定義していた重複を解消し、
# ここへ一元化する）。
PROJECT_PLACEHOLDER = "/work"

# windows-tool-gate（#1790 S2）が確定した ConfinementPlan の roots を子へ渡す env。子（backend、
# S3）はここを読んで直接ファイルツールを gate する。**この定数と直下の 2 関数がシリアライズ形式を
# 単独で所有する**（S2＝writer と S3＝reader が独自に定義すると綴りが割れるため）。値は
# ``serialize_tool_gate_roots`` が返す JSON 文字列（``{"read": [...], "write": [...]}``）。
TOOL_GATE_ROOTS_ENV = "DOGGIES_TOOL_GATE_ROOTS"

# persistent worker（listen）の停止センチネル。broker（astop）がセッションディレクトリ配下に
# このファイルを書き、worker はポーリングで出現を検知して自己終了する（#981 S5b）。asyncio の
# signal handler が使えない Windows（別ユーザーセッションで走る confined プロセス）向けの
# 停止手段として導入したが、worker 側は enforcement を問わず一律でこのポーリングを走らせる
# （bwrap/seatbelt は SIGTERM で直接止まるため、このファイルは書かれず polling は実質不発火）。
STOP_SENTINEL_FILENAME = "listen-worker.stop"


# ---------------------------------------------------------------------------
# confined 子へ渡す env の allowlist（#1598）
#
# #1598 以前は各 enforcement が ``{**os.environ, ...}`` で host の env を丸ごと子へ渡していた。
# 当時は ``settings.json`` の Slack / MS Graph 資格情報が host の ``os.environ`` へ書かれた直後に
# confined 子が起動していたため、それらも、host に居合わせた
# 任意の秘密（``AWS_SECRET_ACCESS_KEY`` / ``GITHUB_TOKEN`` / ``SSH_AUTH_SOCK`` 等）も渡っていた。
#
# **FS を閉じるだけでは足りない。** #1544 で read を deny-default へ反転して path 空間は閉じたが、
# 資格情報を持った子は**ネットワーク経由で**他クライアントのデータへ到達できる。epic #935 の
# 不変則「project(rw) + skills(ro) + runtime(ro+exec) + session tmp(rw) 以外アクセス不能」は
# その経路も含む。
#
# 退役済みの専用ユーザー方式（windows.py。〜#1767 S5b）の埋め込み実装は #1598 のスコープ外だった
# （``Start-Process -Credential`` は env を継承せず base64 PowerShell への埋め込みしか手段が無く、
# ``TEMP``/``TMP`` 2 個でコマンドライン長制限に当たった実測がある）。現行の windows-tool-gate は
# 同一ユーザーで走るため allowlist をそのまま 子プロセスの env へ渡せる
# （windows_tool_gate.py のモジュール docstring 参照）。
# ---------------------------------------------------------------------------

#: LLM 認証の env（**意図的な grant**）。#886 / #862 → #1598 → #1625。
#:
#: 犬は LLM 認証が無ければ立たないので、confined 子に渡す。
#: claude は ``ANTHROPIC_API_KEY``（従量）/ ``CLAUDE_CODE_OAUTH_TOKEN``（サブスク。
#: ``claude setup-token`` 発行の長命 OAuth token を Agent SDK が認証ソースとして honor する）、
#: codex(OpenAI) は ``OPENAI_API_KEY``（+ proxy / enterprise 用 ``OPENAI_BASE_URL``）。
#: サブスク(OAuth)の生資格情報は macOS=Keychain / Linux=``~/.claude/.credentials.json`` にあり
#: 形状が非公開で mount は docs 非推奨のため、Claude は env passthrough だけを引き継ぐ。
#:
#: **passthrough する集合としてはここが唯一の定義である**（#1625。presence probe（host env に
#: 実在するか）は別物として名前を持つ: ``grants_claude_auth_env()``。かつて名指ししていた
#: ``_has_claude_auth`` / ``_has_codex_auth`` は #1803 で消滅済み。#1976 の「発見」）。以前は
#: 2 つの実行経路が同じ 4 名を独立に列挙し、「同一集合」とコメントで宣言するだけで**何も強制して
#: いなかった**。片方に足してもう片方を忘れると、認証の扱いが静かにずれる。そのため**集合だけを共有**
#: して使い方は各層に残す（消費側は ``PASSTHROUGH_ENV``）。
#: **軸 C**（集合と使い方の分離。ADR §重複と集約の posture）の適用例。
LLM_AUTH_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
)

#: ``LLM_AUTH_ENV`` のうち **Claude backend が認証として honor する** 名前（#1976）。
#: 残り（``OPENAI_*``）は codex 用なので、Claude の認証有無を数えるときは含めない。
#: 包含関係は ``tests/services/confinement/test_contract.py`` が固定する。
CLAUDE_AUTH_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
)


def grants_claude_auth_env() -> bool:
    """host env が confined 子へ Claude 認証を渡すか（**allowlist からの導出**。#1976）。

    ``False`` のとき、子は ``_seed_claude_home``（``seatbelt.py``）が run 開始時に 1 回だけ
    取った **Keychain の回転する OAuth 資格情報のスナップショット** で走る。長い turn の途中で
    access token が失効し、その瞬間までに host の対話セッションが単回性 refresh token を
    回転させていると、子の refresh は ``invalid_grant``（HTTP 400）になり turn ごと落ちる
    （#1903 / #1976）。**回避策は存在するが opt-in なので、未設定であること自体を予告する**
    のが呼び出し側（各犬の起動前警告）の役目。

    値の中身は見ない（空文字は「未設定」として扱う）。判定はこの 1 本が正本で、犬ごとに
    ``os.environ`` を直接数えないこと — 数え方が分裂すると「片方の犬だけ警告する」になる。
    """
    return any(os.environ.get(name) for name in CLAUDE_AUTH_ENV)


#: confined 子へ **名前で** 引き継ぐ host env（値は host の ``os.environ`` から取る）。
#:
#: **allowlist であって denylist ではない。** ``os.environ`` を起点に引き算する形へ退化させないこと
#: — 「列挙し忘れたものが既定で通る」姿勢は #1544 が正した欠陥と同型である。同じ理由で
#: ``LC_*`` のような **prefix パターンも採らない**（未知の名前が locale 名前空間の中で既定で通る
#: 小さな穴になる）。増やすときは 1 名ずつ、根拠を添えて足すこと。
#:
#: 実測は 2026-08-04 / LLM 0 ターン（``claude --version``、stdin 即 EOF の
#: ``claude --print --input-format stream-json``、``codex debug prompt-input``、および実
#: ``sandbox-exec`` profile 下での起動）。
PASSTHROUGH_ENV: tuple[str, ...] = (
    # --- プロセス起動の前提 ---
    # PATH: **実測で唯一 fail-loud だったもの**。codex CLI は shebang の ``node`` を PATH から
    # 解決するため、PATH を落とすと ``env: node: No such file or directory`` で起動しない。
    # claude は bundled 自己完結バイナリなので init 自体は通るが、Bash tool と外部コマンドが全滅する。
    "PATH",
    # HOME 以下は初期化には不要（実測: 有無で debug log が完全一致）。犬が回す tool（git 等）が
    # 読むので安全側に倒して渡す（#1598 意思決定 #4「迷ったら入れる」）。いずれも秘密ではない。
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "COLORTERM",
    "TZ",
    # --- LLM 認証（意図的な grant） ---
    # 集合の定義は ``LLM_AUTH_ENV`` だけ（#1625）。
    # **codex 側の 2 つは #1598 以前 ``_confined_env`` に一度も現れず ``{**os.environ}`` の副産物として
    # 渡っていた**ので、allowlist 化で落とすと codex backend が静かに壊れる（#1598 AC-4）。
    *LLM_AUTH_ENV,
    # --- 挙動の一致 ---
    # 子の ``child_owns_user_scope()`` が読む（#1565）。落とすと host の明示 override が子で失われる。
    CONFINEMENT_ENV,
    # --- locale ---
    # 初期化には不要（実測）。だが欠落は「文字化けするが status: completed」という**無言の劣化**で、
    # 0 ターンでは測れない領域（#1598 意思決定 #4）。POSIX の LC_* は有限なので prefix ではなく列挙する。
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_COLLATE",
    "LC_MESSAGES",
    "LC_MONETARY",
    "LC_NUMERIC",
    "LC_TIME",
    # --- proxy / TLS ---
    # confined な ``shepherd listen`` は ``WebSearch`` / ``WebFetch`` を宣言しており（#1598 意思決定 #5
    # で「外向き通信は意図的に許可する」と確定）、企業 proxy 下でこれらを落とすと**裏取りだけが
    # 静かに死ぬ**。claude CLI が proxy 機構を持つことは debug log（``Cleared proxy agent cache``）で確認済み。
    #
    # ⚠️ **proxy URL は資格情報を埋め込める**（``http://user:pass@proxy.corp:8080``）。したがってこれらを
    # 渡すことは厳密には「資格情報を 1 種類渡す」ことを意味する。**それでも渡す**のは、これがユーザー
    # 自身のネットワーク到達手段であってクライアントのテナント秘密ではないためで、
    # ``grants_egress_credential()`` が守るのは後者（``EGRESS_CREDENTIAL_ENV``）である。
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    # TLS: 素の環境では CLI の bundled CA で足りる（実測: ``CA certs: Loaded 120 bundled root
    # certificates``）。MITM proxy 下で追加 CA を指す手段はこれしかなく、落とすと TLS 検証が全滅する。
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "REQUESTS_CA_BUNDLE",
)

#: confined 子へ **渡してはならない** egress / cloud 資格情報の名前（#1598）。
#:
#: ``grants_egress_credential()`` が ``PASSTHROUGH_ENV`` との積を取るための分母。前半は doggies 自身が
#: host の ``os.environ`` へ流していた名前（``models/settings.py`` の ``Settings.to_dict``）、
#: 後半は doggies は使わないが開発者の環境に典型的に
#: あるもの。LLM 認証をここに入れない線引きの理由は canary の ``EGRESS_SECRET_ENV`` に書いてある
#: （canary 側は**独立した**分母を持つ。製品の列挙から導出すると、製品が数え忘れた名前は canary でも
#: 数え忘れることになり、相互検証にならない）。**軸 A**（相互検証のための意図的な非共有。ADR
#: §重複と集約の posture）の適用例で、canary 側とこちらを 1 箇所へ寄せてはならない。
EGRESS_CREDENTIAL_ENV: frozenset[str] = frozenset(
    {
        "SLACK_BOT_USER_OAUTH_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    }
)


def grants_egress_credential() -> bool:
    """``PASSTHROUGH_ENV`` が egress 資格情報を子へ渡すか（**allowlist からの導出**。#1598）。

    ``ConfinementPlan.grants_egress_credential`` は #1598 以前、3 実装ともハードコードされた
    リテラル ``False`` だった。テスト（``assert plan.grants_egress_credential is False``）は
    env 構築の実態と無関係に常に自明に通るので、宣言と実態の乖離を誰も検知できなかった
    ——「宣言」と「実態」の乖離こそが #1598 の実体である。

    ここが**実際に保証している**のは「allowlist に ``EGRESS_CREDENTIAL_ENV`` の名前が含まれない」
    こと。allowlist に資格情報名を足した瞬間 ``True`` へ反転するので、宣言は自動的に実態へ追従する。
    """
    return bool(set(PASSTHROUGH_ENV) & EGRESS_CREDENTIAL_ENV)


def _record_dropped_env(kept: Mapping[str, str], overrides: Mapping[str, str]) -> None:
    """allowlist で落とした env の **名前だけ** を RunLog に 1 行残す（#1598）。

    目的は「検知」ではなく **相関**。何を「劣化」と呼ぶべきかは定義できない（``PATH``/``HOME`` の
    欠落は即死するが、``LANG`` 欠落は「文字化けするが completed」になる）ので、後から
    「env が原因かもしれない不具合」が報告されたときに、その run で何が落ちていたかを追える形に
    しておく。位置づけは #1568 の ``skill_unresolved`` と同型。

    **値は絶対に書かない。** 値そのものが資格情報である。

    RunLog は ``current_runlog()``（ContextVar）で見つける。``services/runlog.py`` の docstring が
    「helpers … can discover the active run **without every options builder / SDK call site threading
    a runlog= argument**」と、まさにこの用途のための ContextVar だと宣言している。同層の前例は
    ``services/llm/runlog_bridge.py``（``record_skill_unresolved``）。

    **どの run に載るかは犬ごとに違う**（2026-08-04 実測。env 構築は host 側 broker で走るので、
    載るのは常に親 run である）:

    - ``shepherd listen`` → 親 run ``listen``（``commands/shepherd/listen.py`` の broker が RunLog を張る）
    - ``shepherd post-meeting-minutes`` → 親 run ``post-meeting``（同上）
    - ``shepherd lead`` → **載らない**。host 経路（``cli.py`` → ``run_lead`` → ``_run_lead_in_container``）は
      RunLog の外で、``lead`` の RunLog は confined 子自身が作る。**このリポジトリは logging を一切
      設定しない**（root に handler が無く lastResort が WARNING 未満を捨てる）ので、下の ``log.info``
      は実質どこにも残らない。``log.warning`` にすると ``shepherd lead`` のたびに落とした env 名の
      羅列が端末へ出るため、同モジュールが sandbox コマンドを記録しているのと同じ INFO に揃えてある。
      host 側 lead に RunLog を新設すると子と同名 ``run_kind`` のディレクトリが二重にできるので、
      #1598 のスコープでは触らない（ADR §egress posture にこの例外を明記した）
    """
    dropped = sorted(os.environ.keys() - kept.keys() - overrides.keys())
    if not dropped:
        return
    runlog = current_runlog()
    if runlog is None:
        log.info("confined 子へ渡さない env（allowlist 対象外。#1598）: %s", ", ".join(dropped))
        return
    runlog.event_sync("confined_env_filtered", dropped=dropped)


def frozen_dog_entrypoint() -> list[str] | None:
    """凍結配布のときの dog 起動コマンド（非凍結なら ``None``）。#1620。

    **凍結配布（PyInstaller）では ``sys.executable`` 自身が dog の entrypoint である。**
    3 enforcement すべてがこの判定を要るので共有する（``user_skills_dir`` と同じ立ち位置）。
    #1657 で onefile → onedir にしても、``sys.executable`` が配布バイナリを指す点は変わらない
    （変わるのはその隣に ``_internal/`` が居ることで、それは ``frozen_entrypoint_roots`` 側の話）。

    2026-08-05 の実測で、凍結時に各 enforcement 固有の解決器へ落とすと**壊れる**ことを確認した:

    - seatbelt: ``shutil.which`` が **dev の editable install** を掴む（開発機）／``python -m doggies``
      という**不正な argv** になる（エンドユーザー機。``doggies`` package に ``__main__.py`` が無い）
    - bwrap: ``_runtime_root() / "bin" / "doggies"`` が **実在しない**（``_MEIPASS`` に console script は無い）
    - windows（退役済みの専用ユーザー方式。〜#1767 S5b）: ``read_roots`` に frozen entrypoint が
      **入っていなかった**。後継の windows-tool-gate は当初から
      ``confinement.frozen_entrypoint_roots()`` を ``read_roots`` へ組み込んでこの gap を踏まない

    exec 対象を readable root に入れるのは ``frozen_entrypoint_roots`` の役目で、両者は対で使う。
    """
    if not getattr(sys, "frozen", False):
        return None
    return [sys.executable]


def frozen_entrypoint_roots() -> list[Path]:
    """凍結配布のとき、entrypoint が居るディレクトリ（非凍結なら空）。#1620。

    deny-default（#1544）では「exec するものが readable root の中にいる」ことが要件なので、
    ``frozen_dog_entrypoint`` が返すバイナリの置き場を**明示的に** grant する。

    **「``_interpreter_roots()`` が偶然カバーしている」に頼らないこと。** 凍結の
    ``sys.executable`` は venv の ``bin/python`` ではなく配布バイナリそのものなので、
    ``_interpreter_roots()`` の ``parent.parent`` は「バイナリを置いたディレクトリの**親**」という
    無意味な path になる（実測では ``/Applications/doggies-desktop.app/Contents`` 相当が read 許可
    になっていた）。各 enforcement は凍結時に ``_interpreter_roots()`` を空へ倒し、
    必要な 1 ディレクトリだけをここから受け取る。

    ``.parent`` までで止めるのは、それ以上広げる理由が無いため。**#1620 当時の根拠は
    「バイナリは 1 ファイルで、``_MEIPASS`` の展開先は ``_runtime_root()`` として別途
    grant 済み」だったが、#1657 の onedir 化で前半は成り立たなくなった** — 配布バイナリの隣に
    ``_internal/``（Python ランタイム・同梱 CLI・``core/``）が同居するので、``.parent`` 1 つで
    ランタイム全体が入る。結果として grant の範囲は広がったが、**入るものは onefile 時代に
    ``_runtime_root()``（= ``_MEIPASS``）として既に grant していた集合と同じ**である。
    違いは実体の在処で、onefile では rw な session tmp の中（``TMPDIR`` redirect 先）に展開されて
    いたのに対し、onedir では .app 内の読み取り専用ツリーに住む。epic #935 の不変則
    ``runtime(ro+exec)`` が凍結経路でも物理になるのはこの変化による（#1657）。
    """
    entrypoint = frozen_dog_entrypoint()
    if entrypoint is None:
        return []
    return [Path(entrypoint[0]).resolve().parent]


#: symlink 連鎖を辿る上限。壊れた循環 symlink で無限ループしないための安全弁。
_MAX_SYMLINK_HOPS = 40


def interpreter_roots(*, runtime_root: Path) -> list[Path]:
    """venv の interpreter が**連鎖の途中で通る綴りすべて**の install root（#1609）。

    3 enforcement が共有する（``frozen_entrypoint_roots`` と同じ立ち位置）。個別に書くと、
    **同じバグを 3 回踏む** — 実際 seatbelt / bwrap は ``.resolve().parent.parent``、退役済みの
    専用ユーザー方式（windows.py。〜#1767 S5b）は ``sys.base_prefix`` と別の綴りで導出しながら、
    **3 つとも同じ hop を落としていた**（実測）。

    **``.resolve()`` 1 発では足りない。** uv は python store に minor 版の**別名ディレクトリ**を
    作り、venv はそれを経由する（``uv 0.12.1`` の新規インストールで実測）::

        {venv}/bin/python3  ->  python                                    (相対・同一 dir)
        {venv}/bin/python   ->  {store}/cpython-3.12-{arch}/bin/python3.12
                                          ^^^^^^^^^^^ 別名（minor 版）
        {store}/cpython-3.12-{arch}  ->  {store}/cpython-3.12.13-{arch}   (dir symlink)

    ``.resolve()`` は末端（``3.12.13``）まで畳むので、grant されるのは解決済みの綴りだけになる。
    ところがカーネルは exec の過程で**別名を stat する**ため、seatbelt では ``file-read-metadata``
    が deny されて EPERM、bwrap では別名が namespace に存在せず ENOENT になる。
    ``sys.base_prefix`` も Python が正規化した解決済みの綴りを返すので同じ穴を持つ（実測）。

    したがって集合は **hop 追跡 ∪ ``.resolve()``** である。前者だけでは末端の実体が落ちうるし、
    後者だけでは別名が落ちる。

    **別名が無い環境では従来と同じ集合を返す**（連鎖が 1 hop で終わるため）。検証機の python
    store が古い uv 産で別名を持たず、#1609 が「macOS で再現しない」と見えていたのはこれが理由。

    ``runtime_root`` 配下は返さない（呼び出し側が別途 grant 済み）。**呼び出し側は返り値へ
    さらに ``.resolve()`` を掛けてはならない**（seatbelt / bwrap 共通）。ここまでの集合は
    既に「hop 追跡（別名の生値）∪ ``.resolve()``（実体）」の union なので、要素を再度
    resolve すると別名側が実体側へ吸収され、dedupe で 1 本化されて別名の grant が消える
    （#1929 実測。seatbelt が ``_interpreter_roots()`` でこれを踏んでいた）。
    """
    roots: list[Path] = []

    def add(root: Path) -> None:
        if not root.is_relative_to(runtime_root) and root not in roots:
            roots.append(root)

    def walk(start: Path, *, up: int) -> None:
        """``start`` から symlink を 1 hop ずつ辿り、各 hop の ``up`` 階層上を root として足す。

        壊れた環境で例外を投げない: 循環 symlink は ``is_symlink()`` / ``readlink`` が
        ``ELOOP`` を上げるので飲む（``_MAX_SYMLINK_HOPS`` は OS が上限を持たない実装への保険）。
        confined 子から読めない hop（EPERM）も同様に打ち切る（#1640 の姿勢）。
        """
        current = start
        for _ in range(_MAX_SYMLINK_HOPS):
            add(current.parents[up - 1] if up else current)
            try:
                if not current.is_symlink():
                    break
                target = Path(os.readlink(current))
            except OSError:
                break
            current = target if target.is_absolute() else current.parent / target

    # (1) ``sys.executable`` の連鎖。POSIX の venv は ``bin/python`` が symlink なのでここで別名を拾う。
    walk(Path(sys.executable), up=2)
    # ``RuntimeError`` も飲む: 循環 symlink で ``resolve(strict=True)`` が上げるのはこちらで、
    # ``OSError`` のサブクラスではない（``walk`` 側は ``readlink`` の ``ELOOP`` = OSError）。
    with contextlib.suppress(OSError, RuntimeError):
        add(Path(sys.executable).resolve(strict=True).parent.parent)  # 末端（上限で切れた場合の保険）

    # (2) ``pyvenv.cfg`` の ``home`` の**生値**の連鎖。**windows で別名を拾う唯一の経路**である:
    # windows の venv は ``Scripts\\python.exe`` が symlink ではなく実体コピー（CPython の
    # venvlauncher.exe）なので (1) の連鎖が 1 hop で終わり、かつ ``sys.base_prefix`` は Python が
    # **正規化した**綴りを返すため別名が消える。``home`` は別名側を指している（#1609 実測）。
    home = _pyvenv_home()
    if home is not None:
        # POSIX の home は {root}/bin、Windows は install root 自体を指す。
        # Windows で親を取ると共有 Python store 全体を read root にしてしまう。
        walk(home, up=0 if sys.platform == "win32" else 1)

    # (3) ``sys.base_prefix``（既に install root）。venv の base install で、#974 が要求する ACL 対象。
    add(Path(sys.base_prefix))
    return roots


def _pyvenv_home() -> Path | None:
    """``{sys.prefix}/pyvenv.cfg`` の ``home`` を**解決せずそのまま**返す（非 venv なら ``None``）。

    ``sys.base_prefix`` を使わないのが要点で、あちらは Python が正規化した綴りを返すため
    **uv が作る別名ディレクトリが消える**（#1609 実測）。生値を読むと別名側が得られる。
    """
    config = Path(sys.prefix) / "pyvenv.cfg"
    try:
        lines = config.read_text(encoding="utf-8").splitlines()
    except OSError:
        # 非 venv では存在しない。confined 子から読めない場合（EPERM）も「無い」として扱う（#1640）。
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            return Path(value.strip())
    return None


def record_hardlink_masked(paths: Sequence[Path]) -> None:
    """起動前スキャンで潰した hardlink の **path だけ** を RunLog に 1 行残す（#1597）。

    ``_record_dropped_env``（#1598）と同型。黙って閉じると「なぜこの資料を犬が読めないのか」を
    誰も追跡できない — 犬から見ると当該ファイルは EACCES で、通常の権限エラーと区別が付かない。

    **内容は絶対に読まない・書かない。** 潰す対象は定義上 project の外の inode を指しており、
    その中身を RunLog へ写すのは本 Issue が塞ごうとしている漏洩そのものになる。

    **記録できるのは Linux（bwrap）だけ**である。macOS は SBPL の ``has-multiple-names`` が
    実行時に動的評価するので**そもそも走査を持たない**（#1597 意思決定 3）。この非対称は
    「macOS 側で記録が無い ＝ hardlink が無かった」ではないことを意味する。macOS 側で同等の
    観測が要るなら、deny された試行そのものを拾う #996（sandboxd violation の RunLog 取り込み）
    の領分である。
    """
    if not paths:
        return
    masked = sorted(str(p) for p in paths)
    runlog = current_runlog()
    if runlog is None:
        log.info("confined 子から隠した hardlink（project 外の inode を指す。#1597）: %s", ", ".join(masked))
        return
    runlog.event_sync("confined_hardlink_masked", masked=masked)


def child_env(overrides: Mapping[str, str], backend_name: str = "claude") -> dict[str, str]:
    """confined 子へ渡す env を組み立てる（``PASSTHROUGH_ENV`` で絞った host env ＋ ``overrides``）。#1598。

    ``overrides`` は enforcement が**自分で決める**値（``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME`` の
    redirect 先、``TMPDIR`` 等）。allowlist より優先する。``IN_CONTAINER_ENV`` sentinel は
    enforcement によらず必ず要る（nested confine の fail-fast 安全弁）ので**ここが立てる** —
    呼び出し側の申告に任せると、新しい enforcement が忘れても誰も気づかない。

    **``os.environ`` を起点に引き算しない。** allowlist の名前を順に引きに行く形にしてあり、
    host に何が居合わせても列挙されていない名前は構造的に子へ届かない（#1598 AC-5）。

    Claude 実行では **``CLAUDE_CODE_OAUTH_TOKEN`` が host env に無くても載る**（#2006）。doggies が所有する
    長命トークン（desktop の設定欄と同じ Keychain エントリ）を、非 confined な broker のここで
    解決して子へ渡す — 子自身は Keychain へ到達できないので、渡せるのはここだけである。
    個人設定の base URL とプロキシ（``llm.claude_base_url`` / ``llm.claude_proxy``。#242）も同じ理由でここが
    足す。host env の ``ANTHROPIC_BASE_URL`` は allowlist に無いので子へ届かない（入口は個人設定の 1 か所）。
    ``PASSTHROUGH_ENV`` の定義は**変えない**: allowlist は「host env から名前で引き継ぐもの」の
    宣言で、これはその外側から doggies 自身が足す値だから（allowlist を「値の出どころ」の一覧に
    してしまうと、#1598 が確立した「``os.environ`` を起点に引き算しない」形が濁る）。

    副作用: 落とした env の**名前**を RunLog へ 1 行残す（``_record_dropped_env``。値は残さない）。
    """
    # 関数ローカル import: ``services/llm/auth`` は module-level で本モジュールを import しており、
    # ここを module-level にすると import 順で片方が半端に初期化された状態を掴む。
    from doggies.services.llm.auth import codex_api_key_env

    if backend_name not in ("claude", "codex"):
        raise ValueError(f"unsupported backend for confined child env: {backend_name}")
    provider_auth = (
        CLAUDE_AUTH_ENV
        if backend_name == "claude"
        else tuple(name for name in LLM_AUTH_ENV if name not in CLAUDE_AUTH_ENV)
    )
    allowed = set(PASSTHROUGH_ENV) - set(LLM_AUTH_ENV) | set(provider_auth)
    kept = {name: os.environ[name] for name in PASSTHROUGH_ENV if name in allowed and name in os.environ}
    if backend_name == "claude":
        # 認証と送り先は 1 つの入口から受け取る（長命トークン #2006、個人設定の base URL とプロキシ #242）。
        # 空の値は「host の経路で上書きするための印」なので、allowlist で組むここでは名前ごと落とす。
        from doggies.services.llm.claude_endpoint import claude_launch_env

        added = claude_launch_env(kept)
        kept.update(added)
        for name in [name for name, value in added.items() if not value]:
            del kept[name]
    else:
        kept.update(codex_api_key_env())
    from doggies.services.llm.model_settings import child_models

    overrides = {IN_CONTAINER_ENV: "1", **_build_git_handoff(), **child_models(backend_name), **overrides}
    _record_dropped_env(kept, overrides)
    return {**kept, **overrides}


def _build_git_handoff() -> dict[str, str]:
    """子が読めない ``.git/`` の代わりに host の版を渡す（#3707）。取れなくても子の起動は止めない。"""
    try:
        return build_git_handoff()
    except Exception as exc:  # noqa: BLE001 — 版の取得の失敗で犬の起動を止めない
        log.warning("host の版を子へ渡せなかった（#3707）: %s: %s", type(exc).__name__, exc)
        return {}


def serialize_tool_gate_roots(read_roots: tuple[Path, ...], write_roots: tuple[Path, ...]) -> str:
    """``ConfinementPlan.read_roots`` / ``write_roots`` を ``TOOL_GATE_ROOTS_ENV`` の値へ直列化する。

    ``windows_tool_gate.run``（S2）が子の env にこの値を焼き、backend（S3）が
    ``active_tool_gate_roots`` で読み戻す。フォーマットは単純な JSON（``{"read": [...],
    "write": [...]}``、各要素は ``str(Path)``）で、それ以上の含意は持たない。
    """
    return json.dumps({"read": [str(p) for p in read_roots], "write": [str(p) for p in write_roots]})


def active_tool_gate_roots() -> tuple[tuple[Path, ...], tuple[Path, ...]] | None:
    """``TOOL_GATE_ROOTS_ENV`` から ``(read_roots, write_roots)`` を読み戻す（未設定/不正なら ``None``）。

    ``windows_tool_gate`` の子（backend、S3）が呼ぶ。env が無い（``windows-tool-gate`` 以外の
    enforcement 配下、または未 confined）なら ``None`` を返し、呼び出し側は tool gate を
    掛けない判断ができる。壊れた JSON（想定外の改変・truncation）も fail-closed で例外にせず
    ``None`` に倒す — 呼び出し側の判断は「gate 情報が無いなら gate できない」であって、ここで
    クラッシュさせる理由が無い。
    """
    raw = os.environ.get(TOOL_GATE_ROOTS_ENV)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        read_list, write_list = data["read"], data["write"]
        if not isinstance(read_list, list) or not isinstance(write_list, list):
            return None
        read_roots = tuple(Path(p) for p in read_list)
        write_roots = tuple(Path(p) for p in write_list)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
    return read_roots, write_roots


def gate_injected_dirs(
    dirs: Iterable[Path],
    dog: str,
    stage: str,
    tool_gate_roots: tuple[tuple[Path, ...], tuple[Path, ...]] | None,
) -> list[Path]:
    """backend が LLM に見せる注入物の置き場を、檻が実際に読ませる範囲に揃える（#2507。#2768 で Adapter の外へ）。

    OS で隔離する方式（Seatbelt / bwrap）では、申告していない置き場は子から読めず、``dirs`` の
    列挙の時点で空になる。windows-tool-gate は OS で隔離しないので子は置き場を読めてしまい、申告していない犬・stage
    にも skill が届く。そこで tool gate の read roots（申告から計算済み）の外にある置き場は渡さない。roots が届いて
    いない（env が無い・壊れている）windows-tool-gate の子には 1 つも渡さない（fail-closed）。隔離していない実行は
    従来どおり。外した物は名前を RunLog ``plugin_dirs_withheld`` に残す。Claude・Codex の Adapter が同じこの関数を通る。
    """
    from doggies.services.confinement.tool_gate import path_within_roots

    listed = list(dirs)
    kept, reason = listed, ""
    if tool_gate_roots is not None:
        kept = [d for d in listed if path_within_roots(str(d), d, tool_gate_roots[0])]
        reason = "outside_tool_gate_read_roots"
    elif is_confined() and active_isolation_class() == "tool-layer":
        kept, reason = [], "tool_gate_roots_unavailable"
    withheld = [d.name for d in listed if d not in kept]
    if withheld:
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "plugin_dirs_withheld", stage=stage, level="warning", dog=dog, withheld=withheld, reason=reason
            )
    return kept


def project_log_roots(project: Path, *, home: Path | None = None) -> tuple[Path, ...]:
    """自案件の実行ログだけを許可する。保存先の異常時も隔離を保って業務を続ける。"""
    from doggies.services.runlog_paths import ensure_project_logs

    try:
        return (ensure_project_logs(project, home=home).resolve(strict=True),)
    except OSError as exc:
        log.warning("案件の実行ログ領域を許可できません: %s", exc)
        return ()


def is_confined() -> bool:
    """既に confined プロセスの中（``DOGGIES_IN_CONTAINER`` が立っている）か。"""
    return bool(os.environ.get(IN_CONTAINER_ENV))


def start_auth_relay(env: Mapping[str, str], backend_name: str, *, backends: tuple[str, ...] = ("claude", "codex")):  # noqa: ANN201 - 循環 import を避ける
    """子の通常ログインの配送を始める。隔離方式に共通の入口（#2872 / #2831 / #2876）。

    経路の判定と配送は ``llm.auth_relay.start_for_child``。ここはログインがあるのに配れないとき、
    子を起動せずに理由の名前を添えて止めるだけ。
    """
    from doggies.services.llm import auth_relay

    try:
        return auth_relay.start_for_child(dict(env), backend_name, backends=backends)
    except auth_relay.StartFailed as exc:
        raise click.ClickException(
            f"{exc.label} の認証を準備できません（{exc.outcome}）。"
            f"この PC の {exc.label} のログイン状態を確認してください。"
        ) from None


def codex_home() -> Path:
    """host 側の codex 設定ディレクトリ（既定 ``~/.codex``）。

    seatbelt の profile 生成（資格情報 dir の扱い）が参照するため、confinement 側を正本とする。
    """
    return Path.home() / ".codex"


def user_skills_dir(backend_name: str, *, home: Path | None = None) -> Path:
    """host（doggies）が skill を install した user scope の ``skills/`` dir（#1518）。

    seatbelt（profile の allow / 子への symlink）と bwrap（``--ro-bind``）の両方がここを見る。

    **本番経路（``home`` 省略）は ``assets.user_skills_root`` へ委譲する**。install 先を決める式を
    confinement 側に写すと、install 先が動いたとき grant / bind だけが旧 dir を指し、子は skill 0 件の
    まま turn を完走する — #1518 が直した失敗様式そのものを、その修理で再生産することになる。
    ``home`` を渡せるのは canary が fixture の $HOME で検証するためだけの seam
    （``seatbelt.build_profile(home=)`` と同じ役割で、本番経路は渡さない）。
    """
    # 関数ローカル import: module 直下に置くと ``services.confinement`` の import に assets の
    # 依存（PyYAML 等）が丸ごと乗る（実測 +7ms）。confinement は commands/shepherd 系から
    # 起動のたびに読まれるので、その分を毎回払うことになる。import 循環は無い（assets 側の
    # confinement 参照も関数ローカル。``assets.py`` の同趣旨のコメントを参照）。
    from doggies import assets

    base = assets.user_skills_root(backend_name) if home is None else home / assets.skills_root_subdir(backend_name)
    # **必ず解決する**。profile の allow も bwrap の bind も ``ConfinementPlan.read_roots`` も、
    # 他の root はすべて解決済みで揃えてある（``can_read`` は「roots は plan 構築時に resolve 済み」を
    # 前提に ``is_relative_to`` で判定する）。ここだけ未解決だと、$HOME が symlink 配下にある環境
    # — macOS の ``/tmp`` は ``/private/tmp`` への symlink で、UAT の fixture HOME はまさにそこに建つ —
    # で **カーネルが照合しないパスを名指しした allow / bind** を書くことになる。症状は skills が
    # 読めない = #1518 そのものの再発で、しかも「allow は書いてあるのに効かない」という最も
    # 切り分けにくい形で出る（同じ正規化差の既知不具合が #1455）。
    return (base / "skills").resolve()


# ---------------------------------------------------------------------------
# Confinement seam（#939）: enforcement 非依存の dispatch と契約検証点
#
# ConfinementPlan は enforcement が「どの host path に read/write を許すか」を表す中立データ。
# 契約スイート（tests/services/confinement/test_contract.py）はこの plan に対して #869 不変則
# （兄弟・親 client を grant しない）を検証する。実プロセスは起動しないため、deny の様式
# （ENOENT / EPERM / access-denied）に依存せず「grant しない」で契約を表現できる。実行時の
# deny 挙動検証は各 enforcement 実装のテストに委ねる。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfinementPlan:
    """enforcement 非依存の confinement 計画（seam が生成する中立データ）。

    実 enforcement（seatbelt profile / bwrap bind / windows ACL）が何であるかに依存せず、
    「confined プロセスが何を read/write できるか」を ``can_read`` / ``can_write`` の述語として
    表す。契約スイートはこの述語に対して #869 不変則を検証する。

    ``read_roots`` / ``write_roots`` はいずれも **allowlist**（grant する集合。列挙されていない
    ものは読めない・書けない）。read 側に ``read_mode`` という切り替えが**あった**が、#1544 で
    seatbelt が ``(deny default)`` へ反転して bwrap / windows（bind・ACL）と合流した結果、
    ``"denylist"``（列挙し忘れたものが既定で読める fail-open 姿勢）を選ぶ enforcement が 1 つも
    残らなかったため #1625 で除去した。**新しい enforcement で allow-default を採りたくなったら、
    まず #1544 の経緯を読むこと。**

    **plan は doggies 固有の grant だけを表し、OS baseline（``/usr`` 等）は表さない**（#1641）。
    したがって ``can_read("/usr/lib/...")`` が ``False`` を返すのは**バグではない** — confined
    プロセスは実際には読める（bwrap の ``_base_system_args()`` が ``/usr`` を ro-bind し、
    seatbelt の vendored base policy が同等を allow する）。契約スイートが検証するのは
    「兄弟テナント・資格情報 dir を grant しないこと」であって「OS の実行環境を数え上げること」
    ではないので、baseline をここへ足す必要は無い。
    """

    project: Path
    read_roots: tuple[Path, ...]
    write_roots: tuple[Path, ...]
    settings_scrubbed: bool
    grants_egress_credential: bool

    def can_read(self, path: str | Path) -> bool:
        """confined プロセスが ``path`` を読めるか（read は常に allowlist）。"""
        # roots は plan 構築時に resolve 済み（各 enforcement とも）。permissions.py と同じ
        # is_relative_to 慣用で「配下か」を判定する。
        p = Path(path).resolve()
        return any(p.is_relative_to(r) for r in self.read_roots)

    def can_write(self, path: str | Path) -> bool:
        """confined プロセスが ``path`` に書けるか（write は常に allowlist）。"""
        p = Path(path).resolve()
        return any(p.is_relative_to(r) for r in self.write_roots)


@runtime_checkable
class ConfinedWorker(Protocol):
    """persistent worker の中立ハンドル。各方式の停止規律は実装に閉じる。"""

    @property
    def name(self) -> str: ...

    async def astop(self) -> None: ...

    async def kill(self) -> None: ...

    async def wait(self) -> int: ...


@dataclass(frozen=True)
class Enforcement:
    """confinement 実装の dispatch エントリ。

    run と launch の対応可否は独立で、未対応は None とする。plan は許可資源を宣言する。
    child_owns_user_scope は子自身が user scope へ書き、CLI がそこから読むかを示す。
    isolation_class は実効境界を示す。seatbelt/bwrap は os-kernel、windows-tool-gate は
    tool-layer であり、直接ファイルツールだけを検査する。Bash・任意実行の OS 隔離は保証しない。
    """

    name: str
    plan: Callable[..., ConfinementPlan]
    run: Callable[..., int] | None = None
    launch: Callable[..., Awaitable[ConfinedWorker]] | None = None
    # 子が user scope へ **書けて、かつ子の CLI がそこから読む** なら True（両方成り立つ場合のみ）。
    child_owns_user_scope: bool = False
    isolation_class: str = "os-kernel"
    # 会話に紐づく session tmp を host 側で引く口（#2451）。``run`` が ``conversation_id`` で使う dir と
    # **同じ**ものを返す（子の ``TMPDIR`` はここに向く）。host が turn の間に子と封筒（``tools/{id}/``）を
    # やり取りするために使う。会話ごとの session tmp を持たない enforcement は ``None``（中継は無い）。
    session_tmp: Callable[[str], Path] | None = None


_ENFORCEMENTS: dict[str, Enforcement] = {}


def register_enforcement(enforcement: Enforcement) -> None:
    """enforcement を dispatch と契約スイートに登録する。"""
    _ENFORCEMENTS[enforcement.name] = enforcement


def enforcements() -> dict[str, Enforcement]:
    """登録済み enforcement の読み取りビュー（契約スイートが iterate する）。"""
    return dict(_ENFORCEMENTS)


_DEFAULT_ENFORCEMENT_BY_PLATFORM: dict[str, str] = {
    "darwin": "seatbelt",
    "linux": "bwrap",
    # Windows は tool 層ゲートを既定とする。
    "win32": "windows-tool-gate",
}


def active_enforcement_name() -> str:
    """有効な方式名を env または OS 既定から選ぶ。

    Windows は windows-tool-gate、macOS は seatbelt、Linux は bwrap。
    未対応 platform は実行せず例外にする。明示指定の解決は _resolve_enforcement が検証する。
    """
    override = os.environ.get(CONFINEMENT_ENV)
    if override:
        return override
    default = _DEFAULT_ENFORCEMENT_BY_PLATFORM.get(sys.platform)
    if default is None:
        raise click.ClickException(
            f"{sys.platform!r} 向けの既定 confinement enforcement がありません。"
            f"DOGGIES_CONFINEMENT を明示指定してください（利用可能: {sorted(_ENFORCEMENTS)}）。"
        )
    return default


def active_isolation_class() -> str:
    """現在有効な enforcement の ``isolation_class``（``os-kernel`` / ``tool-layer``）。取得不能なら ``"unknown"``。

    RunLog ``tool_scope`` に「OS 隔離か tool 層か」を正直に載せるために backend（claude/codex）が呼ぶ
    （#1790 S3）。``active_enforcement_name()`` は未対応 platform で ``click.ClickException`` を投げ、名前が
    未登録のこともあるので、いずれも ``"unknown"`` へ倒す（記録専用経路をクラッシュさせない）。
    ``is_confined()`` と同じく confinement が単一所有し、backend ごとに導出を複製しない
    （2 backend で逐語重複していたのを集約。#1790 S4 品質パス）。
    """
    try:
        enforcement = _ENFORCEMENTS.get(active_enforcement_name())
    except click.ClickException:
        return "unknown"
    return enforcement.isolation_class if enforcement is not None else "unknown"


def _resolve_enforcement(name: str | None) -> Enforcement:
    resolved = name or active_enforcement_name()
    enforcement = _ENFORCEMENTS.get(resolved)
    if enforcement is None:
        # fail-closed: 未知の enforcement では実行しない（unsandboxed に落とさない）。
        raise click.ClickException(f"未知の confinement enforcement: {resolved!r}（利用可能: {sorted(_ENFORCEMENTS)}）")
    return enforcement


def conversation_session_tmp(conversation_id: str, *, enforcement: str | None = None) -> Path | None:
    """有効な enforcement が ``conversation_id`` の run で使う session tmp（#2451）。持たない enforcement は ``None``。

    ``run_confined(conversation_id=…)`` が子に向ける ``TMPDIR`` と同じ dir。host はここの ``tools/`` で
    檻の中の犬からの道具の依頼（封筒）を受ける（``services/tool_relay``）。
    """
    resolved = _resolve_enforcement(enforcement)
    return resolved.session_tmp(conversation_id) if resolved.session_tmp is not None else None


def child_owns_user_scope() -> bool:
    """現在有効な enforcement の ``Enforcement.child_owns_user_scope``（#1565）。

    confined 子プロセス自身から呼ばれる（``assets.install_user_skills`` の guard）。子は plan を
    再構成しないので、判定材料は ``active_enforcement_name()`` が読む env
    （``DOGGIES_CONFINEMENT``。seatbelt/bwrap は ``os.environ`` を引き継ぐので host の指定が届く）
    と ``sys.platform``（子も同じ OS で走る）だけで足りる。

    解決できない場合（未知の enforcement 名 / 既定を持たない platform）は ``False`` に倒す。
    ここは read-only な問い合わせなので ``run_confined`` のように fail-closed で例外を投げず、
    「user scope へ書かない」安全側（本 Issue の crash が起きない側）を選ぶ。
    """
    try:
        return _resolve_enforcement(None).child_owns_user_scope
    except click.ClickException as exc:
        # 未知の enforcement 名（env の typo 等）/ 既定を持たない platform。安全側（skip）に
        # 倒すと skills が入らないまま静かに動くので、「なぜ install されなかったか」を
        # 辿れるよう警告だけは残す。
        log.warning("confinement enforcement を解決できません: %s", exc)
        return False


def run_confined(
    argv: list[str],
    *,
    project_dir: str | Path,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    hydrate_globs: tuple[str, ...] = (),
    image: str | None = None,
    enforcement: str | None = None,
    conversation_id: str | None = None,
    bind_roots: tuple[Path, ...] = (),
) -> int:
    """compute stage を隔離環境で同期実行し exit code を返す（enforcement 非依存の入口）。

    ``bind_roots`` は **利用者が承認した、project の外の rw root**（#2442。``services/bind_consent`` が
    project 設定の ``plugins.*.bind`` と ``~/.doggies/config/binds.json`` の承認と縛りから決めた path）。
    ``tool_roots``（read+exec）とは別の種類の grant で、project と同じく read + write を開ける。各
    enforcement は plan の ``read_roots`` / ``write_roots`` の両方に載せる（宣言と実装を同じ元から導く）。

    既定 enforcement は ``sys.platform`` から選ばれる OS ネイティブ実装（darwin→seatbelt /
    linux→bwrap / win32→windows-tool-gate。同期 one-shot を持たない enforcement（``run is None``）は
    ここで集中的に弾く（``launch_confined`` の既存パターンと同型）。

    ``tool_roots`` は **verb が「confined 子がこの managed tool を読んで exec する」と申告する
    root**（#1733）。read + exec を grant し、**write は grant しない**（子が tool を改竄して
    以後の run を汚す経路を塞いだまま）。verb 固有の資源なので seam は集合を運ぶだけで中身を
    知らず、grant の形（SBPL allow / ro-bind / ACL）は各 enforcement が決める（ADR
    ``20260702`` §重複と集約の posture の軸 C）。

    **なぜ seam を通すのか**: grant（``read_roots``）と env 注入（``PATH`` / ``NODE_PATH``）が
    独立に保守されていたため、confined 化した verb が自分の tool を読めずターンごと落ちた
    （#1733。``~/.doggies/deck-tools/node/bin/node`` の stat が EPERM）。verb が使う資源は
    verb が 1 度宣言し、grant と env がその同じ宣言から導出される形にする。

    ``hydrate_globs`` / ``image``（OneDrive hydration・compute image 選択）は中立契約の必須要素
    ではない任意 pass-through。現在登録済みの ``run`` 実装（seatbelt/bwrap/windows-tool-gate）
    はいずれも ``**_kwargs`` で受けて無視する（host FS 直読みで hydration 不要・image 概念が無いため）。
    呼び出し側（lead.py/listen.py）は enforcement を意識せず常にこれらを渡せる。

    ``conversation_id`` は**複数ターンにまたがる会話の識別子**（#1662）。渡すと session tmp が
    その会話に紐づいて再利用され、**run をまたいで LLM CLI の session state が残る**。省略時は
    従来どおり run ごとに作って捨てる。

    **なぜ要るか**: LLM CLI の session state（``--resume`` が読む ``projects/*.jsonl``）は
    ``$CLAUDE_CONFIG_DIR`` = ``{session_tmp}/doggies-claude-home`` に住む（#987 が write-deny を
    避けるため逃がした先）。session tmp は run ごとに作られ ``finally`` で破棄されるので（#1552）、
    **素の ``run_confined`` を 2 回呼ぶと 2 ターン目の resume が state を見つけられない**
    （2026-08-07 実測: 1 ターン目の state は config home 配下に書かれ、実 ``~/.claude`` は増えない）。

    **#1552 の不変則を壊さない**。#1552 が潰したのは「全 run・全クライアントが単一の固定名
    ディレクトリを共有する」状態で、ここが共有するのは**同一 ``conversation_id`` の連続ターン間**
    だけである。異なる会話・異なる project は引き続き別ディレクトリになる。

    **寿命の代償**: 会話の終了を CLI 側は知らないので、``conversation_id`` 付きの session tmp は
    ``finally`` で消せず**孤児として残る**（desktop 停止時の ``run-*`` 残置と同型の、意図された通常経路）。
    seatbelt はそれを OS が掃除しない ``~/.doggies/conversations`` に置く（#2610）。
    """
    resolved = _resolve_enforcement(enforcement)
    if resolved.run is None:
        raise click.ClickException(f"enforcement {resolved.name!r} は同期実行（one-shot）を未サポートです。")
    return resolved.run(
        argv,
        project_dir=project_dir,
        backend_name=backend_name,
        tool_roots=tool_roots,
        hydrate_globs=hydrate_globs,
        image=image,
        conversation_id=conversation_id,
        bind_roots=bind_roots,
    )


def confined_stderr_tail(*, lines: int | None = None) -> str:
    """走っている RunLog に残る confined 子の stderr 末尾（#2078）。

    ``run_confined`` の戻り値は exit code だけ（seam の API はここで広げない）なので、失敗
    メッセージを組み立てる呼び出し側（``shepherd`` の ``confined_failure_message``）は真因を
    これで読み戻す。**犬のコマンド層が enforcement のサブモジュールを直接 import しなくて済む
    ように**、唯一の入口であるこの seam から出す。RunLog が無い経路では「空だった」という事実
    （``child_stderr.EMPTY_STDERR``）が返る — そこでは tee の素通り側だけが成立していて、
    失敗理由は端末（desktop ではアプリログ）に出ている。
    """
    from doggies.services.confinement import child_stderr

    return child_stderr.stderr_tail() if lines is None else child_stderr.stderr_tail(lines=lines)


async def launch_confined(
    argv: list[str],
    *,
    project_dir: str | Path,
    name: str,
    session_dir: str | Path | None = None,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    hydrate_globs: tuple[str, ...] = (),
    image: str | None = None,
    enforcement: str | None = None,
) -> ConfinedWorker:
    """persistent worker を起動し、停止 API を持つハンドルを返す。

    呼び出し側は run_confined と同じ方式選択に従う。launch を持たない方式は拒否する。
    tool_roots の意味は run_confined の契約に従う。
    session_dir は Windows の graceful stop センチネルを置く場所で、呼び出し側が渡す。
    """
    resolved = _resolve_enforcement(enforcement)
    if resolved.launch is None:
        raise click.ClickException(f"enforcement {resolved.name!r} は persistent worker（listen）を未サポートです。")
    from doggies.services.llm.effort import effort_cli_args

    if "--effort" not in argv:
        argv = [*argv, *effort_cli_args()]
    return await resolved.launch(
        argv,
        project_dir=project_dir,
        name=name,
        session_dir=session_dir,
        backend_name=backend_name,
        tool_roots=tool_roots,
        hydrate_globs=hydrate_globs,
        image=image,
    )


def reexec_confined(
    argv: list[str],
    *,
    project_dir: str | Path,
    backend_name: str = "claude",
    tool_roots: tuple[Path, ...] = (),
    hydrate_globs: tuple[str, ...] = (),
    image: str | None = None,
    enforcement: str | None = None,
    conversation_id: str | None = None,
    bind_roots: tuple[Path, ...] = (),
) -> int | None:
    """まだ confined でなければ自分を confined 再実行して exit code を返す（#1494）。

    既に confined の中なら ``None`` を返し、呼び出し側はそのまま in-process で続行する。
    ``shepherd lead`` / ``shepherd post-meeting-minutes`` がそれぞれ手書きしていた
    「``is_confined()`` を見て host 経路なら ``run_confined``、中なら in-process」という定型を
    1 箇所に寄せたもの。犬ごとの confined 化（#1492）を「CLI 入口でこれを呼ぶ」だけの差分で
    済ませるための足場である。

    ``argv`` は confined 子として起動する ``doggies`` サブコマンド（``["husky", "chat", ...]``
    のように ``doggies`` を除いた形）。project の位置には ``PROJECT_PLACEHOLDER`` を焼き、
    enforcement が実行時に実パスへ読み替える。子は再実行時に ``IN_CONTAINER_ENV`` が立った
    環境で走るため、同じ入口へ再入しても ``None`` が返って in-process へ落ちる（無限再帰しない）。

    ``conversation_id`` は複数ターンにまたがる対話 verb（``shepherd correct`` 等）が渡す
    （#1662）。``tool_roots`` は verb が申告する managed tool root（#1733）。意味は
    ``run_confined`` の docstring が正本。
    """
    if is_confined():
        return None
    from doggies.services.llm.effort import effort_cli_args

    if "--effort" not in argv:
        argv = [*argv, *effort_cli_args()]
    return run_confined(
        argv,
        project_dir=project_dir,
        backend_name=backend_name,
        tool_roots=tool_roots,
        hydrate_globs=hydrate_globs,
        image=image,
        enforcement=enforcement,
        conversation_id=conversation_id,
        bind_roots=bind_roots,
    )


# macOS Seatbelt / Linux bwrap / Windows enforcement は各モジュール自身が import 時に自己登録する
# register_enforcement(enforcement()) 呼び出しは seatbelt.py / bwrap.py / windows_tool_gate.py の末尾にある。
# ここは import して module 実行をトリガーするだけの bare import（属性アクセスしないため、
# どれが import の起点でも相互参照で AttributeError にならない。#958）。
from doggies.services.confinement import seatbelt  # noqa: F401,E402
from doggies.services.confinement import bwrap  # noqa: F401,E402
from doggies.services.confinement import windows_tool_gate  # noqa: F401,E402
