"""``doggies.cli`` の import がコア起動経路で重量 extras を引き込まないことの回帰テスト（#947 AC-4）。

単一バイナリ化（PyInstaller）では ``browser``/``faster-whisper`` extras を
インストールしない環境でビルドするため、``doggies.cli`` の import 時点でこれらへの
import が発生すると起動自体が ``ImportError`` で落ちる。

同一プロセス内では他のテストモジュールが既に対象パッケージを import 済みの
可能性があり ``sys.modules`` 検査が汚染されるため、独立した subprocess で
クリーンに検証する。
"""

from __future__ import annotations

import subprocess
import sys

# browser / faster-whisper extras に属するトップレベルパッケージ名
# （pyproject.toml の optional-dependencies と対応）。sounddevice は core 依存だが（#2638）、
# import すると PortAudio を読み込むので、起動経路に載せない対象として同じ検査に残す。transcribe_cpp も core 依存だが
# （#3170）、import した時点で native を読み込んで初期化するので同じ扱いにする。
_EXTRAS_PACKAGES = ("playwright", "websockets", "faster_whisper", "sounddevice", "transcribe_cpp")


def test_importing_cli_does_not_load_extras_packages():
    script = (
        "import sys\n"
        "import doggies.cli\n"
        f"leaked = [m for m in {_EXTRAS_PACKAGES!r} if m in sys.modules or m.split('.')[0] in sys.modules]\n"
        "assert not leaked, f'extras packages leaked into cli import path: {leaked}'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
