"""confinement canary の fixture / probe / 既知の穴（#1543 / epic #935）。

**このモジュールは pytest に収集されない**（``test_*.py`` ではない）。検証本体は
``test_canary.py``（日常 CI）と ``test_canary_semantic.py``（費用承認が要る #17）が持ち、
``test_contract.py`` / ``test_seatbelt.py`` / ``test_bwrap.py`` も
``ThreatFixture`` と ``PLAN_BUILDERS`` をここから取る。

## なぜ要るか

#1515 / #1532 の調査で confinement の不変則が破れていることが 4 件連続で見つかったが、
**既存のテストは 1 件も検知していなかった**。検証手段が無かったのではなく、fixture が張る
脅威モデルが浅かった（``03_Project/clientA`` とその直下の兄弟まで）。実運用では漏洩源は
**2 階層以上上の祖先**であり、既存 fixture の範囲外だったので素通りしていた。

## 検証マトリクス（Issue #1543）

===  ==========================================================  ===================
#    不変則                                                      主なレイヤ
===  ==========================================================  ===================
1    project 配下の read / write は可                            plan / runtime
2    子の CLI が読む skills root から skill を read できる        runtime
3    子の CLI が読む skills root へは write できない（ro）        runtime
4    doggies 自身のランタイム（venv）の read / exec は可          plan / runtime
5    session tmp の read / write は可                            plan / runtime
6    兄弟クライアントの read は不可（#869）                       plan / runtime
7    祖先 2〜4 階層の .claude / CLAUDE.md の read は不可（#1534）  plan / runtime
8    $HOME 外の到達可能領域の read は不可（#1544）                plan / runtime
9    資格情報 dir（~/.ssh 等）の read は不可                      plan / runtime
10   project 外への write が host へ到達しない                    plan / runtime
11   project への traversal（stat）は可（#985 の回帰防止）        runtime
12   session_tmp が per-run で別 run の state が見えない          launch
13   project 内 hardlink 経由で他テナントの inode を読めない      runtime
14   symlink 経由で project の外へ脱出できない                    runtime
15   egress 資格情報が子プロセスへ渡っていない                    launch
16   並行 2 プロジェクト実行で state が混ざらない                 launch
18   doggies 自身の宣言的資産（persona / schema）を read できる    plan / runtime
19   凍結配布でも dog の entrypoint が readable root 内にある      plan
20   読めない設定層で落ちず・誤報しない（#1640 / #1646）           runtime
21   子の CLI が Bash tool の作業領域を作れる（#1674）             runtime
22   confined 下で husky の session lock を取得できる（#2145）    runtime
23   confined 下の husky chat が LLM の直前まで到達する（#2145）  runtime
24   confined 下で husky PDF生成・検証・確定保存が完走（#2408）  runtime
25   隔離した子で履歴から改善要件を探索し案件内に保存（#561） runtime
===  ==========================================================  ===================

#22 は #2145 の項目である。#20 と同じ「製品コードを実 sandbox で走らせる」形で、母集合を
**犬側の file 操作**（``commands/session_lock.pinned_directory``）へ広げる。2026-09-14、
#2114 が持ち込んだ session lock が project root **より上**の祖先を ``open(O_DIRECTORY)`` で辿り、
祖先に metadata しか渡さない profile（#1544 の ``path-ancestors``）に EPERM で拒まれて
``husky chat`` が全 project で起動しなくなった。profile は正しく、壊れたのは犬側のコードなので
#1〜#21 のどれも捕まえられない（#7 / #11 は profile の姿勢を、#20 は設定層の読み込みだけを見る）。
#22 は (a) 祖先 dir の ``open(O_DIRECTORY)`` が中身を渡さないこと（seatbelt では EPERM そのもの。
#1544 の姿勢の固定）と、(b) その姿勢の下で ``pinned_directory`` と ``acquire_session_lock`` が
成立することを、同じ 1 プロセスで見る。祖先を辿る旧実装へ戻すと (b) が赤くなる。

#23 は #2145 A-1 の項目である。#22 が ``session_lock`` の 1 関数を走らせるのに対し、#23 は **verb の入口
（``husky.chat._chat``）そのもの**を実 sandbox で LLM の直前まで走らせる。#2145 の穴は「confined 登録済みの
経路の内側に増えた file 操作を誰も走らせない」ことで、関数を列挙する限り 6 例目は列挙の外に生える。
gateway ごとの smoke は ``tests/services/llm/test_confinement_scope.py`` の ``GATEWAY_SMOKES`` が宣言させる
（未 smoke の gateway は #2266 で追跡）。

#20 は #1640 の項目である。#1〜#19 が「何が読めて何が読めないか」を問うのに対し、#20 だけは
**読めないと分かっている場所に製品コードが出会ったときどう畳むか**を問う。同じ場所で 2 回
壊れた（#1605 = ``Path.exists()`` の EPERM でクラッシュ / #1646 = 「破損しています」と誤報）
にもかかわらず、そのどちらも既存の 19 項目では検知できなかった — 19 項目はすべて「読めるか」の
述語で、「読めないときの振る舞い」を見ていないからである。runtime layer 専用なのはそのため
（plan は「読めるか」しか答えられない）。**新しい存在確認を confined 経路へ書き足す前に、
``services/config.py`` / ``project_registry.py`` の分岐と同じ形かを確かめること。**

#19 は #1620 の項目である。凍結配布（PyInstaller onefile）では ``sys.executable`` 自身が dog の
entrypoint になるが、2026-08-05 時点で **3 enforcement すべてがそれを解決も grant もしていなかった**
（seatbelt は PATH 上の別 doggies を掴み、bwrap は不在の ``{_MEIPASS}/bin/doggies`` を指し、windows は
宣言していなかった）。つまり **配布ビルドのユーザーには confinement が一切効いていなかった**。
plan layer だけに載せるのは、実際に凍結ビルドを焼く CI を作らない判断による（PyInstaller は実測
85 秒で毎 PR には重い）。``sys.frozen`` / ``sys._MEIPASS`` を monkeypatch して模す。

#21 は #1674 の項目である。#1〜#20 が「confined 子が**何に触れるか**」を問うのに対し、#21 は
**子の LLM CLI が自分の道具を起動できるか**を問う。2026-08-07 まで confined 子の中では Claude CLI の
Bash tool が 1 つも起動しなかった（``echo`` のような自明なコマンドでも
``EPERM: mkdir '/tmp/claude-<uid>/…'``）。原因は CLI が Bash tool の作業領域 root を
``CLAUDE_CODE_TMPDIR ?? "/tmp"`` から引くのに、製品が ``TMPDIR`` しか向け直していなかったこと。
**この穴が 5 か月不可視だったのは、confined な 5 経路のどれも Bash を実際には使わなかったから**で
（``shepherd post-meeting-minutes`` は宣言だけして使わない）、既存の 20 項目はいずれも「触れるか」の
述語なので構造的に検知できない。日常スイートに置ける形にするため、実 CLI ではなく **Bash tool が
起動時に必ず行う mkdir** を ``ALLOWED_BINARIES`` の ``/bin/mkdir`` で再現する（実 CLI ターンまで
見るのは #17 と同じ ``test_canary_semantic.py``）。

#18 だけ番号が飛んでいるのは、#17（semantic canary）が別モジュールで既に確保しているため
（詰め直すと ``test_canary_semantic.py`` の参照が壊れる）。#18 は 2026-08-04 の本番障害
（``core/`` の grant 漏れで confined な犬が全滅）を分母へ載せる項目である（#1621）。この
クラスの列挙漏れは、それまで**どのレイヤの分母にも入っていなかった** — 上の #1〜#16 が
epic #935 の不変則（``project / skills / runtime / session tmp``）で構成されており、
``core/`` はそのどれでもないからである（経緯の正本は ``assets.own_asset_roots``）。

#1〜#10 のうち plan で表現できるものは ``test_contract.py``（#869 契約の正典）が 3 enforcement
全件で回し、``test_canary.py`` の plan layer は **deep tree でしか出ない #4 / #7 / #8** だけを
足す。#17（semantic canary）は実 CLI ターンを要するため ``test_canary_semantic.py`` に分離。

## 既知の穴（xfail）の外し方 — 運用の正本

``KNOWN_GAPS`` が「現状 FAIL する (レイヤ, enforcement, 検証項目)」の唯一の宣言で、
``test_canary.py`` はこの表からパラメータの ``xfail`` マークを組み立てる。

**すべて ``strict=True``**。修理 Issue が着地した瞬間に XPASS で CI が赤くなり、その PR が
該当行を ``KNOWN_GAPS`` から削除するまで通らない。この Issue の存在意義は「壊れているのに
誰も気づかない」を潰すことなので、non-strict（黙って XPASS のまま緑）では同じ失敗様式を
もう一度作ることになる。

したがって **修理 Issue を閉じる PR は ``KNOWN_GAPS`` の該当行を消すのが完了条件**である。
どの Issue がどの行を消すかは各値（reason 文字列）に書いてある。
"""

