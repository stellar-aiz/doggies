"""join（``container.py``）用の共有 docker helper（#913 S1a → #939 → #981 S5b → #1494 → #1803）。

``shepherd join --container``（Web 会議に chromium/PulseAudio ごと持ち込む実行環境。confinement
強化ではなく実行環境 bundle が目的）は引き続き docker のままで、#935 epic のスコープ外（ADR
参照）。``_ensure_docker`` / ``_LEAVE_GRACE`` を
container.py が import して使う（container.py 側が独自に docker run 引数を組み立てる）。
コンテナは capture 専用で LLM を持たないため（#1439）、LLM 認証 env の passthrough はしない
（#1803）。

confinement seam（``run_confined`` / ``launch_confined`` / ``ConfinementPlan`` / ``IN_CONTAINER_ENV``
等）と enforcement 実装（seatbelt / bwrap / windows）は #1494 で
``doggies.services.confinement`` へ移設した。実体が犬非依存（引数は argv と project_dir だけ）
なのに shepherd に住んでいたため、他犬から使うには ``commands/shepherd/`` を跨いだ import が
必要だった。このモジュールに残るのは shepherd 固有の join docker 部分だけである。
"""

from __future__ import annotations

import logging
import shutil
import subprocess

import click


log = logging.getLogger(__name__)

# docker stop の猶予秒数。コンテナ PID1 はこの間に自走 exit する。
# 超過時のみ docker が SIGKILL する。
_LEAVE_GRACE = 12


def _ensure_docker(image: str) -> None:
    """docker と ``image`` の存在を確認する。join（``container.py``）の meeting image 専用（#981 S5b で
    compute image の one-shot/persistent 経路が全廃されたため、呼び出し元はここ 1 箇所のみ）。

    エラー文は実行文脈（doggies リポジトリ checkout 内かどうか）に依らず次の一手が分かるよう、
    `make container` の実行場所（doggies リポジトリ内）と ``DOGGIES_CONTAINER_IMAGE`` による
    image 名の差し替えの両方を案内する（#1804。実行時にリポジトリの実パスは分からないため
    「doggies リポジトリで」に留め、断定しない）。
    """
    if shutil.which("docker") is None:
        raise click.ClickException(
            "Zoom 会議参加には docker が見つかりません。Docker Desktop をインストールしてください。"
        )
    probe = subprocess.run(
        ["docker", "image", "inspect", image],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode != 0:
        raise click.ClickException(
            f"docker image '{image}' がありません。doggies リポジトリで `make container` を実行してビルドするか、"
            "既存 image 名を DOGGIES_CONTAINER_IMAGE で指定してください（Zoom 会議参加にはこの image が必要です）。"
        )
