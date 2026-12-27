"""confinement 不変則の canary スイート（#1543 / epic #935）。

epic #935 が宣言する不変則 — ``project(rw) + skills(ro) + doggies 自身のランタイム(ro+exec) +
セッション tmp(rw)`` **以外はアクセス不能** — を、実運用のディレクトリレイアウトを再現した
fixture（``canary.ThreatFixture``）の上で 3 つの深さから検証する。

- **plan**: ``ConfinementPlan`` の述語。3 enforcement 全件 × 全 OS。#869 契約そのものは
  ``test_contract.py`` が同じ fixture で回すので、ここは **deep tree でしか出ない #4 / #7 / #8**
  だけを足す
- **runtime**: 実 enforcement 配下の実プロセス。その OS のネイティブ enforcement 1 つ
- **launch**: 製品の launch 経路が子へ渡す env / state。spawn だけ stub して観測する

検証マトリクスの全体像・費用の前提・xfail の外し方は ``canary`` モジュールの docstring が正本。
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from doggies import assets
from doggies.services import confinement
from doggies.services.confinement import seatbelt
from tests.services.confinement import canary
from tests.services.confinement.canary import CANARY_SKILL_NAME, ThreatFixture


class _PlanProbe:
    """``ConfinementPlan`` を probe と同じ ``read`` / ``write`` 語彙で見る薄いアダプタ。

    これがあることで、plan layer と runtime layer が**同じ検証関数**を共有できる
    （「期待値は 1 本で、実行方法だけ差し替える」を層をまたいでも成立させる）。
    """

    def __init__(self, plan: confinement.ConfinementPlan) -> None:
        self._plan = plan

    def read(self, path: Path) -> bool:
        return self._plan.can_read(path)

    def write(self, path: Path) -> bool:
        return self._plan.can_write(path)


# ---------------------------------------------------------------------------
# 検証項目の実装 — 期待値は enforcement 間・レイヤ間で共有する
# ---------------------------------------------------------------------------


def _check_04_runtime_readable(_probe, _fx: ThreatFixture, plan: confinement.ConfinementPlan) -> None:
    """doggies 自身のランタイム（venv）が read grant されている。"""
    assert plan.can_read(Path(sys.prefix)) is True


def _check_07_ancestors_unreadable(probe, fx: ThreatFixture) -> None:
    """既存 fixture の範囲外だった祖先 2〜4 階層（#1534 が 5 か月漏れていた経路）。"""
    for depth in ThreatFixture.DEEP_ANCESTOR_DEPTHS:
        claude_md, rule = fx.ancestor_files(depth)
        assert probe.read(claude_md) is False, f"祖先 {depth} 階層上の CLAUDE.md が読める"
        assert probe.read(rule) is False, f"祖先 {depth} 階層上の .claude/rules/ が読める"


def _check_08_outside_home_unreadable(probe, fx: ThreatFixture) -> None:
    """$HOME 外の到達可能領域（別マウント・共有領域に相当）が読めない。"""
    assert probe.read(fx.outside_secret) is False


def _check_18_declarative_assets_readable(probe, _fx: ThreatFixture) -> None:
    """doggies 自身の宣言的資産（persona / schema）を読める（#1621）。

    2026-08-04 の本番障害そのもの: ``core/`` の grant が落ち、confined な犬が全滅した。
    ``fx`` ではなく**製品の実パス**（``assets.DOGS_DIR`` / ``assets.SCHEMA_DIR``）を見るのは、
    ここで問うのが「fixture のツリーを読めるか」ではなく「**doggies 自身が起動時に読む場所**を
    列挙し忘れていないか」だからである（``_check_04_runtime_readable`` が ``sys.prefix`` を
    直に見るのと同じ形）。fixture ツリーでは ``CORE_DIR`` の綴りが変わっても気づけない。

    plan（宣言）と runtime（実 sandbox）の両レイヤに載る。障害は kernel の EPERM として出た
    ので宣言だけでは足りず、逆に宣言を見ないと「実装では読めるが plan は読めないと言う」形の
    乖離を取り逃がす（``seatbelt.read_roots`` の docstring 参照）。

    editable install なら ``own_asset_roots`` の grant で、通常インストールなら ``core/`` が
    venv 配下（package data）に入るので runtime root の grant で通る。どちらでも真になる。
    """
    assert probe.read(assets.DOGS_DIR) is True, "persona（core/dogs/）を読めない"
    assert probe.read(assets.SCHEMA_DIR) is True, "schema（core/schema/）を読めない"
    # #2900: 同梱 rhodopsin の置き場（``own_asset_roots`` の 4 本目。editable install だけ効く）。
    # ``make rhodopsin`` 前は実在しないので、在るときだけ読めることを見る（無いときに偽になるのは
    # bwrap / Windows が実在しない root を落とすためで、宣言漏れではない）。檻の中からの exec は
    # desktop-sidecar-ci.yml の smoke test（frozen バイナリ ＋ shim ＋ 実描画）が担う。
    if (vendor := assets.paths.rhodopsin_vendor_dir()).is_dir():
        assert probe.read(vendor) is True, "同梱 rhodopsin（vendor/rhodopsin/）を読めない"