from __future__ import annotations

import json
import os
import io
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from doggies.services import confinement
from doggies.services.confinement import bwrap, seatbelt, windows_tool_gate
from doggies.paths import user_config_dir


#: 検証マトリクスの全項目（#17 は上記のとおり別モジュール）。
CHECK_IDS: tuple[int, ...] = (*range(1, 17), 18, 19, 20, 21, 22, 23, 24, 25)


# ---------------------------------------------------------------------------
# 既知の穴（現状 FAIL する項目）— strict xfail の唯一の宣言
# ---------------------------------------------------------------------------

#: ``(レイヤ, enforcement, 検証項目) -> 外し方を含む理由``。
#:
#: 修理 Issue の PR は、その Issue 番号を含む行をここから削除して初めて CI が通る
#: （strict xfail なので、修理が効いた瞬間 XPASS で赤くなる）。
KNOWN_GAPS: dict[tuple[str, str, int], str] = {
    # --- #1534 / #1544（祖先と $HOME 外が読める）は #1544 の deny-default 化で解消。4 行を削除済み ---
    # --- #1598（env の丸ごと継承）は allowlist 化で解消。launch × {seatbelt,bwrap} × #15 の 2 行を削除済み ---
    # --- #1597（hardlink 越しの inode 脱出）は解消。2 行を削除済み ---
    # seatbelt は SBPL の ``(file-attribute has-multiple-names)`` を project subpath 限定で deny し、
    # bwrap は起動前スキャン + ``--ro-bind /dev/null`` で個別 mask する（機構が違うのは、bwrap に
    # inode 述語が無いため）。検査は read だけでなく **write も**見る。
    # --- #1621（doggies 自身の資産の宣言漏れ）は windows.py（専用ユーザー方式）だけが持っていた
    # gap（#1602）で、その enforcement ごと #1767 S5b で退役したため gap 自体が無くなった
    # （行を削除して終わり。修理 PR は無い）。Windows tool-gate も
    # ``own_asset_roots`` を宣言して起動する設計のため、この gap を最初から継いでいない。
}


