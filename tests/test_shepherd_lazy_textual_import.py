"""``list-recordings`` / ``regenerate-minutes`` が textual を無条件に読み込まないことの
回帰テスト（#2044）。

``recordings.py`` は module docstring で遅延 import の規律を宣言している
（doggies 全コマンドの起動に audio スタック等の重量依存を載せない）が、
``post_meeting.py`` → ``event_handlers.py`` → ``tui/shepherd/listen.py`` の連鎖と、
``post_meeting.py`` → ``tui/shepherd/post_meeting_gate.py`` の連鎖の 2 経路が
textual を eager に読み込んでいたため、その規律が実際には成立していなかった
（真因: ``event_handlers.py`` が型注釈専用の ``ListenTUI`` を実行時 import していたこと、
および post-meeting の TTY gate 用 ``PostMeetingGateApp`` を module 直下で import していたこと）。

同一プロセス内では他のテストモジュールが既に textual / 対象パッケージを import 済みの
可能性があり ``sys.modules`` 検査が汚染されるため（``tests/test_core_import_boundary.py`` と
同じ理由）、独立した subprocess でクリーンに検証する。
"""

from __future__ import annotations

import subprocess
import sys

_ASSERT_NO_TEXTUAL = (
    "assert not any(m == 'textual' or m.startswith('textual.') for m in sys.modules), "
    'f\'textual leaked: {sorted(m for m in sys.modules if m == "textual" or m.startswith("textual."))}\''
)
_ASSERT_HAS_TEXTUAL = "assert any(m == 'textual' or m.startswith('textual.') for m in sys.modules)"


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_importing_post_meeting_does_not_load_textual():
    """AC-1/AC-2: ``post_meeting`` の import だけでは textual を読まない。"""
    result = _run(f"import sys\nimport doggies.commands.shepherd.post_meeting\n{_ASSERT_NO_TEXTUAL}\n")
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"


def test_importing_recordings_does_not_load_textual():
    """AC-3: ``list-recordings`` / ``regenerate-minutes`` が経由する ``recordings.py`` も同様。"""
    result = _run(f"import sys\nimport doggies.commands.shepherd.recordings\n{_ASSERT_NO_TEXTUAL}\n")
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"


def test_importing_listen_still_loads_textual():
    """AC-4: ``shepherd listen``（live ループ）経路は従来どおり textual を eager に読む。

    ここが SKIP に変わったら、``event_handlers.py`` / ``post_meeting.py`` の遅延化が
    行き過ぎて listen 経路まで壊した回帰（真逆の事故）を検知する。
    """
    result = _run(f"import sys\nimport doggies.commands.shepherd.listen\n{_ASSERT_HAS_TEXTUAL}\n")
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
