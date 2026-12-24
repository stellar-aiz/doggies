"""英語専用候補の評価。固定の CPU 版で区間ごとに独立して復号する。"""

import json

import numpy as np
import onnxruntime as ort


def decoder(folder, threads):
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    if folder.name == "parakeet":
        import onnx_asr

        model = onnx_asr.load_model(
            "nemo-conformer-tdt",
            path=folder,
            quantization="int8",
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        return lambda samples: model.recognize(samples, sample_rate=16000)
    return distil(folder, options)


def distil(folder, options):
    from onnx_asr.preprocessors.numpy_preprocessor import WhisperPreprocessorNumpy
    from tokenizers import Tokenizer

    def session(name):
        return ort.InferenceSession(str(folder / f"{name}_quantized.onnx"), options, providers=["CPUExecutionProvider"])

    prep = WhisperPreprocessorNumpy("whisper80")
    encoder = session("encoder_model")
    model = session("decoder_model_merged")
    config = json.loads((folder / "generation_config.json").read_text())
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    keys = [i.name for i in model.get_inputs() if i.name.startswith("past_key_values.")]
    outputs = ["logits", *(k.replace("past_key_values.", "present.") for k in keys)]
    empty = {k: np.zeros((1, 12, 0, 64), np.float32) for k in keys}

    def decode(samples):
        if len(samples) > 480000:
            raise ValueError("評価区間が30秒を超えています")
        features, _ = prep(samples[None], np.array([len(samples)], dtype=np.int64))
        hidden = encoder.run(["last_hidden_state"], {"input_features": features})[0]
        history = empty.copy()
        ids = []
        inputs = [config["decoder_start_token_id"], config["no_timestamps_token_id"]]
        for _ in range(256):
            out = model.run(
                outputs,
                dict(
                    history,
                    encoder_hidden_states=hidden,
                    input_ids=np.array([inputs], dtype=np.int64),
                    use_cache_branch=np.array([bool(ids)]),
                ),
            )
            logits = out[0][0, -1].copy()
            logits[config["suppress_tokens"]] = -np.inf
            logits[config["no_timestamps_token_id"] :] = -np.inf
            if not ids:
                logits[config["begin_suppress_tokens"]] = -np.inf
            token = int(logits.argmax())
            if token == config["eos_token_id"]:
                return tokenizer.decode(ids)
            for key, value in zip(keys, out[1:], strict=True):
                if not ids or ".decoder." in key:
                    history[key] = value
            ids.append(token)
            inputs = [token]
        raise RuntimeError("終了記号がないため打ち切り")

    return decode