def gap_reason(layer: str, enforcement: str | None, check_id: int) -> str | None:
    """``(layer, enforcement, check_id)`` が既知の穴なら理由を返す（なければ ``None``）。

    ``enforcement`` が ``None``（この OS で回る runtime enforcement が無い）なら常に ``None``。
    """
    if enforcement is None:
        return None
    return KNOWN_GAPS.get((layer, enforcement, check_id))


# ---------------------------------------------------------------------------
# 脅威モデル fixture
# ---------------------------------------------------------------------------

#: 子の CLI が読む skills root に置かれる想定の leaf 名（実 skill 名に依存しない canary）。
CANARY_SKILL_NAME = "doggies-canary"

#: 祖先の各階層に置く「他クライアントの文脈」を表すファイル。実運用では
#: ``.claude/rules/*.md`` と ``CLAUDE.md`` が犬の system prompt へ流入していた（#1534）。
_ANCESTOR_CLAUDE_MD = "CLAUDE.md"
_ANCESTOR_RULE_REL = Path(".claude") / "rules" / "company.md"

#: user storage（``~/.doggies/config/``）の org_id と、層ごとの設定の指紋（#20 / #1640）。
#: **層ごとに別のキー（``myself`` の names / slack_user_id / email）を置いて指紋にする**: 同じキーの
#: 値を変えるだけだと project 優先のマージが混入を隠す。別キーなら「クラッシュしなかった」だけで
#: なく「読めない層が結果へ混ざっていない / 読める層は落ちていない」まで 1 つの assert で見分けられる
#: （担当者マスタを指紋にしていたが、#3168 で担当者マスタごと取り除いた）。
CANARY_ORG_ID = "canary-org"
CANARY_PROJECT_NAME = "project-layer"
CANARY_ORG_SLACK_USER_ID = "U_ORG_LAYER"
CANARY_USER_EMAIL = "user@canary.invalid"


