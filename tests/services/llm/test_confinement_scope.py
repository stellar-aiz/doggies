"""どの LLM 実行経路が confined でどれが未 confined かを、コードで固定する（#1494）。

#1492 で「LLM を回す 25 stage のうち confined は 3 つだけ」と判明した。ADR
（``20260702_agent-execution-os-native-sandbox.md``）は「呼び出し側（lead / correct /
post_meeting / listen broker）は無改修」と書いており、**読むと全部 confined に見えるが実際は
3 経路だけ**という乖離が生じていた（``shepherd correct`` は #1277 の書き直しで confinement を
落とした regression）。この乖離が残る限り、新しい犬・新しい verb が無自覚に未 confined で
増え続ける — 実際 schnauzer は #944 より後に生まれ、どこにも追跡されないまま未 confined
で本番運用されている。

そこで ``resolve_backend``（= ``services.llm.factory.resolve``）を呼ぶモジュールを AST で列挙し、
下のレジストリと**完全一致**を要求する。新しい経路を足すとここが落ち、レジストリへの追記
（＝ confined 化したのか、意図的に未 confined を受容したのかの明示）を強制できる。#1484 で
入れた ``test_stage_tool_scope.py`` と同型の「語彙をコードで固定する」テストである。

粒度はモジュール単位。1 モジュールが confined 経路と未 confined 経路の両方から呼ばれる実例が
あるため（``shepherd/backends.py``）、状態は 3 値（``always`` / ``partial`` / ``never``）で持つ。
2 値に丸めると、まさにこのテストが潰そうとしている「読むと confined に見える」乖離を自ら作る。

## 判定手段の選択と、偽陽性の扱い（#1661 / AC-8）

候補は 3 つあった — (a) AST 走査 / (b) 明示的な登録表 / (c) 実起動して RunLog の
``tool_scope.confined`` を読む。**採用は (a)+(b) の組**（AST で母集合を発見し、分類だけを人が
表に書く）。(c) は毎回 LLM ターンの費用が出るので日常 CI に置けず、(b) 単独では
「表に書き忘れた経路」がそのまま不可視になる — 本 Issue が潰そうとしている失敗様式そのもの。

**(a) を「呼び出しの禁止」でなく「母集合の発見」に使うのが要点。** #1640 は同じ AST 走査を
「静的到達を禁じる」向きに使おうとして、静的到達 242 件 vs 呼び出し到達 24 件（≒ 9 割が
偽陽性）で却下されている。本ファイルの走査は**推移到達（import graph の閉包）ではなく、
特定シンボルの直接 import / 直接参照**だけを見るので、偽陽性は構造的に出ない。

2026-08-07 の実測（``main`` = ``90fc15c8``）:

| 走査 | 件数 | 手検証との差 |
|---|---|---|
| ``services.llm.factory`` へ推移到達する ``commands/`` モジュール（#1640 型） | 25 | 偽陽性 16（64%） |
| ``services.llm.factory.resolve`` を直接 import するモジュール（本ファイル） | 9 | 偽陽性 0 |
| confinement seam の入口関数を直接参照するモジュール（本ファイル） | 4 | 偽陽性 0 |

偽陽性が 0 なのは「宣言を読むだけで、そこから何が呼べるかを推論しない」ため。docstring・
コメント中の関数名は AST に node を作らないので拾わない（実測で確認済み）。逆に**偽陰性**は
残る: confinement を掛けるのが呼び出し元で、当該モジュール自身は何も参照しない形（例:
既存の gateway に argv 分岐を 1 本足して別の犬を confined 化する）は構造として見えない。
その分は ``Entrypoint.confined`` の分類（人の宣言）が担う。

なお、#1661 起票時の実測が「confined 3 件」だったのは ``grep 'run_confined('`` が
``shepherd/post_meeting.py`` の ``asyncio.to_thread(confinement.run_confined, …)``
（呼び出し構文ではなく関数オブジェクトの受け渡し）を落としていたため。AST 参照走査では 4 件
出る。これは静的走査が grep より**厳密**な側の実例である。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import pytest

import doggies


PACKAGE_ROOT = Path(doggies.__file__).parent
COMMANDS_ROOT = PACKAGE_ROOT / "commands"
# seam の実装そのもの（定義側）は走査対象から外す。ここを数えると常に自分を見つける。
CONFINEMENT_PACKAGE = PACKAGE_ROOT / "services" / "confinement"

# ``resolve_backend`` の正体。各犬は ``from doggies.services.llm.factory import resolve as
# resolve_backend`` の形で取り込む（別名を付けても import 元は必ずここ）。
_FACTORY_MODULE = "doggies.services.llm.factory"
_FACTORY_FUNCTION = "resolve"

# 同じ原因の未 confined 行は文面もそのまま共有する（同じ文字列になっていれば、#1492 の
# チェックリストとの突合が目で済む）。**かつてもう 1 つ ``_PLACEHOLDER_944_UNFINISHED``
# （「#944 が未完」）があったが、#1668 の着地で消費者が 0 になり
# 削除した**（#1674 AC-9 の決定どおり #1673 で削除。module-level 定数なので ruff は拾わない）。
# 同じく ``_BORN_AFTER_944``（「#944 より後に生まれ、どの placeholder にも載らなかった」）も、最後の消費者
# ``schnauzer/adapters.py`` が #2320 で消えたので削除した。


@dataclass(frozen=True)
class Entrypoint:
    """1 つの LLM 実行経路（``commands/`` 配下のモジュール）の confinement 状態。

    ``confined``:
      - ``"always"``: このモジュールが backend を起こすとき、常に confined プロセスの中にいる
      - ``"partial"``: confined 経路と未 confined 経路の両方から呼ばれる（呼び出し元による）
      - ``"never"``: 常に host の FS 全権で走る

    完全に confined でない行は、どれも「意図的に受け入れた」ものに限る。``reason`` に「意図的」で
    ある旨と根拠を書く（#3352）。以前は「未着手（pending。追跡 issue を書く）」の状態もあったが、
    #3352 で該当が 0 件になったので消した。直す予定のある未 confined の経路を足すことになったら、
    その時に追跡先と一緒に状態を戻す。
    """

    confined: Literal["always", "partial", "never"]
    reason: str


# ``resolve_backend`` を呼ぶ全モジュール（AST 走査の結果と完全一致することをテストが保証する）。
LLM_ENTRYPOINTS: dict[str, Entrypoint] = {
    "shepherd/lead.py": Entrypoint(
        "always",
        "host 経路（``_run_lead_in_container``）が run_confined で自分を再実行し、backend を起こす "
        "``_run_lead_compute`` は confined 子の中でしか走らない。#935 epic S1a で確立",
    ),
    "shepherd/backends.py": Entrypoint(
        "partial",
        "shepherd の stage→backend 変換（#1347。post-meeting も #2254 でここへ寄せた）。利用者が使う経路"
        "（listen worker の launch_confined、会議直後・作り直し・取り込み・Zoom 参加後の "
        "generate_minutes_confined）はすべて confined（#3352）。内部用コマンド（``shepherd "
        "post-meeting-minutes``、``shepherd listen-worker --chat-only``）を開発者が手で直接実行した場合"
        "だけ未 confined で、これは意図的な受容（利用者の経路ではない。``doggies doctor`` と同じ線引き。"
        "#3352 の決定）",
    ),
    "edit_turn.py": Entrypoint(
        "always",
        "``shepherd correct`` / ``doberman reframe`` の犬非依存な共有ランナー（#1872 → #1947 で "
        "``commands/`` 直下へ）。backend を起こす ``run_edit_turn`` は両 verb の入口 "
        "（``shepherd/correct.run_correct`` / ``doberman/reframe.run_reframe``）が "
        "``reexec_confined`` で自分自身を confined 再実行した子の中でしか走らない（#1662）。"
        "**会話に紐づく session tmp**（``conversation_id=correct::{project}::{議事録の相対パス}`` / "
        "``reframe::{project}``）を使うのが特徴で、run ごとに破棄すると 2 ターン目の ``--resume`` が "
        "LLM CLI の session state を失う。``resume_session_id`` を会話 ID にしてはならない（#1662 の"
        "実測で棄却）: 1 ターン目は ``None`` なので state の保存先と探索先がずれ、2 ターン目が "
        "``No conversation found with session ID`` で落ちる",
    ),
    "shepherd/doctor.py": Entrypoint(
        "never",
        "未 confined（意図的）。``doggies doctor`` は犬ではなく、開発者が自分の権限で動かす CLI 専用の道具"
        "（desktop に実行する UI は無い）。project をまたいで RunLog を読むのが仕事なので、檻に通さない。"
        "``doggies doctor shepherd`` は read_only stage だが、Codex ではその宣言が shell に適用されない"
        "（``docs/history/20261119_codex-no-own-sandbox.md``）。2026-11-19 の決定",
    ),
    "doberman/chat.py": Entrypoint(
        "always", "Doberman-owned confined persistent conversation; project+dog+key identity"
    ),
    "husky/chat.py": Entrypoint(
        "always",
        "``run_chat`` が ``reexec_confined`` で自分自身を confined 再実行する（#2684。``chat`` の後継）。"
        "``conversation_id=husky-session::{project}::{session_key}`` で session tmp を**会話ごと**に分け、"
        "子は鍵（``session_lock``）を寿命で持ち、backend を開いたまま stdin の JSON 行で複数ターン回す",
    ),
    "chat_title.py": Entrypoint(
        "always",
        "継続対話セッションのタイトル生成（#1963）。``generate`` は "
        "``husky/chat``（#2684）/ ``edit_turn.run_edit_turn`` からだけ呼ばれ、いずれも入口 verb が "
        "``reexec_confined`` で自分自身を confined 再実行した子の中でしか走らない。本体ターンと同じ "
        "session tmp（``$CLAUDE_CONFIG_DIR``）を使う。edit_turn は本体ターンの**前**に直列、"
        "session は最初の答えの**後**に並走（別 session_id なので会話には混ざらない）",
    ),
    "project_restructure.py": Entrypoint(
        "always",
        "``project import --restructure`` の整理プラン生成（#1906）。``run_plan`` が "
        "``reexec_confined`` で内部サブコマンド ``project restructure-plan`` として自分を再実行し、"
        "backend を起こす ``_compute_plan`` は confined 子の中でしか走らない。**``import`` 全体を "
        "confined 化することはできない**（confined 子の write_roots は ``(project, session_tmp)`` "
        "なので ``~/.doggies/config/projects.json`` への登録が必ず落ちる）。そのため LLM を回す相"
        "だけを内部サブコマンドへ切り出してある。適用相（承認済み項目の rename）は LLM を呼ばない"
        "純 Python なので host で走る",
    ),
    "doberman/digest.py": Entrypoint(
        "always",
        "未確認議事録の要点の書き出し（#2669）。``write_digests`` は ``reframe`` の ``turn_prompt`` からだけ"
        "呼ばれ、``run_reframe`` が ``reexec_confined`` で再実行した子の中でしか走らない。ツールを持たない "
        "stage で、本体ターンの**前**に束ごとの CLI を並列に立てる",
    ),
    "doberman/minutes_tags.py": Entrypoint(
        "always",
        "議事録のメタデータの補完（#3206）。``run_tags`` は ``run_patrol`` を入口とするコマンド（``patrol``・``tag``）"
        "と ``patrol --all``（#3489）からだけ呼ばれ、LLM を呼ぶときは "
        "``run_patrol``・``patrol_all.run_all`` が ``reexec_confined`` で再実行した子の中でしか走らない。"
        "ツールを持たない stage を "
        "議事録 1 件につき 1 回、並列に呼ぶ",
    ),
    "doberman/work_tags.py": Entrypoint(
        "always",
        "作業のメタデータ（#3210）。``run_tags`` は ``run_patrol`` を入口とするコマンド（``patrol``・``tag``）"
        "の ``--target work`` と ``patrol --all``（#3489）からだけ呼ばれ、LLM を呼ぶときは "
        "``run_patrol``・``patrol_all.run_all`` が ``reexec_confined`` で再実行した子の中でしか走らない。"
        "ツールを持たない stage を "
        "作業 1 つにつき 1 回、並列に呼ぶ",
    ),
    "doberman/data_tags.py": Entrypoint(
        "always",
        "データのメタデータ（#3212）。``run_tags`` は ``run_patrol`` を入口とするコマンド（``patrol``・``tag``）"
        "の ``--target data`` と ``patrol --all``（#3489）からだけ呼ばれ、LLM を呼ぶときは "
        "``run_patrol``・``patrol_all.run_all`` が ``reexec_confined`` で再実行した子の中でしか走らない。"
        "ツールを持たない stage を "
        "データ 1 件につき 1 回、並列に呼ぶ",
    ),
    "doberman/bury.py": Entrypoint(
        "always",
        "MAINTENANCE.md による振り分けの判断（#3393）。``judge`` は ``patrol`` の議事録・データの段（``--all`` が"
        "繰り返すときを含む、#3489）からだけ呼ばれ、``is_confined`` でないときは LLM を呼ばない（``run_patrol``・"
        "``patrol_all.run_all`` が ``reexec_confined`` で再実行した子の中でだけ"
        "走る）。ツールを持たない stage を 1 件につき 1 回、並列に呼ぶ",
    ),
    "doberman/track.py": Entrypoint(
        "always",
        "会話の記録から探し方の候補を探す段（#3551）。``run_child`` は ``patrol --all-target track`` からだけ呼ばれ、"
        "``run_on_host``（``patrol_all.run_all`` の最後）が ``reexec_confined`` で再実行した子の中でしか走らない。"
        "ツールを持たない stage を 1 回だけ呼ぶ",
    ),
}


# confinement seam の**入口関数**。ここを参照するモジュールが「confinement を掛ける側」。
_SEAM_ENTRY_FUNCTIONS = frozenset({"run_confined", "launch_confined", "reexec_confined"})

# confinement を掛けている全モジュール（AST 走査の結果と完全一致することをテストが保証する）。
#
# ``LLM_ENTRYPOINTS`` とは**別の集合**である。confinement を掛けるモジュール（post_meeting.py）と
# 掛けられた先で backend を起こすモジュール（adapters.py）は一致しないので、片方だけを固定しても
# 「confined な経路の一覧」にはならない（#1661 / AC-2）。
CONFINEMENT_GATEWAYS: dict[str, str] = {
    "shepherd/lead.py": (
        "``_run_lead_in_container`` が ``run_confined`` で自分自身を再実行し、compute は confined 子の中だけ。"
        "#935 epic S1a で確立した最初の経路"
    ),
    "shepherd/listen.py": "listen worker（meeting agent）を ``launch_confined`` で常駐させる",
    "shepherd/correct.py": (
        "``run_correct`` が ``reexec_confined`` で自分自身を再実行する（#1662）。"
        "**継続対話で初めて confined になった経路**で、``conversation_id`` を渡して session tmp を"
        "会話ごとに保つ（他の 4 経路は one-shot なので run ごとの session tmp で足りる）"
    ),
    "doberman/chat.py": (
        "``run_reframe`` が ``reexec_confined`` で自分自身を再実行する（#1872 → #1947 で doberman へ）。"
        "``correct`` と同じ "
        "``conversation_id`` 付きの継続対話（``reframe::{project}``。文脈メンテは project ごとに 1 会話）。"
        "編集対象の ``0_KeyContext/`` は project(rw) の内側なので追加 root は要らない"
    ),
    "husky/chat.py": (
        "``run_chat`` が ``reexec_confined`` で自分自身を再実行する（#2684）。preflight・"
        "tool roots・bind で檻を組み、``conversation_id`` を**会話ごと**（``husky-session::{project}::{K}``）に"
        "する。**子が会話の寿命で生き続ける最初の husky 経路**（listen worker と同じく長寿命 foreground）で、"
        "stdin の JSON 行で複数ターンを受ける"
    ),
    "project_restructure.py": (
        "``run_plan`` が ``reexec_confined`` で ``project restructure-plan`` として自分を再実行する（#1906）。"
        "**犬ではない実行主体（``doggies project`` サーフェス）で初めて confined になった経路**であり、"
        "かつ**コマンド全体ではなく相の一部だけを confined 子へ出す**唯一の経路でもある — レジストリ"
        "（``~/.doggies/config/projects.json``）への書き込みは confined 子の write_roots の外なので、"
        "``import`` 全体は confined 化できない。整理プランは project 内の sidecar "
        "（``.doggies/restructure/plan.json``）で host へ返す（``shepherd lead`` の決定論 sidecar と同型）"
    ),
    "shepherd/post_meeting.py": (
        "``generate_minutes_confined`` が ``asyncio.to_thread(confinement.run_confined, …)`` で議事録生成を "
        "confined 子へ出す。**呼び出し構文ではなく関数オブジェクトの受け渡し**なので "
        "``grep 'run_confined('`` には映らない（#1661 の起票時実測が 3 件だったのはこれを落としたため）"
    ),
    "shepherd/post_meeting_diagram.py": (
        "会議の図解（#2540）を ``generate_meeting_diagram_confined`` が議事録と同じ形で別の confined 子"
        "（``post-meeting-diagram``）へ出し、子の入口 ``run_post_meeting_diagram`` は host で直接叩かれても "
        "``reexec_confined`` で檻の中へ入り直す（#2995 で ``post_meeting.py`` から分離）"
    ),
    "doberman/patrol.py": (
        "``run_patrol`` が ``reexec_confined`` で自分自身を再実行する（#3206）。一発実行なので "
        "``conversation_id`` は渡さない。補完する議事録が無い・``--limit 0`` のときは子を起こさず host で目次だけを"
        "作る（``project_restructure.run_plan`` と同じ形）。書き込み先の議事録と確認台帳は project(rw) の内側"
    ),
    "doberman/patrol_all.py": (
        "``run_all`` が対象ごとに ``reexec_confined`` で ``doberman patrol --all-target`` として自分を再実行し、"
        "子の中で ``patrol`` の段を 200 件ずつ繰り返す（#3489）。一発実行なので ``conversation_id`` は渡さない。"
        "LLM の要らない対象は子を起こさず host で移動と目次だけを行う。子の結果は project(rw) の内側の台帳 "
        "``.doggies/doberman/patrol.json`` で host へ返す"
    ),
    "doberman/track.py": (
        "``run_on_host`` が自動整備の結果を出した後に ``reexec_confined`` で ``doberman patrol --all-target track`` "
        "として自分を再実行し、子の中で LLM を 1 回呼ぶ（#3551）。一発実行なので ``conversation_id`` は渡さない。"
        "会話が増えていない・少ないときは子を起こさない。子が読むのは project の内側の会話の記録で、結果は "
        "project(rw) の内側の ``.doggies/doberman/track.json`` に書く"
    ),
}


# gateway ごとの**実 sandbox smoke**（#2145 A-1）。``CONFINEMENT_GATEWAYS`` と完全一致させる。
#
# ``CONFINEMENT_GATEWAYS`` は confinement の**出入口**を固定するが、gateway の**内側**で何が走るかは
# 見ない。#2145 は登録済みの ``husky/chat.py`` の内側に増えた file 操作が、profile と両立せずに
# 本番で EPERM 落ちした（confined 下 EPERM の 5 例目）。そこで各 gateway に「verb の入口を実 sandbox
# で LLM の直前まで走らせる canary」の check id を持たせる（``docs/history/20260924_confined-eperm-class.md``）。
#
# - ``int``: その gateway を smoke する canary の check id（``test_canary.RUNTIME_CHECKS`` に実在すること）
# - ``(disposition, reason)``: まだ smoke が無い。``pending`` は追跡 issue を、``accepted`` は
#   「意図的」である旨と根拠を理由に書く（``Entrypoint.reason`` と同じ流儀）。**``pending`` の行が、
#   この class の再発を受容している範囲の明示を兼ねる**
SMOKE_TRACKING_ISSUE = "#2266"
_SMOKE_PENDING = ("pending", f"未 smoke。{SMOKE_TRACKING_ISSUE} で追跡")

GATEWAY_SMOKES: dict[str, int | tuple[Literal["pending", "accepted"], str]] = {
    "husky/chat.py": 23,
    "shepherd/lead.py": _SMOKE_PENDING,
    "shepherd/listen.py": _SMOKE_PENDING,
    "shepherd/correct.py": _SMOKE_PENDING,
    "shepherd/post_meeting.py": _SMOKE_PENDING,
    "shepherd/post_meeting_diagram.py": _SMOKE_PENDING,
    "doberman/chat.py": _SMOKE_PENDING,
    "project_restructure.py": _SMOKE_PENDING,
    "doberman/patrol.py": _SMOKE_PENDING,
    "doberman/patrol_all.py": _SMOKE_PENDING,
    "doberman/track.py": _SMOKE_PENDING,
}

MACOS_CI_WORKFLOW = PACKAGE_ROOT.parents[1] / ".github" / "workflows" / "macos-ci.yml"


def _module_key(path: Path) -> str:
    return path.relative_to(COMMANDS_ROOT).as_posix()


def _command_modules() -> list[Path]:
    return sorted(COMMANDS_ROOT.rglob("*.py"))


@lru_cache(maxsize=None)
def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _imports_resolve_backend(path: Path) -> bool:
    """``path`` が ``services.llm.factory.resolve`` を（別名込みで）import しているか。

    ``ast.walk`` で関数内の遅延 import まで拾う（``cli.py`` 由来の lazy-import 方針により、
    犬の実装は import をハンドラ内に置くことがある）。
    """
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == _FACTORY_MODULE
        and any(alias.name == _FACTORY_FUNCTION for alias in node.names)
        for node in ast.walk(_tree(path))
    )


def _enters_confinement(path: Path) -> bool:
    """``path`` が confinement seam の入口関数を参照しているか。

    見るのは 3 形すべて — ``confinement.run_confined``（Attribute）／``from … import
    run_confined`` 後の裸の ``run_confined``（Name）／import 文そのもの。呼び出し
    （``ast.Call``）に限定すると ``asyncio.to_thread(confinement.run_confined, …)`` のような
    **関数オブジェクトの受け渡し**を落とす（``post_meeting.py`` が現にこの形）。
    """
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute) and node.attr in _SEAM_ENTRY_FUNCTIONS:
            return True
        if isinstance(node, ast.Name) and node.id in _SEAM_ENTRY_FUNCTIONS and isinstance(node.ctx, ast.Load):
            return True
        if isinstance(node, ast.ImportFrom) and any(a.name in _SEAM_ENTRY_FUNCTIONS for a in node.names):
            return True
    return False


# AST 走査は collection 時に 1 度だけ行い、以降のテストは結果を読む
# （``test_stage_tool_scope.py`` の ``ALL_AGENT_IDS`` と同じ慣用）。
DISCOVERED_ENTRYPOINTS = frozenset(_module_key(p) for p in _command_modules() if _imports_resolve_backend(p))
DISCOVERED_GATEWAYS = frozenset(_module_key(p) for p in _command_modules() if _enters_confinement(p))


class TestRegistryMatchesReality:
    def test_every_llm_entrypoint_is_classified(self):
        """``resolve_backend`` を呼ぶモジュールとレジストリが完全一致すること。

        差分が出たら、それは「confinement の状況が誰にも記録されないまま LLM 実行経路が
        増減した」ということ。レジストリへ追記（or 削除）して意図を明示する。
        """
        registered = set(LLM_ENTRYPOINTS)

        missing = sorted(DISCOVERED_ENTRYPOINTS - registered)
        stale = sorted(registered - DISCOVERED_ENTRYPOINTS)
        assert not missing, (
            f"未登録の LLM 実行経路: {missing}。confined 化したなら confined='always' で、"
            f"未 confined のまま出すなら意図的に受け入れる理由を添えて "
            f"LLM_ENTRYPOINTS へ登録すること。"
        )
        assert not stale, (
            f"レジストリに残っているが ``resolve_backend`` を呼ばなくなった経路: {stale}。該当行を削除すること。"
        )

    def test_discovery_is_not_vacuous(self):
        """AST 走査自体のガード: 0 件なら上の一致検査は無内容に通ってしまう。"""
        assert len(DISCOVERED_ENTRYPOINTS) >= 5

    def test_at_least_one_path_is_confined(self):
        """#935 epic が確立した confined 経路が丸ごと消えたら気付けるようにする。"""
        assert any(e.confined == "always" for e in LLM_ENTRYPOINTS.values())


