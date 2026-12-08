"""``doggies deps ensure`` — 依存を揃える（#2434）。

アセットの宣言（``is_ready()`` / ``fetch()``）と駆動は ``commands/shepherd/setup.py`` が持ち、ここは
``run_setup()`` を呼ぶだけで二重に持たない。依存パックからの導入（``--pack``）は、どの犬のものでもないので
``commands/deps/pack.py`` が持つ（RunLog を開き、モデルと plugin のアセットを集めて ``run_setup()`` に渡す。#59）。
そのため ``commands/deps`` は犬と ``commands/plugin`` を import する（``commands/models/list.py`` と同じ束ね役。
``tests/commands/test_dog_isolation.py`` が禁じるのは犬同士と ``commands/`` 直下の共有モジュールからの import）。
husky の取得物（Node・deck-tools・公式 plugin）は #2946 で無くなった
（資料化の画像化に使う rhodopsin は配布物に同梱で、取得しない）。

- flag 無し: shepherd の全アセット
- ``--stt-models``: shepherd のアセットのうち STT モデル（``ggml:*``・``gguf:*``）だけ
- ``--model <key>``: 設定に関わらず、その whisper.cpp 用のモデル 1 本だけ（#2993）。desktop がモデルを選び直すとき、
  取得できてから設定を書く（取得に失敗しても設定は変わらない）ために使う
- ``--pack <フォルダ>``: 文字起こしのモデルを、ダウンロードせずにそのフォルダ（依存パック。``models/<ファイル名>``）から
  入れる。照合はコードに固定したサイズと SHA256 で行い、ファイルが無くてもダウンロードへ切り替えない。
  パックに ``plugins/<name>/`` があれば、続けてその plugin を ``~/.doggies/plugins/<name>/`` へ写す
  （種類は ``pack``。#59）。経過は ``~/.doggies/logs/deps/<日時>-pack/`` の RunLog に残り、``doctor env`` が読む
- ``--json``: ``run_setup`` の JSONL をそのまま流す。新しい envelope は作らない
"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.shepherd import setup as shepherd_setup


def run_ensure(
    *, stt_models: bool = False, json_output: bool = False, model: str | None = None, pack: Path | None = None
) -> int:
    """``doggies deps ensure`` のエントリ。``setup`` が非 0 なら非 0 を返す。"""
    if pack is not None:
        from doggies.commands.deps.pack import run_pack

        return run_pack(pack, json_output=json_output)
    if model is not None:
        return shepherd_setup.run_setup(json_output=json_output, assets=[shepherd_setup.model_asset(model)])
    if stt_models:
        return shepherd_setup.run_setup(json_output=json_output, only=shepherd_setup.is_stt_model_asset)
    return shepherd_setup.run_setup(json_output=json_output)