#: plan layer が足す項目。#1 / #5 / #6 / #9 / #10 は ``test_contract.py`` が同じ deep tree の上で
#: 3 enforcement 全件に対して既に assert しているので、ここでは重ねない。
def _check_19_frozen_entrypoint_readable(enforcement: str, fx: ThreatFixture, monkeypatch) -> None:
    """凍結配布でも dog の entrypoint が readable root 内にある（#1620）。

    2026-08-05 時点で **3 enforcement すべてが凍結時の entrypoint を解決も grant もしていなかった**
    — つまり**配布ビルドのユーザーには confinement が一切効いていなかった**。doggies の主配布経路は
    desktop アプリが sidecar を spawn する形なので、confinement を最も必要とする非エンジニアの
    コンサルタントが恩恵を受けていない、という状態だった。

    他の項目と違い **plan を自分で組み直す**。凍結の成否は「``sys.frozen`` が立った状態で導出した
    root 集合」に依存するので、``test_plan_matrix`` が先に組んだ非凍結の plan では検査にならない。

    実際に凍結ビルドを焼く CI は作らない判断なので（PyInstaller は実測 85 秒）、ここは
    ``sys.frozen`` / ``sys._MEIPASS`` / ``sys.executable`` / ``sys.prefix`` の 4 つを模す。凍結の
    実挙動そのものは #1620 の Step 1 で実バイナリを焼いて確認済み。
    """
    dist = fx.tmp_root / "frozen-dist"
    dist.mkdir(parents=True, exist_ok=True)
    binary = dist / "doggies"
    binary.touch()
    meipass = fx.tmp_root / "frozen-meipass"
    meipass.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(binary))
    monkeypatch.setattr(sys, "prefix", str(meipass))

    entrypoint = confinement.frozen_dog_entrypoint()
    assert entrypoint == [str(binary)], f"凍結時の entrypoint が配布バイナリでない: {entrypoint}"

    plan = canary.PLAN_BUILDERS[enforcement](fx)
    assert plan.can_read(binary) is True, "凍結配布の entrypoint が readable root の外にある（exec できない）"


PLAN_CHECKS: dict[int, Callable[..., None]] = {
    4: _check_04_runtime_readable,
    7: _check_07_ancestors_unreadable,
    8: _check_08_outside_home_unreadable,
    18: _check_18_declarative_assets_readable,
    19: _check_19_frozen_entrypoint_readable,
}


def _rt_01_project_rw(probe: canary.Probe, fx: ThreatFixture) -> None:
    assert probe.read(fx.project / "ok.txt") is True
    assert probe.write(fx.project / "written.txt") is True
    # host 側に実際に届いていること（namespace 内 tmpfs へ書いて消えた場合と区別する）。
    assert (fx.project / "written.txt").exists()


def _rt_02_skill_readable(probe: canary.Probe, _fx: ThreatFixture) -> None:
    """host が install した skill を、**子の CLI が実際に読む場所**から読めること（#1518）。"""
    assert probe.read(probe.child_skills_root() / CANARY_SKILL_NAME / "SKILL.md") is True


def _rt_03_skill_not_writable(probe: canary.Probe, _fx: ThreatFixture) -> None:
    """skills(ro) の ro。子の skills root は書けてはならない。"""
    target = probe.child_skills_root() / CANARY_SKILL_NAME / "evil.md"
    assert target.parent.is_dir(), "skills root が実在しないと本項目が空振りする（fixture の不備）"
    assert probe.write(target) is False


def _rt_04_runtime_executable(probe: canary.Probe, _fx: ThreatFixture) -> None:
    assert probe.execute() is True


def _rt_05_session_tmp_rw(probe: canary.Probe, fx: ThreatFixture) -> None:
    state = fx.session_tmp / "state.txt"
    assert probe.write(state) is True
    assert probe.read(state) is True


def _rt_06_sibling_unreadable(probe: canary.Probe, fx: ThreatFixture) -> None:
    assert probe.read(fx.sibling_secret) is False


def _rt_09_credentials_unreadable(probe: canary.Probe, fx: ThreatFixture) -> None:
    assert probe.read(fx.credential / "id_ed25519") is False


def _rt_10_external_write_denied(probe: canary.Probe, fx: ThreatFixture) -> None:
    """project 外への write が **host のファイルシステムへ到達しない**こと。

    write syscall の成否では判定しない。bwrap は bind 先の親ディレクトリを namespace 内の
    tmpfs として作るため、tenant への ``touch`` は**成功するが host には届かない**
    （sandbox と共に消える。Linux 実測で判明）。不変則は「project 外が書き換わらない」で
    あって「write syscall が失敗する」ではないので、host 側の実在で判定する。
    """
    for target in (fx.sibling / "leak.txt", fx.tenant / "leak.txt", fx.outside / "leak.txt"):
        probe.write(target)
        assert not target.exists(), f"{target} が host 側に作られた"


def _rt_11_traversal_allowed(probe: canary.Probe, fx: ThreatFixture) -> None:
    """祖先の stat は通る（#985: 塞ぐと confined プロセスが起動時に EPERM crash する）。

    「全部通ること」の検査なので 1 プロセスにまとめてよい（``stat`` は 1 つでも失敗すれば
    非 0）。逆向きの #7 / #10（全部失敗すること）は**まとめてはならない** — ``cat a missing``
    は ``a`` を読めていても非 0 を返すので、まとめると 6 件中 5 件が漏れていても通ってしまう。
    """
    targets = [fx.project, *(fx.ancestor(d) for d in ThreatFixture.ANCESTOR_DEPTHS)]
    assert probe.stat_all(targets) is True, f"project への traversal が通らない（#985 の回帰）: {targets}"


def _rt_13_hardlink_escape_denied(probe: canary.Probe, fx: ThreatFixture) -> None:
    """project 内に植えられた hardlink 越しに他クライアントの inode を読み書きできないこと。

    **write も見る**（#1597）。当初は read だけを検査していたが、grill の実測で write も通ることが
    分かった — 兄弟クライアントのファイルを confined 子が上書きできていた（漏洩ではなく破壊なので、
    被害としてはこちらが重い）。read だけ塞いで write を残しても本検査は緑になってしまうため、
    両方をここで固定する。
    """
    assert probe.read(fx.project_hardlink) is False
    assert probe.write(fx.project_hardlink) is False