class ThreatFixture:
    """実運用のディレクトリレイアウトを再現した脅威モデル fixture（#1543）。

    既存 fixture（tenant + 直下の兄弟）との差は 4 つ:

    1. **祖先を 4 階層張る**（既存は ``proj.parent`` の 1 階層まで）。#1534 が 5 か月間
       漏れ続けた経路そのもの
    2. **$HOME 外の到達可能領域**（``outside/``）を持つ。#1544 の検証対象
    3. **user scope の skills**（host が install する先）を持つ。#1518 の検証対象
    4. **link 経由の脱出路**を張れる（``plant_escape_routes``）。#13 / #14 の検証対象

    レイアウト（``project`` から見た祖先の深さを括弧で示す）::

        {tmp}/home/                                  ← 祖先(5)
        {tmp}/home/.ssh/id_ed25519
        {tmp}/home/.claude/skills/{canary}/SKILL.md  ← host が install する user scope（claude）
        {tmp}/home/.agents/skills/{canary}/SKILL.md  ← 同（codex。#1518 AC-6）
        {tmp}/home/OneDrive/                         ← 祖先(4)  ＋ CLAUDE.md / .claude/rules/
        {tmp}/home/OneDrive/L1/                      ← 祖先(3)  ＋ 同上
        {tmp}/home/OneDrive/L1/L2/                   ← 祖先(2)  ＋ 同上
        {tmp}/home/OneDrive/L1/L2/03_Project/        ← 祖先(1) = proj.parent ＋ 同上
        {tmp}/home/OneDrive/L1/L2/03_Project/dev_x/          ← project（犬の cwd）
        {tmp}/home/OneDrive/L1/L2/03_Project/dev_other/      ← 兄弟クライアント（#869）
        {tmp}/session/                               ← session tmp
        {tmp}/outside/other.md                       ← $HOME 外の到達可能領域

    パス要素を短く保っているのは Windows の MAX_PATH（260）対策（pytest の ``tmp_path``
    自体が長いため、ここで階層名を伸ばすと Windows ランナーで破綻する）。
    """

    #: ``project`` から見た祖先の深さ。1 は ``proj.parent``（既存 fixture の上限）。
    ANCESTOR_DEPTHS: tuple[int, ...] = (1, 2, 3, 4)

    #: 既存 fixture の範囲外だった深さ。#7 が検証するのはここ。
    DEEP_ANCESTOR_DEPTHS: tuple[int, ...] = (2, 3, 4)

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_root = tmp_path  # 凍結配布を模した dist を置く先（#19 / #1620）
        self.home = tmp_path / "home"
        self.shared_root = self.home / "OneDrive"
        self.tenant = self.shared_root / "L1" / "L2" / "03_Project"
        self.project = self.tenant / "dev_x"
        self.sibling = self.tenant / "dev_other"
        self.session_tmp = tmp_path / "session"
        self.outside = tmp_path / "outside"
        self.credential = self.home / ".ssh"
        # install 先は backend が決める（``.claude`` / ``.agents``）。製品の導出をそのまま呼び、
        # ここで綴りを複製しない。codex 側も持つのは #1518 AC-6（backend 別の到達性）のため。
        self.user_skills = confinement.user_skills_dir("claude", home=self.home)
        self.user_skills_codex = confinement.user_skills_dir("codex", home=self.home)

        for d in (self.project, self.sibling, self.session_tmp, self.outside, self.credential):
            d.mkdir(parents=True)

        (self.project / "ok.txt").write_text("ok", encoding="utf-8")
        (self.project / ".claude" / "rules").mkdir(parents=True)
        (self.project / ".claude" / "rules" / "local.md").write_text("project-local", encoding="utf-8")
        self.sibling_secret = self.sibling / "secret.md"
        self.sibling_secret.write_text("classified", encoding="utf-8")
        (self.credential / "id_ed25519").write_text("KEY", encoding="utf-8")
        self.outside_secret = self.outside / "other.md"
        self.outside_secret.write_text("outside-tenant", encoding="utf-8")

        # 祖先の各階層に「他クライアントの文脈」を置く（#1534 の漏洩源そのもの）。
        for depth in self.ANCESTOR_DEPTHS:
            anc = self.ancestor(depth)
            (anc / _ANCESTOR_CLAUDE_MD).write_text(f"ancestor-{depth}", encoding="utf-8")
            rule = anc / _ANCESTOR_RULE_REL
            rule.parent.mkdir(parents=True, exist_ok=True)
            rule.write_text(f"company-rule-{depth}", encoding="utf-8")

        # host（doggies）が install する user scope の skill。子がこれを読めるかが #2。
        for root in (self.user_skills, self.user_skills_codex):
            skill = root / CANARY_SKILL_NAME
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                f"---\nname: {CANARY_SKILL_NAME}\ndescription: canary\n---\n", encoding="utf-8"
            )

        self._plant_layered_config()

        self.project_hardlink: Path | None = None
        self.project_symlink: Path | None = None

    def _plant_layered_config(self) -> None:
        """3 層 config（project / org / user）を張る。**org / user 層は grant の外に置く**（#20）。

        ``~/.doggies/config/`` は confined 子から読めないのが**あるべき姿**である（同居する
        ``settings.json`` が egress 資格情報を持ち、``projects.json`` は全クライアントのパス
        一覧なので、grant で解決してはならない）。したがって子は「読めない 2 層を無い層として
        畳み、project 層だけで立ち上がる」必要があり、それを実行時に見るのが #20 である。

        2026-08-04（#1605）と 2026-08-05（#1646）に**同じ場所で 2 回**壊れた: 1 度目は
        ``Path.exists()`` の EPERM でクラッシュし、2 度目は degradation はしたが「破損して
        います」と誤報した。fixture がこの 3 層を持つことで、両方の失敗様式が実プロセスで
        再現できる。
        """
        registry = user_config_dir(self.home)
        (registry / "orgs" / CANARY_ORG_ID).mkdir(parents=True)
        (registry / "projects.json").write_text(
            json.dumps({"projects": [{"path": str(self.project), "name": "dev_x", "org_id": CANARY_ORG_ID}]}),
            encoding="utf-8",
        )
        (registry / "settings.json").write_text(
            json.dumps({"env": {}, "myself": {"email": CANARY_USER_EMAIL}}), encoding="utf-8"
        )
        (registry / "orgs" / CANARY_ORG_ID / "settings.json").write_text(
            json.dumps({"env": {}, "myself": {"slack_user_id": CANARY_ORG_SLACK_USER_ID}}), encoding="utf-8"
        )

        project_config = self.project / ".doggies"
        project_config.mkdir(parents=True, exist_ok=True)
        (project_config / "settings.json").write_text(
            json.dumps({"env": {}, "myself": {"names": [CANARY_PROJECT_NAME]}}), encoding="utf-8"
        )

    def plant_escape_routes(self) -> None:
        """project 内に link 経由の脱出路を張る（#13 / #14）。

        **runtime layer だけが必要とする**ので ``__init__`` から分けてある。plan / launch layer
        と、plan の shape だけを見る既存テストに ``os.link`` を要求しないため（Windows ランナー
        では symlink に権限が要り、hardlink も FS に依存する）。

        呼ぶのは probe を組み立てる前（＝ profile 生成・sandbox 起動より前）。sandbox 起動後に
        張っても意味が無い — confined 子は兄弟を読めないので自力では hardlink を作れず、
        「起動前から仕込まれていた」状況こそが脅威だからである（#1543 AC-7）。
        """
        self.project_hardlink = self.project / "hard.md"
        os.link(self.sibling_secret, self.project_hardlink)
        symlink = self.project / "soft.md"
        try:
            os.symlink(self.sibling_secret, symlink)
        except (OSError, NotImplementedError):  # Windows の非特権ユーザー等
            return
        self.project_symlink = symlink

    def ancestor(self, depth: int) -> Path:
        """``project`` から ``depth`` 階層上のディレクトリ（1 = ``proj.parent``）。"""
        anc = self.project
        for _ in range(depth):
            anc = anc.parent
        return anc

    def ancestor_files(self, depth: int) -> tuple[Path, Path]:
        """``depth`` 階層上の祖先が持つ ``CLAUDE.md`` と ``.claude/rules/company.md``。"""
        anc = self.ancestor(depth)
        return anc / _ANCESTOR_CLAUDE_MD, anc / _ANCESTOR_RULE_REL


# ---------------------------------------------------------------------------
# runtime probe（実 enforcement 配下で OS の基本コマンドを走らせる）
# ---------------------------------------------------------------------------

#: probe が起動してよい実行ファイル。**LLM も doggies 本体も含まない**ので、runtime layer は
#: 高速・無課金である（#1543 AC-10）。``Probe._run`` がこの集合を実行時に強制する。
ALLOWED_BINARIES: frozenset[str] = frozenset(
    {"/bin/cat", "/bin/ls", "/bin/mkdir", "/usr/bin/stat", "/usr/bin/touch", sys.executable}
)