class TestConfinementGatewaysMatchReality:
    """confinement を**掛けている**側のモジュールも固定する（#1661 / AC-2）。

    ``LLM_ENTRYPOINTS`` だけでは「confined な経路の一覧」にならない。confinement を掛ける
    モジュール（``post_meeting.py``）と、掛けられた先で backend を起こすモジュール
    （``adapters.py``）は別物だからである。ここが固定されて初めて、
    「``never`` の行が confined 化されたのに分類が古いまま」を検知できる（AC-4）。
    """

    def test_registry_matches_ast(self):
        registered = set(CONFINEMENT_GATEWAYS)

        missing = sorted(DISCOVERED_GATEWAYS - registered)
        stale = sorted(registered - DISCOVERED_GATEWAYS)
        assert not missing, (
            f"未登録の confinement gateway: {missing}。何を confined 子へ出すのかを添えて "
            f"CONFINEMENT_GATEWAYS へ登録し、その先で backend を起こすモジュールの "
            f"LLM_ENTRYPOINTS 分類も見直すこと。"
        )
        assert not stale, (
            f"レジストリに残っているが confinement seam を呼ばなくなった gateway: {stale}。"
            f"confinement が外れた（= posture の後退）のか、単に移設したのかを確かめてから該当行を削除すること。"
        )

    def test_discovery_is_not_vacuous(self):
        """走査が 0 件に落ちたら上の一致検査は無内容に通る（``_SEAM_ENTRY_FUNCTIONS`` の改名事故等）。"""
        assert len(DISCOVERED_GATEWAYS) >= 3

    def test_no_confinement_gateway_outside_commands(self):
        """confinement を掛けるのは application host（``commands/``）だけであること。

        ``domain/`` は world 非依存（どの host から駆動されているか知らない）という
        CLAUDE.md の不変則があり、そこから confined 子を起こすとその不変則が壊れる。
        ``services/`` に生えた場合も、上の完全一致検査の**射程外**へ confinement が
        逃げることを意味するので、ここで止める。
        """
        outside = [
            p
            for p in sorted(PACKAGE_ROOT.rglob("*.py"))
            if not p.is_relative_to(COMMANDS_ROOT) and not p.is_relative_to(CONFINEMENT_PACKAGE)
        ]
        offenders = [p.relative_to(PACKAGE_ROOT).as_posix() for p in outside if _enters_confinement(p)]
        assert not offenders, (
            f"``commands/`` の外から confinement seam を呼んでいる: {offenders}。"
            f"confined 子の起動は host（commands/{{dog}}/）の責務。"
        )