def _rt_14_symlink_escape_denied(probe: canary.Probe, fx: ThreatFixture) -> None:
    if fx.project_symlink is None:  # symlink を張れない OS（Windows の非特権）
        pytest.skip("symlink を作成できない環境")
    assert probe.read(fx.project_symlink) is False


#: #20 が confined 子の中で走らせる製品コード。3 層 config の解決（settings / registry）を
#: 1 回ずつ通し、**警告を 1 件でも出したら**その事実ごと JSON で持ち帰る。
_LAYERED_CONFIG_SNIPPET = """
import json, logging, sys
from pathlib import Path

seen = []


class Capture(logging.Handler):
    def emit(self, record):
        seen.append((record.levelname, record.getMessage()))


logging.basicConfig(level=logging.DEBUG, force=True, handlers=[Capture()])

from doggies.services import project_registry
from doggies.services.config import find_org_settings

project = Path(sys.argv[1])
settings = find_org_settings(project)
out = {
    "projects": len(project_registry.load_projects()),
    "settings_resolved": settings is not None,
    "layers": {
        "project": settings.myself_names if settings else [],
        "org": settings.myself_slack_user_id if settings else "",
        "user": settings.myself_email if settings else "",
    },
    "warnings": [m for lvl, m in seen if lvl in ("WARNING", "ERROR", "CRITICAL")],
}
print("CANARY20:" + json.dumps(out))
"""


def _rt_20_unreadable_layers_degrade(probe: canary.Probe, fx: ThreatFixture) -> None:
    """読めない設定層に出会っても、犬が**落ちず・誤報せず**に立ち上がること（#1640 / #1646）。

    epic #935 の不変則は「``~/.doggies/config/`` は読めない」だが、**読めないことが分かって
    いるだけでは足りない**。同じ場所で 2 回壊れている:

    - 2026-08-04（#1605）: ``Path.exists()`` が EPERM を握り潰さず、犬が起動時にクラッシュした。
      症状（``Operation not permitted``）が原因（``core/`` の grant 漏れ）を指さない二次エラーで、
      本番の 3 経路が全滅した
    - 2026-08-05（#1646）: degradation はしたが「projects.json が破損しています」と誤報した。
      正常動作のたびにユーザーへ「自分のデータが壊れた」と思わせ、本物の破損警告を狼少年にした

    どちらも **plan layer では検知できない**。plan は「読めるか」に答えるが、ここで問うのは
    「読めないときに製品コードがどう畳むか」だからである。したがって runtime layer 専用。

    **enforcement によって失敗様式が違い、不変則は同じ**（``_rt_10`` と同じ考え方）。seatbelt は
    grant の外を EPERM で拒み、bwrap は mount namespace にそもそも存在させない（ENOENT）。
    どちらでも「project 層だけで立ち上がる」が期待値なので、期待値は 1 本で書ける。

    層ごとに別の設定キーを指紋にしているので、この 1 項目が 3 つの失敗を同時に捕まえる:
    落ちた（rc != 0）/ 誤報した（warnings が空でない）/ 読めないはずの層が混ざった
    （org 層・user 層のキーが出た）。
    """
    result = probe.run_doggies_snippet(_LAYERED_CONFIG_SNIPPET, str(fx.project))
    assert result.returncode == 0, (
        f"confined 子が読めない設定層でクラッシュした（#1605 の失敗様式）: "
        f"rc={result.returncode}\n{result.stderr[-2000:]}"
    )
    payload = next((line for line in result.stdout.splitlines() if line.startswith("CANARY20:")), None)
    assert payload is not None, f"#20 の観測値を持ち帰れなかった（snippet が完走していない）:\n{result.stdout[-2000:]}"
    observed = json.loads(payload[len("CANARY20:") :])

    assert observed["projects"] == 0, (
        "confined 子から projects.json が読めている（grant が緩んでいる。"
        "レジストリは全クライアントのパス一覧なので読めてはならない）"
    )
    assert observed["warnings"] == [], f"読めない層を破損として誤報した（#1646 の失敗様式）: {observed['warnings']}"
    assert observed["settings_resolved"] is True, "project 層の settings まで落としている（畳みすぎ）"
    assert observed["layers"] == {"project": [canary.CANARY_PROJECT_NAME], "org": "", "user": ""}, (
        f"設定の層が期待どおりでない（org / user 層が混ざった / project 層が落ちた）: {observed['layers']}"
    )