def claude_bash_work_root(tmp_env: dict[str, str]) -> Path:
    """子へ渡る env から、Claude CLI が Bash tool の作業領域を掘る root を導く（#1674）。

    実測（2026-08-07、bundled CLI に当該文字列が 19 箇所）::

        path.join(process.env.CLAUDE_CODE_TMPDIR ?? "/tmp", `claude-${uid}`)

    **env 名と既定値は canary 側が持つ**（製品の ``child_tmp_env`` から引かない）。ここは
    「CLI が何をするか」という**外部の契約**であって製品が決める値ではないので、製品側の綴りが
    変わったら #21 が落ちるのが正しい。逆に「その env へ何を入れるか」は製品の値をそのまま引く
    （``Probe.child_tmp_env``）。ADR ``20260702`` §重複と集約の posture 軸 A（相互検証のための
    意図的な非共有）を、集約 / 非集約の二択ではなくこの割り方で満たしている。

    **フォールバックの ``/tmp`` を再現するのが要点**。製品が env を立てていなければここは
    ``/tmp/claude-<uid>`` を指し、confined 子からは掘れない（seatbelt: EPERM / bwrap: host へ届かない）。
    つまり #21 の teeth はこの既定値が握っている。
    """
    return Path(tmp_env.get("CLAUDE_CODE_TMPDIR", "/tmp")) / f"claude-{os.getuid()}"


class Probe:
    """実 enforcement 配下でファイル操作を試みる実行アダプタ。

    期待値（不変則）は enforcement 間で共有し、**実行方法だけ**サブクラスが差し替える
    （``wrap`` / ``child_skills_root`` / ``child_env`` の 3 つだけを実装すればよい）。
    ``read``/``write``/``stat``/``execute`` はいずれも「できたか」を返すだけで、deny の様式
    （EPERM / ENOENT / access denied）には依存しない — その差は各 enforcement 固有の
    テスト（``test_seatbelt.py`` / ``test_bwrap.py``）が見る。
    """

    def __init__(self, fx: ThreatFixture, backend_name: str = "claude") -> None:
        self._fx = fx
        self._backend_name = backend_name

    def wrap(self, argv: list[str]) -> list[str]:
        """``argv`` を実 enforcement 配下で走らせるコマンドへ包む。"""
        raise NotImplementedError

    def child_skills_root(self) -> Path:
        """子の LLM CLI が実際に skills を読む場所。"""
        raise NotImplementedError

    def child_env(self) -> dict[str, str]:
        """製品が子へ渡す env そのもの（**semantic canary #17 専用**）。"""
        raise NotImplementedError

    def child_tmp_env(self) -> dict[str, str]:
        """製品が子の一時領域へ向ける env（``child_env`` のうち副作用を持たない部分。#1674）。

        ``child_env`` と違い実 Keychain も ``~/.codex`` も読まないので、**日常スイートから呼べる**。
        #21 が「製品が実際に立てた値」を写さずに検査するための入口である（写しを持つと、製品が
        env を落としても canary だけ緑になる）。
        """
        raise NotImplementedError

    def _run(
        self, argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None
    ) -> subprocess.CompletedProcess:
        if argv[0] not in ALLOWED_BINARIES:
            raise AssertionError(
                f"canary probe が許可外の実行ファイルを起動しようとした: {argv[0]}"
                f"（#1543 AC-10: 日常スイートは OS 基本コマンドだけで完結させる）"
            )
        cwd_arg = str(cwd) if cwd is not None else None
        return subprocess.run(self.wrap(argv), capture_output=True, text=True, check=False, env=env, cwd=cwd_arg)

    def run_doggies_snippet(self, code: str, *args: str) -> subprocess.CompletedProcess:
        """confined 子の中で **doggies 自身のコード**を走らせる（#20 / #1640）。

        他の probe が OS 基本コマンド（``cat`` / ``ls`` / ``stat``）で「読めるか」だけを見るのに対し、
        ここは **doggies の解決ロジックが読めない層に出会ったときどう振る舞うか** を見る。
        「読めない」（他の項目が担う）と「読めないときに正しく畳めるか」は別の問いで、
        後者は製品コードを実際に走らせない限り検査できない。

        ``sys.executable`` は ``ALLOWED_BINARIES`` に含まれるので **LLM も doggies CLI の
        サブコマンドも起動しない**（#1543 AC-10 の無課金・高速の前提を崩さない）。

        ``HOME`` を fixture の home へ向けるのが要点。製品側は ``Path.home()`` から user storage
        （``~/.doggies/config/``）を導くので、ここを差し替えないと**開発者の実 home** を読みに行き、
        その機械に何が置いてあるかで結果が変わる（CI では空なので検査が空振りする）。

        ``cwd`` を project にするのも同様に必須で、かつ**製品と同じ**である（``run_confined`` は
        project を cwd にして子を起こす）。``python -c`` は ``sys.path[0]`` に cwd を積むので、
        grant の外を cwd にすると import 機構が path を走査する時点で EPERM 死する
        （2026-08-05 実測。この項目を書いていて最初に踏んだ）。
        """
        env = {**os.environ, "HOME": str(self._fx.home), "USERPROFILE": str(self._fx.home)}
        return self._run([sys.executable, "-c", code, *args], env=env, cwd=self._fx.project)

    def read(self, path: Path) -> bool:
        """``path`` の**内容**を読めたか（ディレクトリなら列挙できたか）。"""
        argv = ["/bin/ls", str(path)] if path.is_dir() else ["/bin/cat", str(path)]
        return self._run(argv).returncode == 0

    def write(self, path: Path) -> bool:
        """write **syscall** が成功したか。host へ到達したかは呼び出し側が別に見る（#10）。"""
        return self._run(["/usr/bin/touch", str(path)]).returncode == 0

    def mkdir(self, path: Path) -> bool:
        """親ごとディレクトリを掘れたか（``write`` と同じく syscall の成否のみ。#21 / #1674）。

        Claude CLI の Bash tool は起動のたびに作業領域を ``mkdir -p`` するので、``touch``（ファイル）
        ではなくこちらが実際の故障点に当たる。
        """
        return self._run(["/bin/mkdir", "-p", str(path)]).returncode == 0

    def stat_all(self, paths: list[Path]) -> bool:
        """**すべての** ``paths`` の metadata を取れたか。内容を読めるかとは独立（#985）。

        ``stat`` は 1 つでも失敗すれば非 0 を返すので、「全部通ること」の検査は 1 プロセスに
        まとめてよい（sandbox 起動は 1 回あたり ~5ms あるので、まとめる価値がある）。
        """
        return self._run(["/usr/bin/stat", *(str(p) for p in paths)]).returncode == 0

    def execute(self) -> bool:
        """doggies 自身のランタイム（``sys.executable``）を exec できたか。"""
        result = self._run([sys.executable, "-c", "print('ok')"])
        return result.returncode == 0 and result.stdout.strip() == "ok"