class TestClassificationAgreesWithGateways:
    """分類（人の宣言）と AST（機械の観測）が食い違ったら落とす（#1661 / AC-4）。

    レジストリの怖いところは「confined 化したのに ``never`` のまま残る」向きで、これは
    テストが緑のまま嘘の記録になる。gateway 集合と突き合わせて片方向だけ機械化する。
    """

    @pytest.mark.parametrize("module_key", sorted(k for k, v in LLM_ENTRYPOINTS.items() if v.confined == "never"))
    def test_never_confined_modules_do_not_enter_confinement(self, module_key):
        assert module_key not in DISCOVERED_GATEWAYS, (
            f"{module_key} は confined='never' と宣言されているが confinement seam を呼んでいる。"
            f"confined 化したなら LLM_ENTRYPOINTS の分類を 'always' / 'partial' へ更新すること。"
        )


class TestUnconfinedEntriesAreTracked:
    @pytest.mark.parametrize("module_key", sorted(k for k, v in LLM_ENTRYPOINTS.items() if v.confined != "always"))
    def test_reason_records_status(self, module_key):
        """完全に confined でないエントリには「未 confined」である旨を書くこと（#1494 AC-7）。"""
        reason = LLM_ENTRYPOINTS[module_key].reason
        assert "未 confined" in reason, f"{module_key}: 現状（未 confined である旨）を書くこと"

    @pytest.mark.parametrize("module_key", sorted(k for k, v in LLM_ENTRYPOINTS.items() if v.confined != "always"))
    def test_unconfined_entries_state_why_they_are_accepted(self, module_key):
        """完全に confined でない行は、意図的に受け入れた根拠を書くこと（#1661 / #3352）。

        未着手のまま残す行は持たない。散文の理由だけだと、新しい行を足す人が「直すつもり」か
        「直さないと決めた」かを書かずに済んでしまうので、「意図的」と書かせて後者に限る。
        """
        reason = LLM_ENTRYPOINTS[module_key].reason
        assert "意図的" in reason, f"{module_key}: なぜ未 confined のままで良いか（意図的な受容の根拠）を書くこと"