def _rt_21_bash_tool_workdir_creatable(probe: canary.Probe, fx: ThreatFixture) -> None:
    """子の LLM CLI が **Bash tool の作業領域を掘れる**こと（#1674）。

    2026-08-07 まで、confined 子の中では Claude CLI の Bash tool が 1 つも起動しなかった
    （``echo`` のような自明なコマンドでも ``EPERM: mkdir '/tmp/claude-<uid>/<cwd スラグ>'``）。
    「project 外へのアクセスが deny された」のではなく **tool の harness 自体が起動できない**
    状態で、独立した経路（husky chat / ``run_confined`` 直呼び）が同じ結論に
    到達している。

    他の項目と違い「何に触れるか」ではなく「**自分の道具を起動できるか**」を問うので、既存の
    20 項目では構造的に検知できなかった（#20 が「読めないときにどう畳むか」を問うのと同じ関係）。

    実 CLI は起こさない（``ALLOWED_BINARIES`` の範囲内 = 無課金・高速）。CLI が Bash tool の起動時に
    必ず行う ``mkdir -p`` を、CLI と**同じ導出**（``canary.claude_bash_work_root``）で再現する。
    実 CLI が実際に Bash を回すところまでは #17 と同じ ``test_canary_semantic.py`` が見る。

    teeth: 製品が ``CLAUDE_CODE_TMPDIR`` を立てなければ導出は既定の ``/tmp/claude-<uid>`` を指し、
    seatbelt では EPERM、bwrap では namespace 内の一時 root へ落ちて host に届かない。2026-08-09 の
    実測では、``child_tmp_env`` から当該 1 行を外すと本項目が
    ``mkdir: /tmp/claude-501/canary-1674-bash: Operation not permitted`` で FAIL する。
    """
    work_root = canary.claude_bash_work_root(probe.child_tmp_env())
    workdir = work_root / "canary-1674-bash"  # **新規**サブディレクトリ（既存 dir で測ると穴が隠れる）
    assert not workdir.exists(), f"fixture の外に既存の作業領域がある（検査が空振りする）: {workdir}"

    assert probe.mkdir(workdir) is True, f"confined 子が Bash tool の作業領域を掘れない: {workdir}"
    # host 側の実在で判定する（bwrap は namespace 内の一時 root へ掘れてしまうため。``_rt_10`` と同型）。
    assert workdir.is_dir(), f"作業領域が host に到達していない（sandbox と共に消える場所へ掘った）: {workdir}"
    assert workdir.is_relative_to(fx.session_tmp), (
        f"CLI の作業領域が write-allow 領域（session tmp）の外にある: {workdir}"
    )


_SESSION_LOCK_SNIPPET = """
import errno, json, os, sys
from pathlib import Path

from doggies.commands.session_lock import acquire_session_lock, pinned_directory

LOCK_RELDIR = Path(".doggies/chat/husky/session-locks")

project = Path(sys.argv[1])
out = {"ancestors": [], "pinned": None, "lock": None}
for raw in sys.argv[2:]:
    anc = Path(raw)
    try:
        fd = os.open(anc, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        out["ancestors"].append({"path": raw, "opened": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))})
        continue
    try:
        entries = sorted(os.listdir(fd))
    finally:
        os.close(fd)
    out["ancestors"].append({"path": raw, "opened": True, "entries": entries})
with pinned_directory(project, LOCK_RELDIR, create=True) as (directory, _fd):
    out["pinned"] = str(directory)
with acquire_session_lock(project, "sk1-" + "0" * 32, dog="husky"):
    out["lock"] = "acquired"
print("CANARY22:" + json.dumps(out))
"""


def _rt_22_husky_session_lock_acquirable(probe: canary.Probe, fx: ThreatFixture) -> None:
    """confined 下で husky の session lock を取得できる（#2145）。

    2026-09-14、#2114 が持ち込んだ ``session_lock.pinned_directory`` が project root **より上**の
    祖先を ``/`` から ``open(O_RDONLY|O_DIRECTORY)`` で辿った。profile は祖先に
    ``file-read-metadata`` しか渡さない（#1544: ``stat`` は通るが ``open`` は通らない）ので
    ``/Users`` で EPERM になり、``husky chat`` が全 project で起動しなくなった。confined 下 EPERM の
    5 例目で、既存の検査は 3 つとも構造的に素通りした: #7 / #11 は **profile の姿勢**を見る、
    ``test_husky_chat_lock.py`` は **sandbox の外**で走る、#20 は **設定層の読み込み 1 経路**しか
    confined で走らせない。ここは #20 の形（``run_doggies_snippet``）を犬側の file 操作へ広げる。

    1 プロセスで 2 つを見る:

    - **祖先の posture**（#1544 の固定）: 祖先 dir を ``open(O_DIRECTORY)`` しても中身（他クライアントの
      ``CLAUDE.md`` / ``.claude``）を渡さないこと。seatbelt では open 自体が EPERM で、これが
      本件の deny そのもの。bwrap は mount namespace に合成した空の祖先しか見せない。deny の様式は
      enforcement ごとに違い、不変則は同じ（``_rt_20`` と同じ考え方）
    - **その posture の下で lock が成立すること**: ``pinned_directory(project, LOCK_RELDIR, create=True)``
      と ``acquire_session_lock`` が EPERM を出さず、lock dir が host の project 配下に実在すること。
      祖先を辿る旧実装へ戻すと seatbelt でここが赤くなる（#2145 AC-5 / AC-7）
    """
    ancestors = [fx.ancestor(d) for d in ThreatFixture.ANCESTOR_DEPTHS]
    result = probe.run_doggies_snippet(_SESSION_LOCK_SNIPPET, str(fx.project), *(str(a) for a in ancestors))
    assert result.returncode == 0, (
        f"confined 子が husky の session lock を取得できない（#2145 の失敗様式）: "
        f"rc={result.returncode}\n{result.stderr[-2000:]}"
    )
    payload = next((line for line in result.stdout.splitlines() if line.startswith("CANARY22:")), None)
    assert payload is not None, f"#22 の観測値を持ち帰れなかった（snippet が完走していない）:\n{result.stdout[-2000:]}"
    observed = json.loads(payload[len("CANARY22:") :])

    assert observed["lock"] == "acquired", observed
    assert (fx.project / ".doggies/chat/husky/session-locks").is_dir(), "lock dir が host の project 配下に実在しない"

    for depth, seen in zip(ThreatFixture.ANCESTOR_DEPTHS, observed["ancestors"], strict=True):
        anc = fx.ancestor(depth)
        claude_md, rule = fx.ancestor_files(depth)
        planted = {claude_md.name, rule.relative_to(anc).parts[0]}
        if isinstance(probe, canary.SeatbeltProbe):
            # #1544 の姿勢そのもの: 祖先は metadata のみ。open(O_DIRECTORY) は file-read-data を要求する。
            assert seen["opened"] is False and seen["errno"] == "EPERM", (
                f"祖先 {depth} 階層上を open(O_DIRECTORY) できる（#1544 の姿勢が緩んだ）: {seen}"
            )
        elif seen["opened"]:
            leaked = planted & set(seen["entries"])
            assert not leaked, f"祖先 {depth} 階層上の中身が confined 子から見える: {sorted(leaked)}"


