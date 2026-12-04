"""macOS の scenario が使う step 定義を読み込む（#3449 / #3454）。"""

from behavior.macos.steps.desktop import *  # noqa: F403 — pytest-bdd の step 定義と fixture をこの conftest に載せる
from behavior.macos.steps.synthesis import *  # noqa: F403
from behavior.steps.speech import *  # noqa: F403
