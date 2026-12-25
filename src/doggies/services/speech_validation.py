"""追加モデルを実行する前に、外部参照と CPU 版の入出力仕様を検査する。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doggies.models.transcription import ModelLoader
from doggies.services.speech_sources import Refused, main_file, names


def _references(message: Any, allowed: Path | None) -> None:
    """入れ子のグラフや属性内のテンソルも対象。外部重みは固定の同梱ファイルだけ。"""
    if message.DESCRIPTOR.full_name == "onnx.TensorProto":
        if message.external_data or message.data_location:
            fields = {entry.key: entry.value for entry in message.external_data}
            if (
                allowed is None
                or fields.get("location") != allowed.name
                or set(fields) != {"location", "offset", "length"}
                or len(message.external_data) != 3
                or message.data_location != 1
                or not fields["offset"].isdecimal()
                or not fields["length"].isdecimal()
                or int(fields["offset"]) + int(fields["length"]) > allowed.stat().st_size
            ):
                raise Refused("許可されていない外部重みの参照です。")
        return
    if message.DESCRIPTOR.full_name == "onnx.NodeProto" and (
        message.domain not in ("", "ai.onnx", "com.microsoft") or message.op_type in ("EPContext", "PyOp")
    ):
        raise Refused("外部の処理を必要とする演算です。")
    for field, value in message.ListFields():
        if field.message_type:
            for child in value if field.is_repeated else (value,):
                _references(child, allowed)


def _signatures(vocab: int) -> dict:
    # ONNX TensorProto の FLOAT / INT32 / INT64。0 は可変次元。
    tail = [("token", 6, [1]), ("duration", 6, [1]), ("label_logits", 1, [1, vocab + 1])]
    enc = ("encoded_projected", 1, [1, 640])
    dec = ("decoder_projected", 1, [1, 640])
    return {
        "encoder.onnx": (
            [("mel", 1, [1, 128, 0]), ("speaker_embedding", 1, [1, 192]), ("speaker_weight", 1, [1])],
            [("encoded_projected", 1, [0, 0, 640]), ("encoded_length", 6, [1])],
        ),
        "decoder_joint.onnx": ([enc, dec], tail),
        "decoder_step.onnx": (
            [("label", 6, [1]), ("decoder_state", 1, [1, 48640]), ("mode", 6, [1]), enc],
            [dec, ("next_decoder_state", 1, [1, 48640]), *tail],
        ),
        "encoder-model.int8.onnx": (
            [("audio_signal", 1, [0, 128, 0]), ("length", 7, [0])],
            [("outputs", 1, [0, 1024, 0]), ("encoded_lengths", 7, [0])],
        ),
        "decoder_joint-model.int8.onnx": (
            [
                ("encoder_outputs", 1, [0, 1024, 0]),
                ("targets", 6, [0, 0]),
                ("target_length", 6, [0]),
                ("input_states_1", 1, [2, 0, 640]),
                ("input_states_2", 1, [2, 0, 640]),
            ],
            [
                ("outputs", 1, [0, 0, 0, vocab + 5]),
                ("prednet_lengths", 6, [0]),
                ("output_states_1", 1, [2, 0, 640]),
                ("output_states_2", 1, [2, 0, 640]),
            ],
        ),
    }


def _graph(path: Path, vocab: int) -> None:
    import onnx

    # パスをライブラリに渡す前に外部データを辿らず構造だけを読む。
    model = onnx.ModelProto.FromString(path.read_bytes())
    _references(model, path.with_name("encoder_weights.bin") if path.name == "encoder.onnx" else None)
    for tensors, expected in zip((model.graph.input, model.graph.output), _signatures(vocab)[path.name], strict=True):
        actual = []
        for tensor in tensors:
            spec = tensor.type.tensor_type
            actual.append((tensor.name, spec.elem_type, [d.dim_value for d in spec.shape.dim]))
        if actual != expected:
            raise Refused(f"{path.name} の入出力名・型・次元が対応仕様と異なります。")


def _vocab(root: Path, loader: str) -> int:
    def read(name: str) -> Any:
        return json.loads((root / name).read_text(encoding="utf-8"))

    cfg = read("config.json")
    if loader == "haas":
        vocab = read("vocab.json")
        if (
            vocab != [p[0] for p in read("tokenizer.json")["pieces"]]
            or cfg["blank_id"] != len(vocab)
            or cfg["durations"] != [0, 1, 2, 3, 4]
            or cfg["sample_rate"] != 16000
            or cfg["precision"] != "int8"
            or cfg["state_size"] != 48640
            or cfg["speaker_embedding_dim"] != 192
            or not 1 <= cfg["max_symbols"] <= 32
            or [cfg["mel"][k] for k in ("n_fft", "hop", "n_mels")] != [512, 160, 128]
        ):
            raise Refused("Haas の語彙・特徴量・復号設定が対応仕様と異なります。")
        return len(vocab)
    lines = (root / "vocab.txt").read_text(encoding="utf-8").splitlines()
    if (
        cfg["model_type"] != "nemo-conformer-tdt"
        or cfg["features_size"] != 128
        or cfg["subsampling_factor"] != 8
        or not 1 <= cfg.get("max_tokens_per_step", 10) <= 32
        or not lines[-1].startswith("<blk> ")
        or any(not row.endswith(f" {i}") for i, row in enumerate(lines))
    ):
        raise Refused("Parakeet の語彙・特徴量・復号設定が対応仕様と異なります。")
    return len(lines)


def validate(root: Path, loader: ModelLoader) -> None:
    import numpy as np
    from doggies.services.onnx_speech import Loaded

    vocab = _vocab(root, loader)
    for name in names(loader):
        if name.endswith(".onnx"):
            _graph(root / name, vocab)
    loaded = Loaded(root / main_file(loader), 2, loader=loader)
    try:
        # 内容の正しさや対応言語はこの試験では判定しない。
        if not isinstance(loaded.run(np.sin(np.arange(16000, dtype=np.float32) * 0.1) * 0.01), str):
            raise Refused("認識処理が文字列を返しませんでした。")
    finally:
        loaded.close()
