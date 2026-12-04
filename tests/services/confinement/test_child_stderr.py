"""confined 子の stderr tee（``services/confinement/child_stderr``）のテスト（#2078）。

**実プロセスを起こす**（``sys.executable -c``）。この層の契約は「Popen へ何を渡し / 渡さないか」
「受け取った行をどこへ流すか」なので、spawn を stub すると検証したいものがまるごと消える。
enforcement 側（argv / env / session tmp の組み立て）は各 enforcement のテストが tee runner を
stub して見ており、責務が重ならない。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from doggies.services.confinement import child_stderr
from doggies.services.runlog import RunLog


def _child(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _events(runlog: RunLog) -> list[dict]:
    """RunLog のイベント（1 本も立っていない run では ``events.jsonl`` 自体が無い）。"""
    if not runlog.events_path.is_file():
        return []
    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _run(cmd: list[str], *, cwd: Path) -> int:
    """テスト用の呼び出し（enforcement が渡すのと同じ 3 引数だけを渡す）。"""
    return child_stderr.run_with_stderr_tee(cmd, cwd=cwd, env=dict(os.environ))


# ---------------------------------------------------------------------------
# AC-2: 子の stderr が {run_dir}/confined-stderr.log へ append される
# ---------------------------------------------------------------------------


def test_child_stderr_is_appended_to_the_runlog_file(tmp_path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        rc = _run(
            _child("import sys; print('boom-1', file=sys.stderr); print('boom-2', file=sys.stderr)"), cwd=tmp_path
        )
        log = runlog.confined_stderr_path.read_text(encoding="utf-8")

    assert rc == 0
    assert log.splitlines() == ["boom-1", "boom-2"]


def test_two_runs_append_instead_of_truncating(tmp_path):
    """同じ run で confined 子を 2 回回したとき、1 回目の行が消えない。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        _run(_child("import sys; print('first', file=sys.stderr)"), cwd=tmp_path)
        _run(_child("import sys; print('second', file=sys.stderr)"), cwd=tmp_path)
        log = runlog.confined_stderr_path.read_text(encoding="utf-8")

    assert log.splitlines() == ["first", "second"]


def test_no_runlog_still_tees_and_does_not_raise(tmp_path, capsys):
    """RunLog が無い経路（host 側に ``with RunLog`` を持たない ``shepherd lead`` 等）でも落ちない。

    書き先が無いだけで tee の「素通り」側は成立していなければならない（失敗理由は端末に出る）。
    """
    rc = _run(_child("import sys; print('no-runlog', file=sys.stderr)"), cwd=tmp_path)

    assert rc == 0
    assert "no-runlog" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# AC-3: 親の sys.stderr へも素通りする（tee であってキャプチャではない）
# ---------------------------------------------------------------------------


def test_child_stderr_is_teed_to_the_parent_stderr(tmp_path, capsys):
    """``lead`` の CLI 経路と #1763 のアプリログが依存している「素通り」を壊していない。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        _run(_child("import sys; print('visible-to-human', file=sys.stderr)"), cwd=tmp_path)

    assert "visible-to-human" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# AC-4: stdout は一切キャプチャしない（--json wire を壊さない）
# ---------------------------------------------------------------------------


def test_stdout_is_the_parent_fd1_not_a_pipe(tmp_path, monkeypatch):
    """stdout は親の fd 1 を明示する（#2348）。PIPE にすると ``--json`` wire が host に閉じ込められる（#1934）。

    未指定にしないのは、Windows では未指定が fd 1 の継承にならないため（``dup2`` 後の
    ``GetStdHandle`` は閉じたハンドルを指し、子が ``sys.stdout = None`` で起動する）。
    """
    seen: dict = {}
    real_popen = subprocess.Popen

    def _spy(cmd, **kwargs):
        seen.update(kwargs)
        return real_popen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _spy)
    _run(_child("pass"), cwd=tmp_path)

    assert seen["stdout"] == 1
    assert seen["stderr"] is subprocess.PIPE


def test_child_stdout_follows_a_redirected_parent_fd1(tmp_path):
    """``--json`` host の ``claim_jsonl_stdout()``（``dup2(2, 1)``）後も、子の stdout が付け替え後の fd 1 へ届く。

    #2348 の再現形。

    別プロセスの host で fd 1 を stderr へ付け替えてから tee runner を呼び、子の print が
    host の stderr 側に出て、退避した wire（元の stdout）を汚さないことを見る。
    """
    host = (
        "import os, sys\n"
        "from doggies.services.confinement import child_stderr\n"
        "wire = os.dup(1)\n"
        "os.dup2(2, 1)\n"
        f"rc = child_stderr.run_with_stderr_tee({_child('print("from-child")')!r}, cwd='.', env=dict(os.environ))\n"
        "os.write(wire, f'rc={rc}'.encode())\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", host], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False
    )

    assert done.stdout == "rc=0", done.stderr
    assert "from-child" in done.stderr


def test_child_stdout_reaches_the_parent_fd(tmp_path, capfd):
    """fd レベルで見て、子の stdout が親の fd 1 へそのまま出ていること（wire の実体）。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        _run(_child('print(\'{"event": "wire"}\')'), cwd=tmp_path)

    assert '{"event": "wire"}' in capfd.readouterr().out


