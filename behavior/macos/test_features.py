"""macOS で流す scenario を pytest の試験にする（#3449）。

共通の scenario（``behavior/features/``）と、macOS だけの scenario（``behavior/macos/features/``）を読む。
OS で中身が違う step（音声の合成など）は ``behavior/macos/steps/`` が受け持つ。
"""

from pathlib import Path

from pytest_bdd import scenarios

_HERE = Path(__file__).resolve().parent

scenarios(*(str(p) for p in (_HERE.parent / "features", _HERE / "features") if p.is_dir()))
