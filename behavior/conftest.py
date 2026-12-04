"""behavior/ の試験に共通の差し込み（#3449）。中身は ``behavior/plugin/hooks.py``。"""

from behavior.plugin.hooks import *  # noqa: F403 — pytest の hook と fixture をこの conftest に載せる
