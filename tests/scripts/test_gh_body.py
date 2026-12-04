"""``scripts/gh_body.sh`` の契約（#2117）。

このスクリプトの存在理由は時間短縮ではなく **本文が黙って切れたことに気付けるようにする**
ことなので、teeth は「送信後の往復照合が不一致で非ゼロに落ちる」ことである。そこを
実ネットワーク無しで固定する。

``gh`` は PATH 上の fake に差し替える。fake が PATCH の payload を控え、GET でそれを返すので、
「送ったものが戻ってくるか」を実 API を叩かずに一周させられる。分割送信の経路は
``gh auth token`` を空にして **ソケットを開く前に**落とすことで、経路へ落ちたこと自体を
ネットワークに出ずに観測する。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
GH_BODY = REPO_ROOT / "scripts" / "gh_body.sh"

#: 日本語主体の本文は 1 文字 3 バイトなので、10KB 超を文字数で作る（AC-8 の「10KB 超」）。
LONG_BODY = "## 背景\n\n開発ループの待ち時間を削る。\n" + "あいうえお" * 800 + "\n"

FAKE_GH = '''
"""PATCH された本文を控え、GET で返すだけの ``gh``。挙動は環境変数で曲げる。"""
import json
import os
import sys

state = os.environ["FAKE_GH_STATE"]
argv = sys.argv[1:]

if argv[:2] == ["repo", "view"]:
    print("acme/widgets")
elif argv[:2] == ["auth", "token"]:
    print("" if os.environ.get("FAKE_GH_EMPTY_TOKEN") else "ghp_faketoken")
elif argv[:1] == ["api"] and "--input" in argv:
    failure = os.environ.get("FAKE_GH_PATCH_FAILS")
    if failure:
        print(failure, file=sys.stderr)
        sys.exit(1)
    with open(argv[argv.index("--input") + 1], encoding="utf-8") as fh:
        body = json.load(fh)["body"]
    truncate_at = int(os.environ.get("FAKE_GH_TRUNCATE_AT", "0"))
    if truncate_at:
        body = body[:truncate_at]
    with open(state, "w", encoding="utf-8") as fh:
        json.dump({"body": body}, fh)
elif argv[:1] == ["api"]:
    with open(state, encoding="utf-8") as fh:
        sys.stdout.write(fh.read())
else:
    sys.exit("fake gh: 想定外の呼び出し: " + " ".join(argv))
'''

#: fake ``gh`` が控えている「リモートの現在の本文」。送信に至らなかったことをこれで見る。
UNTOUCHED = "元の本文"


@pytest.fixture
def remote_state(tmp_path) -> Path:
    """fake ``gh`` が本文を控えるファイル。リモート側の状態そのもの。"""
    state = tmp_path / "remote.json"
    state.write_text(json.dumps({"body": UNTOUCHED}), encoding="utf-8")
    return state


@pytest.fixture
def gh_body(tmp_path, remote_state):
    """fake ``gh`` を PATH の先頭に置いて ``gh_body.sh`` を回す runner を返す。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "gh"
    fake_script = bin_dir / "fake_gh.py"
    fake_script.write_text(FAKE_GH, encoding="utf-8")
    fake.write_text(
        f'#!/usr/bin/env bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake_script))} "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)

    def _run(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(GH_BODY), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "FAKE_GH_STATE": str(remote_state),
                **env,
            },
        )

    return _run


@pytest.fixture
def python_candidates(tmp_path):
    bin_dir = tmp_path / "bin"

    def make(name, target=None):
        script = bin_dir / name
        command = f'exec {shlex.quote(sys.executable)} "$@"' if target else "echo Python; exit 49"
        script.write_text(f"#!/usr/bin/env bash\n{command}\n", encoding="utf-8")
        script.chmod(0o755)

    return make


def test_no_usable_python_fails_before_patch(send, remote_state, python_candidates):
    python_candidates("python3")
    python_candidates("python")
    result = send(GH_BODY_PYTHON="")
    assert result.returncode == 2
    assert "使える Python" in result.stderr
    assert "python3" in result.stderr and "python" in result.stderr
    assert _remote_body(remote_state) == UNTOUCHED


def test_falls_back_to_python(send, remote_state, python_candidates):
    python_candidates("python3")
    python_candidates("python", target=True)
    result = send(GH_BODY_PYTHON="")
    assert result.returncode == 0, result.stderr
    assert _remote_body(remote_state) == LONG_BODY


def test_explicit_python_overrides_broken_candidates(send, remote_state, python_candidates):
    python_candidates("python3")
    python_candidates("python")
    result = send(GH_BODY_PYTHON=sys.executable)
    assert result.returncode == 0, result.stderr
    assert _remote_body(remote_state) == LONG_BODY


@pytest.fixture
def send(gh_body, tmp_path):
    """``LONG_BODY``（既定）をファイルへ書いてから ``gh_body.sh`` へ渡す。"""

    def _send(body: str = LONG_BODY, **env: str) -> subprocess.CompletedProcess[str]:
        body_file = tmp_path / "body.md"
        body_file.write_text(body, encoding="utf-8")
        return gh_body("2117", str(body_file), **env)

    return _send


def _remote_body(state: Path) -> str:
    return json.loads(state.read_text(encoding="utf-8"))["body"]