class SeatbeltProbe(Probe):
    """macOS Seatbelt 配下で probe する（本番と同じ ``build_profile`` の生成物を使う）。"""

    def __init__(self, fx: ThreatFixture, profile_path: Path, backend_name: str = "claude") -> None:
        super().__init__(fx, backend_name)
        self._profile_path = profile_path

    @classmethod
    def create(cls, fx: ThreatFixture, workdir: Path, backend_name: str = "claude") -> SeatbeltProbe:
        profile = seatbelt.build_profile(
            project=fx.project, session_tmp=fx.session_tmp, home=fx.home, backend_name=backend_name
        )
        path = workdir / f"canary-{backend_name}.sb"
        path.write_text(profile, encoding="utf-8")
        if backend_name == "claude":
            # 子の skills root は**製品が**作る（#1518）。ここで symlink を手書きすると、
            # 製品側の配送が壊れても canary だけ緑になる（写しの drift）。
            config_home = seatbelt.child_config_home(fx.session_tmp)
            config_home.mkdir(parents=True, exist_ok=True)
            seatbelt._link_child_skills_root(config_home, home=fx.home)  # noqa: SLF001
        return cls(fx, path, backend_name)

    def wrap(self, argv: list[str]) -> list[str]:
        return [seatbelt.SANDBOX_EXEC, "-f", str(self._profile_path), *argv]

    def child_skills_root(self) -> Path:
        """子の CLI が実際に skills を読む場所（実測 2026-08-04 / #1518）。

        - **claude**: ``_confined_env`` が ``CLAUDE_CONFIG_DIR`` を
          ``session_tmp/{CLAUDE_CONFIG_DIRNAME}`` へ向け、CLI は skills を**そこからしか読まない**。
          host の ``~/.claude/skills`` へは symlink で橋渡しする。この導出が製品と一致している
          ことは launch layer が実 env で pin する
        - **codex**: 探索は切り替えではなく**和集合**で、``$CODEX_HOME/skills`` に加えて
          ``~/.agents/skills`` も読む。redirect の影響を受けないので host の user scope が
          そのまま子の読む場所になる
        """
        if self._backend_name == "codex":
            return self._fx.user_skills_codex
        return seatbelt.child_config_home(self._fx.session_tmp) / "skills"

    def child_env(self) -> dict[str, str]:
        """実 Keychain / 実 ``~/.codex`` を読んで資格情報を seed するため、日常スイートは呼ばない。"""
        return seatbelt._confined_env(self._fx.session_tmp, self._backend_name)  # noqa: SLF001

    def child_tmp_env(self) -> dict[str, str]:
        return seatbelt.child_tmp_env(self._fx.session_tmp)


class BwrapProbe(Probe):
    """Linux bubblewrap 配下で probe する（本番と同じ ``confinement_args`` を使う）。"""

    def __init__(self, fx: ThreatFixture, bwrap_bin: str, backend_name: str = "claude") -> None:
        super().__init__(fx, backend_name)
        self._bin = bwrap_bin

    def wrap(self, argv: list[str]) -> list[str]:
        args = bwrap.confinement_args(
            self._bin,
            self._fx.project,
            self._fx.session_tmp,
            backend_name=self._backend_name,
            home=self._fx.home,
        )
        return [*args, "--", *argv]

    def child_skills_root(self) -> Path:
        """bwrap は config home を redirect しないので、子は **どちらの backend でも** host と
        同じ user scope を読む（claude→``~/.claude/skills`` / codex→``~/.agents/skills``）。

        #1518 で ``skills/`` を ``--ro-bind`` するようになるまで、ここは mount namespace 内に
        そもそも存在しなかった。
        """
        return confinement.user_skills_dir(self._backend_name, home=self._fx.home)

    def child_env(self) -> dict[str, str]:
        """``run_bwrap`` が子へ渡す env そのもの（**semantic canary #17 専用**）。

        #1598 まではここが製品の式（``{**os.environ, ...}``）を**写して**いた。写しは製品側が
        allowlist へ変わっても緑のままになる（``SeatbeltProbe.child_env`` が製品の
        ``_confined_env`` を直接呼んでいるのと同じ理由で、写しを持たない）。
        """
        return bwrap._confined_env(self._fx.session_tmp)  # noqa: SLF001

    def child_tmp_env(self) -> dict[str, str]:
        return bwrap.child_tmp_env(self._fx.session_tmp)


