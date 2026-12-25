"""認識器を一つだけ読み込み、自動切替を行わずに計測する。"""

import os
import subprocess
import sys
from pathlib import Path

import soundfile as sf


def apple_engine():
    binary = Path(os.environ["DOGGIES_SPEECH"]).resolve(strict=True)

    def apple(path):
        result = subprocess.run(
            [str(binary), str(path), "--locale", "ja-JP"],
            check=True,
            capture_output=True,
            timeout=180,
        )
        return result.stdout.decode().strip()

    return apple


def load(name, root, threads):
    if name == "apple":
        return apple_engine()
    if name == "kanaria":
        decode = kanaria_decoder(root, threads)
    elif name == "haas":
        sys.path.insert(0, str(root / "haas-src"))
        from ondevice.onnx.run import OnnxTranscriber

        recognizer = OnnxTranscriber(root / "haas", provider="cpu", threads=threads, decoder_backend="onnx")
        recognizer._get_encoder()  # 初回遅延読み込みを準備時間に含める

        def decode(samples):
            return recognizer.transcribe(samples, mode="verbatim")

    elif name in ("parakeet", "distil"):
        from english_engines import decoder

        decode = decoder(root / name, threads)
    elif name == "moon":
        from moonshine import decoder

        decode = decoder(root / "moon-en", threads)
    elif name in ("qwen", "qwen17", "qwen-en"):
        decode = qwen_decoder(root, name, threads)
    else:
        raise ValueError(name)

    def recognize(path):
        samples, rate = sf.read(path, dtype="float32")
        if samples.ndim != 1 or rate != 16000:
            raise ValueError("16 kHz モノラル音声が必要です")
        return decode(samples).strip()

    return recognize


def qwen_decoder(root, name, threads):
    os.environ["TRANSCRIBE_BACKENDS"] = "cpu"
    import transcribe_cpp

    default = root / "qwen.gguf"
    path = (
        os.environ.get("QWEN_MODEL", str(default))
        if name != "qwen17"
        else os.environ.get("QWEN17_MODEL", str(root / "qwen17.gguf"))
    )
    model = transcribe_cpp.Model(path, backend="cpu")
    session = model.session(n_threads=threads)

    def decode(samples):
        return session.run(samples, language="en" if name == "qwen-en" else "ja", timestamps="none").text

    return decode


def kanaria_decoder(root, threads):
    import sherpa_onnx

    model = root / "kanaria"
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(model / "encoder.q8.onnx"),
        decoder=str(model / "decoder.onnx"),
        joiner=str(model / "joiner.onnx"),
        tokens=str(model / "tokens.txt"),
        num_threads=threads,
        provider="cpu",
    )

    def decode(samples):
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        return stream.result.text

    return decode