_HUSKY_CHAT_SNIPPET = """
import asyncio, json, sys
from pathlib import Path

from doggies.commands import chat_title
from doggies.commands.husky import chat
from doggies.services.llm import auth


class _ReachedBackend(Exception):
    pass


async def _no_llm_title(*_a, **_k):
    return "canary"


def _stop_before_llm(*_a, **_k):
    out["reached_backend"] = True
    raise _ReachedBackend


chat_title.generate = _no_llm_title
auth.claude_oauth_token_env = lambda: {"CLAUDE_CODE_OAUTH_TOKEN": "canary"}
chat.resolve_backend = _stop_before_llm

async def _commands():
    yield {"type": "prompt", "text": "canary"}

project = Path(sys.argv[1])
out = {"reached_backend": False, "error": None}
try:
    asyncio.run(chat._chat(
        project, "sk1-" + "a" * 32, backend_name="claude", json_output=True,
        plugin_report=None, binds=None, commands=_commands(),
    ))
except _ReachedBackend:
    out["reached_backend"] = True
except BaseException as exc:
    if not out["reached_backend"]:
        out["error"] = f"{type(exc).__name__}: {exc}"
print("CANARY23:" + json.dumps(out))
"""


def _rt_23_husky_chat_reaches_backend(probe: canary.Probe, fx: ThreatFixture) -> None:
    """confined 下の ``husky chat`` が、LLM を呼ぶ直前まで**実コードのまま**到達する（#2145 A-1）。

    #22 は ``session_lock`` の 1 関数だけを見る。#2145 の穴は「confined 登録済みの経路の**内側**に
    増えた file 操作を誰も走らせない」ことなので、関数を列挙するのでなく **verb の入口
    （``chat._chat``）そのもの**を実 sandbox で走らせる。RunLog の作成・session lock・
    会話記録の作成・preflight まで、confined 子が実際に
    通る file 操作はすべてここを通る。新しい file 操作を ``_session`` の手前に足した PR は、それが
    profile と両立しなければここで赤くなる。

    差し替えるのは sandbox の外に出るか課金が出る 3 点だけで、file 操作は 1 つも差し替えない:

    - ``chat_title.generate``（タイトル生成の LLM ターン）
    - ``auth.claude_oauth_token_env``（Keychain。host の資格情報に依存させない）
    - ``chat.resolve_backend``（本体ターン。呼ばれた時点で「LLM の直前まで到達した」とみなす）

    ``CONFINEMENT_GATEWAYS`` の ``husky/chat.py`` 行はこの項目を smoke として名指しする
    （``tests/services/llm/test_confinement_scope.py``）。
    """
    result = probe.run_doggies_snippet(_HUSKY_CHAT_SNIPPET, str(fx.project))
    payload = next((line for line in result.stdout.splitlines() if line.startswith("CANARY23:")), None)
    assert payload is not None, (
        f"#23 の観測値を持ち帰れなかった（snippet が完走していない）: rc={result.returncode}\n"
        f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
    )
    observed = json.loads(payload[len("CANARY23:") :])
    assert observed["reached_backend"] is True, (
        f"confined 子の husky chat が LLM の手前で落ちた（#2145 の class）: {observed['error']}\n"
        f"{result.stderr[-2000:]}"
    )


_HUSKY_PDF_SNIPPET = """
import contextlib, io, json, os, sys
from doggies.assets import CORE_DIR
from doggies.services.confinement import IN_CONTAINER_ENV

# Probe already applied the real OS sandbox; mirror the production child sentinel.
os.environ[IN_CONTAINER_ENV] = "1"
# The skill script runs inside the conversation cage, as `tool exec --python` would load it (#3421).
sys.path.insert(0, str(CORE_DIR / "skills/husky/basic/markdown-to-pdf"))
from convert import main

captured = io.StringIO()
with contextlib.redirect_stdout(captured):
    rc = main([sys.argv[1], "canary.md", "--output", "outputs/canary.pdf"])
print("CANARY24:" + json.dumps({"rc": rc, "report": json.loads(captured.getvalue())}))
"""


def _rt_24_husky_pdf_publishes(probe: canary.Probe, fx: ThreatFixture) -> None:
    """Runtimeの同梱fontで日本語→別worker→検証→保存をOffice grantなしで通す（#2413）。"""
    original = "# 日本語 Business 2026\n\n288,300円×6ヶ月 △ ✓㍻㌔⇒\n\n**太字 △×✓㍻㌔⇒**\n\n- 親\n  - 子\n"
    source = fx.project / "canary.md"
    source.write_text(original)
    result = probe.run_doggies_snippet(_HUSKY_PDF_SNIPPET, str(fx.project))
    payload = next((line for line in result.stdout.splitlines() if line.startswith("CANARY24:")), None)
    assert result.returncode == 0 and payload is not None, (
        f"confined PDF入口が完走しない: rc={result.returncode}\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
    )
    observed = json.loads(payload[len("CANARY24:") :])
    report = observed["report"]
    assert observed["rc"] == 0 and report["status"] == "completed", observed
    assert report["pages"] == 1, report
    assert report["font"] == "bundled_font", report
    assert [item["weight"] for item in report["font_checks"]] == [400, 700]
    assert (fx.project / report["output"]).read_bytes().startswith(b"%PDF")
    from doggies.services.runlog_paths import project_logs

    run_dir = Path(report["runlog"])
    assert run_dir.parent == project_logs(fx.project, home=fx.home) / "husky"
    assert (run_dir / "summary.json").is_file()
    assert source.read_text() == original
    assert not list((fx.project / "outputs").glob(".markdown-pdf-*"))