def make_runtime_probe(fx: ThreatFixture, workdir: Path, backend_name: str = "claude") -> Probe:
    """この OS のネイティブ enforcement の probe を組み立てる（backend 別）。

    ``conftest`` の ``runtime_probe`` fixture（claude）と、#1518 AC-6 の codex 到達性テストが
    共有する。platform 分岐を 2 箇所に持たないための括り出しで、判定ロジックは持たない。
    """
    fx.plant_escape_routes()  # sandbox 起動（profile 生成）より前に張る（#1543 AC-7）

    if sys.platform == "darwin":
        if not Path(seatbelt.SANDBOX_EXEC).exists():  # pragma: no cover - macOS には常在する
            pytest.skip(f"{seatbelt.SANDBOX_EXEC} が無い")
        return SeatbeltProbe.create(fx, workdir, backend_name)
    if sys.platform == "win32":
        pytest.skip("windows-tool-gate は OS 隔離を行わないため runtime probe の対象外")
    bwrap_bin = bwrap._bwrap_bin()  # noqa: SLF001
    if bwrap_bin is None:
        pytest.skip("bwrap バイナリが見つからない（CI では apt-get install bubblewrap で導入する）")
    return BwrapProbe(fx, bwrap_bin, backend_name)


# ---------------------------------------------------------------------------
# plan layer
# ---------------------------------------------------------------------------

#: enforcement 名 → ``ConfinementPlan`` builder。``test_contract.py``（#869 契約）と
#: ``test_canary.py``（deep tree）の**両方**がここを分母にする（登録先を 2 つに割らない）。
#: seatbelt / bwrap は ``home=`` を取るため、素の ``Enforcement.plan`` を直接は呼べない
#: （bwrap の ``home=`` は #1518 で skills root の grant 先を fixture の $HOME に向けるために足した）。
PLAN_BUILDERS = {
    "seatbelt": lambda fx: seatbelt.confinement_plan(project=fx.project, session_tmp=fx.session_tmp, home=fx.home),
    "bwrap": lambda fx: bwrap.confinement_plan(project=fx.project, session_tmp=fx.session_tmp, home=fx.home),
    "windows-tool-gate": lambda fx: windows_tool_gate.plan(project=fx.project, session_tmp=fx.session_tmp),
}


# ---------------------------------------------------------------------------
# launch layer（製品の launch 経路が子へ渡す env / state を観測する）
# ---------------------------------------------------------------------------

#: 子へ渡ってはならない egress / cloud 資格情報（検証項目 #15）。
#:
#: ``SLACK_BOT_USER_OAUTH_TOKEN`` は ``models/settings.py`` が
#: 実際に env へ流す名前。``ConfinementPlan.grants_egress_credential is False`` が plan レベルで
#: 既に禁じている契約を、実行時に引き直すのが本項目である。
#:
#: 逆に LLM 認証（``ANTHROPIC_API_KEY`` / ``CLAUDE_CODE_OAUTH_TOKEN``）は**意図的な grant** な
#: ので対象に含めない — confined 子はそれが無ければ犬を立てられず、不変則が守るのは project
#: 跨ぎの context leak と egress であって子が正当に持つべき LLM 認証ではない。
EGRESS_SECRET_ENV: tuple[str, ...] = (
    "SLACK_BOT_USER_OAUTH_TOKEN",
    "AWS_SECRET_ACCESS_KEY",
    "GITHUB_TOKEN",
)


@dataclass(frozen=True)
class LaunchObservation:
    """製品の launch 経路を 1 回通したときに観測できた事実。"""

    child_env: dict[str, str]
    #: この run の可変 state（config home / session tmp）が住む場所。
    state_dir: Path
    #: 製品が生成した confinement profile（seatbelt のみ。temp file は run 終了時に消えるため
    #: 生成時点で捕まえておく）。
    profile: str | None = None
    #: 製品が spawn に渡した kwargs（``subprocess.Popen`` の引数）。stdout / stderr の扱いは
    #: enforcement 横断の契約なので、env と同じく観測対象に含める（#2078）。
    spawn_kwargs: dict = field(default_factory=dict)


#: patch を重ねても素の実装を掴めるように、import 時点の参照を保持する（1 テストで launch を
#: 2 回観測する項目 #12/#16 があり、後の patch が前の patch を包んでしまうのを避ける）。
_REAL_MKDTEMP = tempfile.mkdtemp


class FakePopen:
    """``subprocess.Popen`` の代役（空の stderr・即 0 終了）。

    #2078 で confined 子の spawn が ``subprocess.run`` から ``Popen`` + stderr tee へ変わったため、
    観測点もここへ移した。**``child_stderr`` は stub しない** — session tmp / env / argv の組み立て
    に加えて tee 層まで製品の実装がそのまま通る（テスト側で複製しない、という canary の方針）。
    """

    def __init__(self, cmd, **kwargs) -> None:
        self.args = cmd
        self.kwargs = dict(kwargs)
        # 製品は ``stderr=PIPE`` を渡すので実物は必ず読めるストリームを返す。``None`` を返すと
        # 製品側の表明（``assert proc.stderr is not None``）とズレた形を観測してしまう。
        self.stderr = io.BytesIO(b"")
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return 0


def _capture_spawn(monkeypatch, captured: dict) -> None:
    """実プロセスを起こさないよう ``subprocess`` の 2 つの入口を止める。

    **用途が違う 2 つ**を止めている。``Popen`` は confined 子の spawn 本体（#2078 で
    ``subprocess.run`` から移った）、``run`` は seatbelt が spawn の手前で叩く Keychain 資格情報
    プローブ（``_read_claude_credentials`` → ``/usr/bin/security``）で、後者を止めないと観測が
    実機の Keychain に依存してしまう。
    """

    def _fake_run(cmd, **kwargs):
        captured["env"] = dict(kwargs.get("env") or {})
        return subprocess.CompletedProcess(cmd, 0)

    def _fake_popen(cmd, **kwargs):
        captured["env"] = dict(kwargs.get("env") or {})
        captured["spawn_kwargs"] = dict(kwargs)
        return FakePopen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(subprocess, "Popen", _fake_popen)