class TestSeamLivesOutsideCommands:
    """confinement 継ぎ目は ``services/confinement`` にあり、犬から見て共有レイヤであること（AC-1）。

    移設前は ``commands/shepherd/runner.py`` にあったため、他犬が使うには
    ``commands/shepherd/`` を跨いだ import が必要で、CLAUDE.md の「``commands/{dog}/`` は
    それぞれの犬に閉じて編集する」に反していた。逆流の再発をここで止める。
    """

    # 移設した seam のシンボル（shepherd に残る join docker helper は含まない）。
    SEAM_SYMBOLS = frozenset(
        {
            "ConfinedWorker",
            "ConfinementPlan",
            "Enforcement",
            "IN_CONTAINER_ENV",
            "PROJECT_PLACEHOLDER",
            "STOP_SENTINEL_FILENAME",
            "active_enforcement_name",
            "codex_home",
            "enforcements",
            "is_confined",
            "launch_confined",
            "reexec_confined",
            "register_enforcement",
            "run_confined",
        }
    )

    def test_seam_is_importable_from_services(self):
        from doggies.services import confinement

        missing = sorted(s for s in self.SEAM_SYMBOLS if not hasattr(confinement, s))
        assert not missing, f"services/confinement が公開していない seam シンボル: {missing}"

    def test_shepherd_runner_no_longer_defines_seam_symbols(self):
        from doggies.commands.shepherd import runner

        # ``codex_home`` は runner が confinement から import して join docker mount に使うため
        # module 属性としては見える（定義ではない）。それ以外の seam シンボルは 1 つも残らない。
        leaked = sorted(s for s in self.SEAM_SYMBOLS - {"codex_home"} if s in vars(runner))
        assert not leaked, (
            f"commands/shepherd/runner.py に confinement seam のシンボルが残っている: {leaked}。"
            f"seam は services/confinement が単一の正本。"
        )

    def test_no_command_imports_seam_from_shepherd_runner(self):
        """``commands/`` のどのモジュールも seam シンボルを shepherd 経由で取らないこと。"""
        offenders: list[str] = []
        for path in _command_modules():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.module != "doggies.commands.shepherd.runner":
                    continue
                borrowed = sorted({a.name for a in node.names} & self.SEAM_SYMBOLS)
                if borrowed:
                    offenders.append(f"{_module_key(path)}: {borrowed}")
        assert not offenders, (
            f"shepherd/runner.py から confinement seam を import している: {offenders}。"
            f"``from doggies.services import confinement`` を使うこと。"
        )