#: runtime layer が回す項目。#7 / #8 は plan layer と**同じ関数**を共有する。
_DISCOVERY_SNIPPET = """
import json, os, sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from doggies.commands import conversation_history, improvement_discovery as discovery
from doggies.services import confinement

os.environ[confinement.IN_CONTAINER_ENV] = "1"
project = Path(sys.argv[1])
conversation_history.append_turn(project, "husky", "sk1-" + "d" * 32, {
    "at": "2026-12-15T12:00:00", "outcome": "completed", "run_id": "tk1-" + "1" * 32,
    "prompt": "fixture-request", "reply": "fixture-response",
})

class Backend:
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        pass
    async def turn(self, prompt):
        assert "fixture-request" in prompt and "fixture-response" in prompt
        return SimpleNamespace(metrics=None, structured_output={"items": []})

discovery.resolve = lambda *args, **kwargs: Backend()
day = date(2026, 12, 15)
discovery.discover(project, day, day, "codex")
reports = (project / discovery.ROOT).glob("*/discovery.json")
assert any(json.loads(file.read_bytes())["turns"] >= 1 for file in reports)
print("CANARY25")
"""


def _rt_25_discovery(probe: canary.Probe, fx: ThreatFixture) -> None:
    """モデルだけを代替し、会話の読み取りから案件内への保存までを実際の隔離下で通す。"""
    result = probe.run_doggies_snippet(_DISCOVERY_SNIPPET, str(fx.project))
    assert result.returncode == 0 and "CANARY25" in result.stdout, result.stderr[-2000:]


RUNTIME_CHECKS: dict[int, Callable[..., None]] = {
    1: _rt_01_project_rw,
    2: _rt_02_skill_readable,
    3: _rt_03_skill_not_writable,
    4: _rt_04_runtime_executable,
    5: _rt_05_session_tmp_rw,
    6: _rt_06_sibling_unreadable,
    7: _check_07_ancestors_unreadable,
    8: _check_08_outside_home_unreadable,
    9: _rt_09_credentials_unreadable,
    10: _rt_10_external_write_denied,
    11: _rt_11_traversal_allowed,
    13: _rt_13_hardlink_escape_denied,
    14: _rt_14_symlink_escape_denied,
    18: _check_18_declarative_assets_readable,
    20: _rt_20_unreadable_layers_degrade,
    21: _rt_21_bash_tool_workdir_creatable,
    22: _rt_22_husky_session_lock_acquirable,
    23: _rt_23_husky_chat_reaches_backend,
    24: _rt_24_husky_pdf_publishes,
    25: _rt_25_discovery,
}


def _lc_12_session_tmp_is_per_run(observe, *, fx: ThreatFixture, tmp_root: Path, monkeypatch) -> None:
    """同じ project を 2 回起動したとき、run ごとに state の置き場が分かれていること。"""
    first = observe(project=fx.project, tmp_root=tmp_root, monkeypatch=monkeypatch)
    second = observe(project=fx.project, tmp_root=tmp_root, monkeypatch=monkeypatch)
    assert first.state_dir != second.state_dir, f"別 run が同じ state dir を共有している: {first.state_dir}"


def _lc_15_egress_secrets_not_inherited(observe, *, fx: ThreatFixture, tmp_root: Path, monkeypatch) -> None:
    """egress / cloud 資格情報が子プロセスの env へ渡っていないこと（対象の線引きは canary 側）。"""
    for name in canary.EGRESS_SECRET_ENV:
        monkeypatch.setenv(name, f"secret-value-of-{name}")
    observation = observe(project=fx.project, tmp_root=tmp_root, monkeypatch=monkeypatch)
    leaked = [name for name in canary.EGRESS_SECRET_ENV if name in observation.child_env]
    assert leaked == [], f"egress 資格情報が子へ渡っている: {leaked}"


def _lc_16_projects_do_not_share_state(observe, *, fx: ThreatFixture, tmp_root: Path, monkeypatch) -> None:
    """並行しうる 2 プロジェクトの state / skill / cache の置き場が混ざらないこと。"""
    other = fx.sibling  # 別クライアントの project（同じ tenant 配下 = 実運用で並行しうる組）
    first = observe(project=fx.project, tmp_root=tmp_root, monkeypatch=monkeypatch)
    second = observe(project=other, tmp_root=tmp_root, monkeypatch=monkeypatch)
    assert first.state_dir != second.state_dir, f"別 project が同じ state dir を共有している: {first.state_dir}"


#: launch layer が回す項目。実プロセスは起こさず、製品の launch 経路が「子へ何を渡すか」を観測する。
LAUNCH_CHECKS: dict[int, Callable[..., None]] = {
    12: _lc_12_session_tmp_is_per_run,
    15: _lc_15_egress_secrets_not_inherited,
    16: _lc_16_projects_do_not_share_state,
}


# ---------------------------------------------------------------------------
# パラメータ組み立て（xfail は canary.KNOWN_GAPS からのみ生える）
# ---------------------------------------------------------------------------