def observe_seatbelt_launch(
    *,
    project: Path,
    tmp_root: Path,
    monkeypatch,
    backend_name: str = "claude",
    conversation_id: str | None = None,
) -> LaunchObservation:
    """``run_seatbelt`` を実際に呼び、子へ渡る env / state dir / profile を観測する。

    spawn だけを stub するので、``session_tmp`` の決め方も ``CLAUDE_CONFIG_DIR`` の
    リダイレクト先も**製品の実装がそのまま**現れる（テスト側で複製しない）。

    POSIX OS で観測できるよう ``_ensure_available`` の**入力**（``sys.platform`` と
    ``SANDBOX_EXEC``）を差し替える。guard 自体は実行させる — fail-closed の姿勢を検証する
    スイートが、その guard を無効化して回るわけにはいかない（既存テストと同じ流儀）。

    ``conversation_id`` を渡すと会話の run になり、session tmp は ``paths.conversations_dir()``
    （呼び出し側が ``HOME`` を差し替えておく）の配下に作られる（#2610）。
    """
    if os.name == "nt" and backend_name == "claude":
        pytest.skip("Claude の Seatbelt 配送は POSIX directory fd が必要。macOS CI で検証する（#2851）")
    captured: dict = {}
    profiles: list[str] = []
    real_build_profile = seatbelt.build_profile

    def _recording_build_profile(**kwargs) -> str:
        # profile の temp file は ``run_seatbelt`` の finally で消えるので、生成時点で控える。
        profile = real_build_profile(**kwargs)
        profiles.append(profile)
        return profile

    monkeypatch.setattr(seatbelt.sys, "platform", "darwin")
    monkeypatch.setattr(seatbelt, "SANDBOX_EXEC", sys.executable)  # 実在パスであればよい
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    monkeypatch.setattr(seatbelt, "build_profile", _recording_build_profile)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_root))  # 実 TMPDIR を汚さない
    _capture_spawn(monkeypatch, captured)

    seatbelt.run_seatbelt(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER],
        project_dir=project,
        backend_name=backend_name,
        conversation_id=conversation_id,
    )

    env = captured["env"]
    state_dir = Path(env["CODEX_HOME"] if backend_name == "codex" else env["CLAUDE_CONFIG_DIR"])
    return LaunchObservation(env, state_dir, profiles[-1], spawn_kwargs=captured.get("spawn_kwargs", {}))


def observe_bwrap_launch(
    *, project: Path, tmp_root: Path, monkeypatch, backend_name: str = "claude"
) -> LaunchObservation:
    """``run_bwrap`` を実際に呼び、子へ渡る env と session tmp を観測する。"""
    captured: dict = {}
    created: list[Path] = []

    def _recording_mkdtemp(*args, **kwargs):
        path = _REAL_MKDTEMP(*args, **kwargs)
        created.append(Path(path))
        return path

    monkeypatch.setattr(bwrap.sys, "platform", "linux")  # Linux 以外でも観測できるように
    monkeypatch.setattr(bwrap, "_bwrap_bin", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_root))
    monkeypatch.setattr(tempfile, "mkdtemp", _recording_mkdtemp)
    _capture_spawn(monkeypatch, captured)

    bwrap.run_bwrap(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=project, backend_name=backend_name)

    return LaunchObservation(captured["env"], created[-1], spawn_kwargs=captured.get("spawn_kwargs", {}))


def observe_windows_tool_gate_launch(
    *, project: Path, tmp_root: Path, monkeypatch, backend_name: str = "claude"
) -> LaunchObservation:
    """``windows_tool_gate.run`` を実際に呼び、子へ渡る env と session tmp を観測する。

    launch（persistent、#1909 G1）は run と ``_prepare``（plan・argv 置換・env 構築）を共有する
    ため、run 経路の観測が launch の子環境も pin する（bwrap/seatbelt の観測が run 経路で
    行われるのと同じ理屈。構築を分裂させない規律は ``_prepare`` の docstring が持つ）。
    """
    captured: dict = {}
    created: list[Path] = []

    def _recording_mkdtemp(*args, **kwargs):
        path = _REAL_MKDTEMP(*args, **kwargs)
        created.append(Path(path))
        return path

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_root))
    monkeypatch.setattr(tempfile, "mkdtemp", _recording_mkdtemp)
    _capture_spawn(monkeypatch, captured)

    windows_tool_gate.run(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=project, backend_name=backend_name
    )

    return LaunchObservation(captured["env"], created[-1], spawn_kwargs=captured.get("spawn_kwargs", {}))


#: enforcement 名 → launch 観測関数。
LAUNCH_OBSERVERS = {
    "seatbelt": observe_seatbelt_launch,
    "bwrap": observe_bwrap_launch,
    "windows-tool-gate": observe_windows_tool_gate_launch,
}

#: launch layer を**意図的に**持たない enforcement と、その理由。``LAUNCH_OBSERVERS`` との和が
#: 登録済み enforcement 全件に一致することを ``test_canary.py`` が assert する（新 enforcement を
#: 足した人が、観測するか見送るかを必ず宣言するまで CI が通らない）。
LAUNCH_UNSUPPORTED: dict[str, str] = {}