def test_long_body_round_trips_and_reports_ok(send, remote_state) -> None:
    """10KB 超の本文を送り、往復照合が一致して 0 で終わる。 # [LOGIC] AC-8"""
    assert len(LONG_BODY.encode("utf-8")) > 10 * 1024

    result = send()

    assert result.returncode == 0, result.stderr
    assert "gh_body: OK" in result.stdout
    assert _remote_body(remote_state) == LONG_BODY


def test_truncated_body_exits_non_zero_with_both_lengths(send) -> None:
    """黙って切れたら非ゼロ。**これがこのスクリプトの存在理由**。 # [LOGIC] AC-8

    「送信は成功したのに本文が切れている」は 2026-09-12 に実際に起きた失敗様式で、
    送信 API の戻り値だけを見ていると検出できない。ローカルとリモートの両方の長さを
    出すのは、切れたのか化けたのかを出力だけで切り分けられるようにするため。
    """
    result = send(FAKE_GH_TRUNCATE_AT="100")

    assert result.returncode != 0
    assert "不一致" in result.stderr
    assert str(len(LONG_BODY.encode("utf-8"))) in result.stderr


def test_plain_send_is_attempted_first(send) -> None:
    """既定では**必ず素で 1 回投げる**（最初から分割に行かない）。 # [LOGIC]

    閾値は日・経路で動き同じ日でも通ったり落ちたりするので、素の試行（数秒）を省くと
    毎回 20 回の PATCH を組むことになる。素で通った run は分割経路に触れない。
    """
    result = send()

    assert result.returncode == 0, result.stderr
    assert "分割送信" not in result.stderr


def test_transport_failure_falls_back_to_chunked(send) -> None:
    """HTTP ステータスを伴わない失敗は経路の問題とみて分割送信へ落ちる。 # [LOGIC] AC-8

    分割送信は ``gh auth token`` を空にしてソケットを開く前に止める（実ネットワークに出ない）。
    観測したいのは「落ちた先が分割経路であること」だけで、TLS の書き方ではない。
    """
    result = send(FAKE_GH_PATCH_FAILS="dial tcp: connection reset by peer", FAKE_GH_EMPTY_TOKEN="1")

    assert result.returncode != 0
    assert "経路の問題とみて" in result.stderr
    assert "gh auth token が空です" in result.stderr


def test_http_499_falls_back_to_chunked(send) -> None:
    """499（送信が途中で切れた）も経路の症状なので分割送信へ落ちる。 # [LOGIC] AC-8

    499 だけは他の 4xx と扱いが逆になる。これがこのスクリプトが存在する当の失敗様式である。
    """
    result = send(FAKE_GH_PATCH_FAILS="gh: (HTTP 499)", FAKE_GH_EMPTY_TOKEN="1")

    assert result.returncode != 0
    assert "HTTP 499" in result.stderr
    assert "分割送信へ落ちます" in result.stderr


def test_http_error_does_not_fall_back(send, remote_state) -> None:
    """404 / 401 / 422 は経路ではなく要求の問題なので、分割送信で粘らない。 # [LOGIC]

    粘っても通らないうえ、「分割送信が失敗した」という誤った診断だけが残る。GitHub が
    HTTP ステータスを返せている時点で経路は生きている。
    """
    result = send(FAKE_GH_PATCH_FAILS="gh: Not Found (HTTP 404)")

    assert result.returncode != 0
    assert "HTTP 404" in result.stderr
    assert "分割送信へは落ちません" in result.stderr
    assert _remote_body(remote_state) == UNTOUCHED


def test_force_chunked_skips_the_plain_send(send, remote_state) -> None:
    """``GH_BODY_FORCE_CHUNKED=1`` は素の送信を省く（経路が終日不調なとき用）。 # [LOGIC]"""
    result = send(GH_BODY_FORCE_CHUNKED="1", FAKE_GH_EMPTY_TOKEN="1")

    assert result.returncode != 0
    assert "素の送信を省きます" in result.stderr
    assert _remote_body(remote_state) == UNTOUCHED


def test_missing_arguments_exit_with_usage(gh_body) -> None:
    """引数不足は usage を出して 2。 # [LOGIC]"""
    result = gh_body("2117")

    assert result.returncode == 2
    assert "usage:" in result.stderr


def test_missing_body_file_exits_before_sending(gh_body, tmp_path) -> None:
    """本文ファイルが無ければ送る前に 2 で止まる。 # [LOGIC]"""
    result = gh_body("2117", str(tmp_path / "absent.md"))

    assert result.returncode == 2
    assert "本文ファイルがありません" in result.stderr


def test_non_numeric_number_is_rejected(gh_body, tmp_path) -> None:
    """番号が数値でなければ叩く前に止まる。 # [LOGIC]"""
    body_file = tmp_path / "body.md"
    body_file.write_text(LONG_BODY, encoding="utf-8")

    result = gh_body("../../etc/passwd", str(body_file))

    assert result.returncode == 2


def test_script_is_executable() -> None:
    """``scripts/gh_body.sh`` は実行ビットを持つ。 # [LOGIC]"""
    assert GH_BODY.exists()
    assert os.access(GH_BODY, os.X_OK)