# ---------------------------------------------------------------------------
# 失敗時の RunLog イベント（AC-5 の材料）
# ---------------------------------------------------------------------------


def test_nonzero_exit_records_the_stderr_tail_event(tmp_path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        rc = _run(
            _child("import sys; print('real cause here', file=sys.stderr); sys.exit(3)"),
            cwd=tmp_path,
        )
        events = _events(runlog)

    assert rc == 3
    recorded = [e for e in events if e["event"] == child_stderr.CONFINED_STDERR_EVENT]
    assert len(recorded) == 1
    payload = recorded[0]["payload"]
    assert payload["returncode"] == 3
    assert "real cause here" in payload["stderr_tail"]
    assert payload["log"].endswith("confined-stderr.log")
    assert recorded[0]["level"] == "error"


def test_empty_stderr_is_recorded_as_a_fact_not_unknown(tmp_path):
    """何も言わずに死んだ子も ``unknown`` に丸めない（AGENTS.md 観測性の原則）。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        rc = _run(_child("import sys; sys.exit(1)"), cwd=tmp_path)
        events = _events(runlog)

    assert rc == 1
    recorded = [e for e in events if e["event"] == child_stderr.CONFINED_STDERR_EVENT]
    assert recorded[0]["payload"]["stderr_tail"] == child_stderr.EMPTY_STDERR


def test_zero_exit_does_not_record_the_event(tmp_path):
    """正常終了時の stderr（警告等）はファイルには残すが、失敗イベントは立てない。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        _run(_child("import sys; print('just a warning', file=sys.stderr)"), cwd=tmp_path)
        events = _events(runlog)

    assert [e for e in events if e["event"] == child_stderr.CONFINED_STDERR_EVENT] == []
    assert "just a warning" in runlog.confined_stderr_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# stderr_tail(): seam の戻り値を広げずに真因を呼び出し側へ渡す口
# ---------------------------------------------------------------------------


def test_stderr_tail_reads_back_the_log(tmp_path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        _run(_child("import sys; print('line-a', file=sys.stderr); print('line-b', file=sys.stderr)"), cwd=tmp_path)

        assert child_stderr.stderr_tail() == "line-a\nline-b"
        assert child_stderr.stderr_tail(lines=1) == "line-b"


def test_stderr_tail_is_bounded(tmp_path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        _run(_child("import sys\nfor i in range(200): print(f'l{i}', file=sys.stderr)"), cwd=tmp_path)
        tail = child_stderr.stderr_tail(lines=5)

    assert tail.splitlines() == ["l195", "l196", "l197", "l198", "l199"]


def test_stderr_tail_without_runlog_or_log_file(tmp_path):
    assert child_stderr.stderr_tail() == child_stderr.EMPTY_STDERR
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        # confined 子を一度も回していない run（ファイルが無い）。
        assert child_stderr.stderr_tail() == child_stderr.EMPTY_STDERR


def test_returns_the_child_exit_code(tmp_path):
    assert _run(_child("import sys; sys.exit(42)"), cwd=tmp_path) == 42


def test_seam_exposes_the_tail_without_importing_the_submodule(tmp_path):
    """犬のコマンド層は ``confinement.confined_stderr_tail()`` だけを触れば足りる（#2078）。

    ``services/confinement`` は「唯一の入口」を自己申告しており、enforcement のサブモジュールを
    ``commands/`` から直接 import しているファイルは他に無い。その規約をここで固定する。
    """
    from doggies.services import confinement

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        _run(_child("import sys; print('via-seam', file=sys.stderr)"), cwd=tmp_path)

        assert confinement.confined_stderr_tail() == "via-seam"
        assert confinement.confined_stderr_tail(lines=1) == "via-seam"

    assert confinement.confined_stderr_tail() == child_stderr.EMPTY_STDERR
