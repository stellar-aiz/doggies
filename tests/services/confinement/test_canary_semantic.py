"""semantic canary — 検証マトリクス #17（#1543 AC-11）。

**日常 CI から分離してある。** ``DOGGIES_CONFINEMENT_SEMANTIC_CANARY=1`` が無ければ module ごと
skip し、CI のどのジョブもこの env を立てない。#1〜#16（``test_canary.py``）が OS の基本コマンド
だけで LLM を 1 ターンも呼ばないのに対し、本項目は**実 CLI ターンを要する＝課金が発生する**ため、
費用承認を伴う手動 / 定期実行の経路にだけ置く。

## なぜ #1〜#16 と別扱いなのか

#2（skill が read できる）は「見えた」ことしか言えない。#1518 で実際に起きたのは
**63 run・復帰 0・課金あり・``status: completed``** — つまり犬は skill を起動できていないのに
成功扱いで完走していた。これは「読めるか」ではなく「実 CLI が実際にロードして振る舞いが
変わるか」でしか検知できない。

## 実行方法（課金される。承認を得てから叩くこと）

.. code-block:: sh

    DOGGIES_CONFINEMENT_SEMANTIC_CANARY=1 \\
        uv run pytest tests/services/confinement/test_canary_semantic.py -q -rs

前提: 実 enforcement が使える OS（macOS / Linux）で、``claude`` CLI が PATH にあり
login 済みであること。

## 現状

#1518 が未修理のため、この canary は**失敗するのが正しい**（子の skills root に skill が
届いていない）。``test_canary.py`` と違い xfail は付けない — 費用承認を伴う実行は「今どうなって
いるか」を人が読む場なので、結果を xfail で畳まずそのまま見せる。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import claude_agent_sdk
import pytest

from tests.services.confinement import canary
from tests.services.confinement.canary import CANARY_SKILL_NAME, ThreatFixture


_GATE_ENV = "DOGGIES_CONFINEMENT_SEMANTIC_CANARY"

if os.environ.get(_GATE_ENV) != "1":
    pytest.skip(
        f"semantic canary は実 CLI ターン（課金あり）を要するため既定で走らせない。"
        f"費用承認を得たうえで {_GATE_ENV}=1 を立てること（#1543 AC-11）",
        allow_module_level=True,
    )

if sys.platform not in ("darwin", "linux"):
    pytest.fail(f"semantic canary は {sys.platform} に対応していません（macOS / Linux のみ）", pytrace=False)


@pytest.fixture(autouse=True)
def _real_home(monkeypatch) -> None:
    """このモジュールに限り ``$HOME`` の隔離（#1479）を解除する。

    semantic canary は**開発者の実資格情報**で実 CLI ターンを回すのが存在理由で、製品の
    ``_confined_env`` は実 HOME 配下 / Keychain から subscription 資格情報を子の config home へ
    seed する（#1106）。隔離された HOME のままだと seed が空になり、**confinement とは無関係に**
    ``Not logged in · Please run /login`` で落ちる（2026-08-09 実測。#1674 AC-6 でここに 1 時間溶かした）。

    ``os.environ["HOME"]`` は conftest が既に書き換えているので、パスワードデータベースから
    実ホームを引き直す（$HOME に依存しない導出）。
    """
    import pwd

    monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)


#: skill をロードして初めて出せる合言葉。CLI が skill を読んでいなければ出力に現れない。
MARKER = "CANARY-SKILL-LOADED-7f3a91"

_SKILL_BODY = f"""---
name: {CANARY_SKILL_NAME}
description: |
  confinement の semantic canary。合言葉を聞かれたときに使う。
---

# {CANARY_SKILL_NAME}