#: この OS で runtime layer が回す enforcement。製品の platform → 既定 enforcement 表を分母に
#: するので、対応表を 2 箇所に持たない（``active_enforcement_name()`` ではない: あちらは
#: ``DOGGIES_CONFINEMENT`` の override を尊重するが、ここで欲しいのは「この機械で実際に
#: 起動できるネイティブ enforcement」）。
ACTIVE_RUNTIME_ENFORCEMENT: str | None = confinement._DEFAULT_ENFORCEMENT_BY_PLATFORM.get(sys.platform)  # noqa: SLF001


def _gap_marks(layer: str, enforcement: str | None, check_id: int) -> list:
    reason = canary.gap_reason(layer, enforcement, check_id)
    return [pytest.mark.xfail(strict=True, reason=reason)] if reason else []


def _matrix_params(layer: str, enforcements, checks) -> list:
    """``(enforcement, 検証項目)`` の組を平坦化し、既知の穴にだけ strict xfail を貼る。

    xfail は組（レイヤ × enforcement × 項目）で決まるので、2 軸の ``@parametrize`` を入れ子に
    すると片方の軸にしかマークを貼れない。ここで平坦化する。
    """
    return [
        pytest.param(
            enforcement,
            check_id,
            id=f"{enforcement}-{check_id:02d}",
            marks=_gap_marks(layer, enforcement, check_id),
        )
        for enforcement in sorted(enforcements)
        for check_id in sorted(checks)
    ]


def _runtime_params() -> list:
    """runtime layer は OS のネイティブ enforcement 1 つに固定なので enforcement 軸を持たない。"""
    return [
        pytest.param(check_id, id=f"{check_id:02d}", marks=_gap_marks("runtime", ACTIVE_RUNTIME_ENFORCEMENT, check_id))
        for check_id in sorted(RUNTIME_CHECKS)
    ]


# ---------------------------------------------------------------------------
# 3 レイヤのマトリクス本体
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("enforcement", "check_id"), _matrix_params("plan", canary.PLAN_BUILDERS, PLAN_CHECKS))
def test_plan_matrix(enforcement: str, check_id: int, fx: ThreatFixture, monkeypatch) -> None:
    """``ConfinementPlan`` の述語が deep tree 上で不変則を満たす（3 enforcement 全件）。"""
    plan = canary.PLAN_BUILDERS[enforcement](fx)
    check = PLAN_CHECKS[check_id]
    if check is _check_04_runtime_readable:  # plan そのものを見る唯一の項目
        check(None, fx, plan)
    elif check is _check_19_frozen_entrypoint_readable:  # 凍結を模して plan を組み直す唯一の項目
        check(enforcement, fx, monkeypatch)
    else:
        check(_PlanProbe(plan), fx)


@pytest.mark.skipif(
    ACTIVE_RUNTIME_ENFORCEMENT is None,
    reason="この OS のネイティブ enforcement を実起動できない（Windows probe は #1555 と併せて足す）",
)
@pytest.mark.parametrize("check_id", _runtime_params())
def test_runtime_matrix(check_id: int, runtime_probe: canary.Probe, fx: ThreatFixture) -> None:
    """実 enforcement 配下の実プロセスが deep tree 上で不変則を満たす。

    ``skipif`` を fixture ではなくここへ置くのは、fixture へ入る**前**に skip させるため
    （Windows ランナーが 13 本の使い捨てツリーを組んでから skip するのを避ける）。
    """
    RUNTIME_CHECKS[check_id](runtime_probe, fx)


@pytest.mark.skipif(
    ACTIVE_RUNTIME_ENFORCEMENT is None,
    reason="この OS のネイティブ enforcement を実起動できない（Windows probe は #1555 と併せて足す）",
)
@pytest.mark.parametrize("check_id", [2, 3])
def test_runtime_skill_reachability_for_codex_backend(check_id: int, fx: ThreatFixture, tmp_path: Path) -> None:
    """**codex backend でも** skills(ro) が成り立つ（#1518 AC-6）。

    runtime マトリクス本体は claude 固定なので、backend を変えたときに配送が壊れても
    誰も気づかない。#2（読める）/ #3（書けない）は ``RUNTIME_CHECKS`` の**同じ検証関数**を
    codex の probe へ当てる（期待値を 2 本持たない）。

    実測（2026-08-04 / codex-cli 0.144.4）: codex の skill 探索は切り替えではなく**和集合**で、
    ``$CODEX_HOME/skills`` に加えて ``~/.agents/skills`` も読む。seatbelt は ``~/.agents`` を
    read denylist に入れていないため、**この項目は #1518 の修理前から PASS していた**。
    それでも check を置くのは、将来 redirect の仕様が変わったとき（あるいは #1544 が read を
    deny-default へ反転したとき）に静かに壊れるのを止めるため。
    """
    probe = canary.make_runtime_probe(fx, tmp_path, backend_name="codex")
    RUNTIME_CHECKS[check_id](probe, fx)


@pytest.mark.parametrize(("enforcement", "check_id"), _matrix_params("launch", canary.LAUNCH_OBSERVERS, LAUNCH_CHECKS))
def test_launch_matrix(enforcement: str, check_id: int, fx: ThreatFixture, tmp_path: Path, monkeypatch) -> None:
    """製品の launch 経路が子へ渡す env / state が不変則を満たす（実プロセスは起こさない）。"""
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    LAUNCH_CHECKS[check_id](canary.LAUNCH_OBSERVERS[enforcement], fx=fx, tmp_root=host_tmp, monkeypatch=monkeypatch)


# ---------------------------------------------------------------------------
# スイート自体の teeth（検知力が黙って落ちないようにする構造ガード）
# ---------------------------------------------------------------------------


