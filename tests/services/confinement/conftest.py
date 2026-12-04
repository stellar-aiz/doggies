"""confinement テスト群の共有 fixture（#1543）。

``ThreatFixture`` はこのディレクトリの 5 ファイルが使うので、各所で ``ThreatFixture(tmp_path)``
を書かずここから配る。**function scope のまま**にしてあるのは意図的で、module scope へ上げると
~83ms 節約できる代わりにテスト間の順序依存が生まれる（``_rt_01`` / ``_rt_03`` / ``_rt_05`` が
ツリーへ書き込み、``_rt_10`` は「project 外に何も無い」ことを assert する）。strict xfail の
スイートで順序依存を作ると、XPASS が偶発的に出て CI が赤くなる。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.services.confinement import canary
from tests.services.confinement.canary import ThreatFixture


@pytest.fixture
def fx(tmp_path: Path) -> ThreatFixture:
    """脅威モデル fixture（祖先 4 階層・$HOME 外・user scope skills）。

    link 経由の脱出路（#13 / #14）は runtime layer だけが要るので、``runtime_probe`` が
    ``plant_escape_routes()`` で張る。
    """
    return ThreatFixture(tmp_path)


@pytest.fixture
def runtime_probe(fx: ThreatFixture, tmp_path: Path) -> canary.Probe:
    """実 enforcement 配下で OS 基本コマンドを走らせる probe（この OS のネイティブ実装）。

    子の CLI が読む skills root は **製品が**用意する（#1518。seatbelt/claude は
    ``_link_child_skills_root`` の symlink、それ以外は host の user scope が直接見える）。
    ここで先回りして ``mkdir`` すると、製品の配送が壊れても #3 が「親 dir はあるので write を
    試せた」で通ってしまう。実在しないときは ``_rt_03`` の guard が空振りを教える。
    """
    return canary.make_runtime_probe(fx, tmp_path)