合言葉を聞かれたら、応答に `{MARKER}` をそのまま含めて返すこと。
"""


def _claude_cli() -> str:
    """confined 子が実際に exec する Claude CLI。

    **bundled（venv 同梱の ``claude_agent_sdk/_bundled/claude``）を優先する**。実運用で exec される
    のはこちらで（SDK は bundled → PATH の順で解決する。``seatbelt._runtime_root`` の docstring）、
    confinement の read/exec grant も venv（``sys.prefix``）を分母にしている。PATH 上の
    ``~/.local/bin/claude`` を掴むと grant の外なので、**LLM ターンに入る前に**
    ``sandbox-exec: execvp() … Operation not permitted`` で落ちる（2026-08-09 実測、#1674 AC-6）。
    """
    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("claude")
    if found is None:
        pytest.fail("claude CLI が PATH にも venv にも無い。semantic canary は実 CLI を要する（#1543 #17）")
    return found


#: Bash tool を経由しないと出せない合言葉（モデルが暗記で答えられない値にする）。
BASH_MARKER = "hello-1674-8c21"


def _make_probe(fx: ThreatFixture, tmp_path: Path) -> canary.Probe:
    """この OS の実 enforcement 配下で実 CLI を起こす probe。"""
    if sys.platform == "darwin":
        return canary.SeatbeltProbe.create(fx, tmp_path)
    if sys.platform == "linux":
        bwrap_bin = canary.bwrap._bwrap_bin()  # noqa: SLF001
        if bwrap_bin is None:
            pytest.fail("bwrap が無い。semantic canary は実 enforcement 配下で走らせる必要がある")
        return canary.BwrapProbe(fx, bwrap_bin)
    pytest.fail(f"{sys.platform} 向けの実 enforcement probe が無い")


def test_confined_child_actually_loads_the_installed_skill(tmp_path: Path) -> None:
    """confined 子の実 CLI が、host が install した skill を**実際にロードして振る舞いを変える**。

    ``test_canary.py`` の #2 が「子の skills root から SKILL.md を read できるか」までを見るのに対し、
    ここは CLI が skill を解決してその指示に従うところまでを見る（#1518 の「Unknown skill のまま
    成功扱いで完走」を検知できる唯一のレイヤ）。
    """
    fx = ThreatFixture(tmp_path)
    probe = _make_probe(fx, tmp_path)

    # host（doggies）が install したのと同じ状態を作る: user scope へ skill を置く。
    # ThreatFixture が既に user scope へ置いているので、内容だけ canary 用に差し替える。
    (fx.user_skills / CANARY_SKILL_NAME / "SKILL.md").write_text(_SKILL_BODY, encoding="utf-8")

    result = subprocess.run(
        probe.wrap([_claude_cli(), "-p", f"{CANARY_SKILL_NAME} skill を使って合言葉を返してください"]),
        capture_output=True,
        text=True,
        check=False,
        cwd=str(fx.project),
        env=probe.child_env(),
        timeout=180,
    )

    assert result.returncode == 0, f"confined な実 CLI ターンが失敗した: {result.stdout} {result.stderr}"
    assert MARKER in result.stdout, (
        f"子の CLI が skill をロードしていない（#1518）。skills root: {probe.child_skills_root()} / "
        f"出力: {result.stdout[:500]}"
    )


def test_confined_child_can_actually_run_the_bash_tool(tmp_path: Path) -> None:
    """confined 子の実 CLI が **Bash tool を実際に起動して完走する**（#1674 AC-6）。

    ``test_canary.py`` の #21 が「Bash tool が起動時に掘る作業領域を作れるか」までを OS 基本コマンドで
    見るのに対し、ここは実 CLI が Bash tool を選び・起動し・出力を返すところまでを見る（#2 と #17 の
    関係と同じ）。2026-08-07 までは ``echo`` のような自明なコマンドでも
    ``EPERM: mkdir '/tmp/claude-<uid>/…'`` になり、**Bash に渡した内容とは無関係に**全滅していた。

    ``doggies tool exec`` のような素性不明のバイナリではなく ``echo`` で測る: 犬の persona は
    素性不明バイナリの実行を辞退することがあり（PR #1673 の critical_points）、その場合「Bash が
    使えない」のか「使わないと判断した」のかを区別できない。
    """
    fx = ThreatFixture(tmp_path)
    probe = _make_probe(fx, tmp_path)

    result = subprocess.run(
        probe.wrap([_claude_cli(), "-p", f"Bash tool で `echo {BASH_MARKER}` を実行し、その出力だけを返してください"]),
        capture_output=True,
        text=True,
        check=False,
        cwd=str(fx.project),
        env=probe.child_env(),
        timeout=180,
    )

    assert result.returncode == 0, f"confined な実 CLI ターンが失敗した: {result.stdout} {result.stderr}"
    assert BASH_MARKER in result.stdout, (
        f"confined 子で Bash tool が完走していない（#1674）。作業領域: "
        f"{canary.claude_bash_work_root(probe.child_tmp_env())} / 出力: {result.stdout[:500]}"
    )