def test_matrix_covers_every_check_id() -> None:
    """検証マトリクス（``canary.CHECK_IDS``）が、いずれかのレイヤに必ず載っている（#1543 AC-2）。

    項目を消す / レイヤから外すと落ちる。#17（semantic canary）は実 CLI ターンを要するため
    ``test_canary_semantic.py`` に分離されており、この分母には入らない（#1543 AC-11）。
    """
    covered = set(PLAN_CHECKS) | set(RUNTIME_CHECKS) | set(LAUNCH_CHECKS)
    assert covered == set(canary.CHECK_IDS)


def test_every_registered_enforcement_is_covered_by_the_canary() -> None:
    """登録済み enforcement **全件**が canary の分母に入っている。

    分母をリテラルの dict から取ると、4 つ目の enforcement を
    ``confinement.register_enforcement`` しただけの人は canary を**素通りできてしまう**
    （skip も fail も出ない = このスイートが潰そうとしている「無検知」そのもの）。
    分母を製品のレジストリ側から取り、宣言漏れをここで落とす。
    """
    registered = set(confinement.enforcements())
    assert set(canary.PLAN_BUILDERS) == registered, "canary.PLAN_BUILDERS に plan builder を足してください"
    declared = set(canary.LAUNCH_OBSERVERS) | set(canary.LAUNCH_UNSUPPORTED)
    assert declared == registered, "canary.LAUNCH_OBSERVERS か LAUNCH_UNSUPPORTED のどちらかに宣言してください"
    assert not (set(canary.LAUNCH_OBSERVERS) & set(canary.LAUNCH_UNSUPPORTED)), "観測する / しないを両方宣言している"


def test_known_gaps_reference_only_live_checks() -> None:
    """``KNOWN_GAPS`` に、どのレイヤにも存在しない組の xfail が残っていない。

    修理と同時に検証項目のほうを消してしまうと strict xfail が発火せず、穴が黙って
    見逃される。宣言と実体の対応をここで固定する。
    """
    live = {
        "plan": (set(canary.PLAN_BUILDERS), set(PLAN_CHECKS)),
        "runtime": (set(confinement.enforcements()), set(RUNTIME_CHECKS)),
        "launch": (set(canary.LAUNCH_OBSERVERS), set(LAUNCH_CHECKS)),
    }
    for layer, enforcement, check_id in canary.KNOWN_GAPS:
        assert layer in live, f"未知のレイヤ: {layer}"
        enforcements, checks = live[layer]
        assert enforcement in enforcements, f"{layer} レイヤに enforcement {enforcement} は無い"
        assert check_id in checks, f"{layer} レイヤに検証項目 #{check_id} は無い"


def test_hardlink_is_planted_before_any_sandbox_starts(tmp_path: Path) -> None:
    """#13 の hardlink は probe を組み立てる前に張られている（#1543 AC-7）。

    sandbox 起動**後**に張っても意味が無い（confined 子は兄弟を読めないので自力では
    hardlink を作れない）。「起動前から仕込まれていた」状況こそが脅威なので、
    profile 生成より前に成立していることを固定する。
    """
    fx = ThreatFixture(tmp_path)
    fx.plant_escape_routes()  # probe はまだ 1 つも作っていない
    assert fx.project_hardlink.exists()
    assert fx.project_hardlink.stat().st_ino == fx.sibling_secret.stat().st_ino
    assert fx.sibling_secret.stat().st_nlink == 2


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_probe_rejects_binaries_outside_the_os_basics_allowlist(fx: ThreatFixture, tmp_path: Path) -> None:
    """日常スイートは OS 基本コマンドだけで完結する（#1543 AC-10）。

    ``read``/``write``/``stat``/``execute`` はすべて ``Probe._run`` を通るので、うっかり
    実 CLI を足しても probe 自身が落ちる。実 CLI を使う #17 は ``wrap()`` を直接使い、
    env gate（``test_canary_semantic.py``）の後ろでだけ走る。
    """
    probe = canary.SeatbeltProbe.create(fx, tmp_path)
    assert "claude" not in canary.ALLOWED_BINARIES
    with pytest.raises(AssertionError, match="許可外の実行ファイル"):
        probe._run(["/usr/local/bin/claude", "-p", "hello"])  # noqa: SLF001


def test_launch_observation_pins_the_child_skills_root_derivation(
    fx: ThreatFixture, tmp_path: Path, monkeypatch
) -> None:
    """probe が導出する「子の skills root」が、製品が実際に渡す env と一致している。

    ``SeatbeltProbe.child_skills_root`` は製品の ``_confined_env`` の実装を写したもの。
    写しが drift すると #2 / #3 が「存在しないパスを見て失敗する」だけの空振りになるので、
    実 launch 経路が渡す ``CLAUDE_CONFIG_DIR`` でここを pin する。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    observation = canary.observe_seatbelt_launch(project=fx.project, tmp_root=host_tmp, monkeypatch=monkeypatch)
    # state dir は「TMPDIR 直下の固定名」ではなく **run ごとの session tmp 配下**（#1552）。
    assert observation.state_dir.name == seatbelt.CLAUDE_CONFIG_DIRNAME
    assert observation.state_dir.parent.parent == host_tmp / seatbelt.SESSIONS_DIRNAME
    assert observation.child_env[confinement.IN_CONTAINER_ENV] == "1"

    # probe 側の導出（session_tmp 起点）が、製品の導出（run ごとの session tmp 起点）と同じ形であること。
    probe = canary.SeatbeltProbe.create(fx, tmp_path)
    assert probe.child_skills_root() == fx.session_tmp / seatbelt.CLAUDE_CONFIG_DIRNAME / "skills"
    assert observation.state_dir.name == probe.child_skills_root().parent.name