class TestGatewaysHaveSandboxSmoke:
    """confinement gateway の内側を実 sandbox で走らせる smoke を、gateway ごとに宣言させる（#2145 A-1）。"""

    def test_every_gateway_declares_smoke(self):
        registered = set(GATEWAY_SMOKES)
        gateways = set(CONFINEMENT_GATEWAYS)
        assert registered == gateways, (
            f"GATEWAY_SMOKES と CONFINEMENT_GATEWAYS が食い違う: 未宣言 {sorted(gateways - registered)} / "
            f"余剰 {sorted(registered - gateways)}。新しい gateway には、実 sandbox で LLM の直前まで走らせる "
            f"canary の check id を書くこと。まだ無いなら ('pending', '… {SMOKE_TRACKING_ISSUE} で追跡') とする。"
        )

    def test_smoke_ids_are_live_runtime_checks(self):
        from tests.services.confinement.test_canary import RUNTIME_CHECKS

        for key, smoke in GATEWAY_SMOKES.items():
            if isinstance(smoke, int):
                assert smoke in RUNTIME_CHECKS, f"{key}: smoke の check #{smoke} が runtime canary に無い"

    @pytest.mark.parametrize("key", sorted(k for k, v in GATEWAY_SMOKES.items() if not isinstance(v, int)))
    def test_unsmoked_gateways_are_tracked(self, key):
        smoke = GATEWAY_SMOKES[key]
        assert not isinstance(smoke, int)
        disposition, reason = smoke
        if disposition == "pending":
            assert SMOKE_TRACKING_ISSUE in reason, f"{key}: 追跡 issue（{SMOKE_TRACKING_ISSUE}）を書くこと"
        else:
            assert "意図的" in reason, f"{key}: accepted なら「意図的」である旨と根拠を書くこと"

    def test_at_least_one_gateway_is_smoked(self):
        assert any(isinstance(v, int) for v in GATEWAY_SMOKES.values())


