"""公開標本評価専用。固定した Moonshine Tiny 量子化版を貪欲復号する。"""


def decoder(folder, threads):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    opt = ort.SessionOptions()
    opt.intra_op_num_threads = threads

    def session(name):
        return ort.InferenceSession(str(folder / f"{name}_quantized.onnx"), opt, providers=["CPUExecutionProvider"])

    encoder = session("encoder_model")
    model = session("decoder_model_merged")
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    # 固定したモデルは6層、8ヘッド、各36次元。初回のみ空の履歴を渡す。
    keys = [i.name for i in model.get_inputs() if i.name.startswith("past_key_values.")]
    empty = {k: np.zeros((1, 8, 0, 36), np.float32) for k in keys}

    def decode(samples):
        hidden = encoder.run(None, {"input_values": samples[None]})[0]
        history = empty.copy()
        ids = []
        token = 1
        for _ in range(256):
            out = model.run(
                None,
                dict(
                    history,
                    encoder_hidden_states=hidden,
                    input_ids=np.array([[token]], dtype=np.int64),
                    use_cache_branch=np.array([bool(ids)]),
                ),
            )
            token = int(out[0][0, -1].argmax())
            if token == 2:
                return tokenizer.decode(ids)
            for name, value in zip(keys, out[1:], strict=True):
                if not ids or ".decoder." in name:
                    history[name] = value
            ids.append(token)
        raise RuntimeError("終了記号がないため打ち切り")

    return decode