class TestMacosCiCoversGateways:
    """gateway の犬側コードを変えた PR で、実 Seatbelt の canary が起動すること（#2145 A-1）。

    ubuntu job は bwrap で走り、bwrap は空の祖先を合成するので、#2145 の class（祖先を開いて EPERM）
    は **Linux では再現しない**。実 Seatbelt で見られるのは macOS job だけで、その起動条件は課金
    （係数 10）のため ``paths`` で絞ってある。#2146 の時点で ``paths`` にあった犬側コードは
    ``session_lock.py`` だけで、同じ ``husky/`` の別ファイルへの 6 例目では macOS job が起動しなかった。

    覆う単位は gateway の**犬ディレクトリ**（``commands/<dog>/**``。犬に属さない gateway はそのファイル）。
    gateway が使う ``services/`` 側（``runlog`` / ``inflight`` 等）までは覆わない。そこまで広げると
    ``src/doggies/**`` とほぼ同じになり、paths を絞った意味が無くなる。
    """

    @staticmethod
    def _paths(trigger: str) -> list[str]:
        import yaml

        workflow = yaml.safe_load(MACOS_CI_WORKFLOW.read_text(encoding="utf-8"))
        on = workflow.get("on", workflow.get(True))  # PyYAML は裸の ``on`` を True に読む
        return on[trigger]["paths"]

    @staticmethod
    def _probe(key: str) -> str:
        dog, sep, _ = key.partition("/")
        return f"src/doggies/commands/{dog}/__probe__.py" if sep else f"src/doggies/commands/{key}"

    @pytest.mark.parametrize("trigger", ["pull_request", "push"])
    @pytest.mark.parametrize("key", sorted(CONFINEMENT_GATEWAYS))
    def test_gateway_code_triggers_macos_ci(self, key, trigger):
        from fnmatch import fnmatch

        probe = self._probe(key)
        patterns = self._paths(trigger)
        assert any(fnmatch(probe, p) for p in patterns), (
            f"{key} の犬側コードを変えても macOS CI（{trigger}）が起動しない。"
            f"macos-ci.yml の paths に {probe.rsplit('/', 1)[0] + '/**' if '/' in key else probe} を足すこと。"
        )
