"""会議後の CPU 認識。版を固定したローカルファイルだけを読み、録音ごとにセッションを共有する。"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import time
import wave
from pathlib import Path
from typing import Any

from doggies.models.transcription import ModelLoader

RUNTIME = "onnxruntime"
SAMPLE_RATE = 16000
MAX_SOURCE_RATE = 384000


def installed() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


class UnsupportedAudio(ValueError):
    """扱えない音声（16 bit の WAV でない、または WAV として読めない）。"""


def read_pcm(path: Path) -> tuple[Any, dict[str, Any] | None]:
    """16 bit の WAV を、16 kHz・mono の float32 の PCM（numpy の 1 次元配列）にする。それ以外は ``UnsupportedAudio``。

    2 つ目の値は直したときの元の形式（``rate``・``channels``）と直すのにかかった時間（``ms``）。16 kHz・mono の
    WAV は直さずに読み（``None``）、直す処理を通らない（#3215）。
    """
    try:
        with wave.open(str(path), "rb") as source:
            rate, channels, width = source.getframerate(), source.getnchannels(), source.getsampwidth()
            frames = source.readframes(source.getnframes())
    except (wave.Error, EOFError) as exc:
        raise UnsupportedAudio(f"WAV として読めません（{type(exc).__name__}: {exc}）") from exc
    if width != 2 or not 0 < rate <= MAX_SOURCE_RATE or channels <= 0:
        raise UnsupportedAudio(f"16 bit の WAV だけを扱います（この音声は {rate} Hz・{channels} ch・{width * 8} bit）")
    import numpy as np

    if (rate, channels) == (SAMPLE_RATE, 1):
        pcm = np.frombuffer(frames, dtype="<i2").astype(np.float32)
        pcm *= 1 / 32768.0
        return pcm, None
    started = time.monotonic()
    pcm = _to_16k_mono(frames, rate, channels)
    return pcm, {"rate": rate, "channels": channels, "ms": round((time.monotonic() - started) * 1000, 2)}


def _to_16k_mono(frames: bytes, rate: int, channels: int) -> Any:
    """16 bit の PCM を、チャンネルの平均を取り、16 kHz に直す（#3215）。

    サンプルレートは周波数の上で直す（8 kHz より上の成分を捨てる、低いレートなら 0 で埋めてから長さを変える）。
    48 kHz・44.1 kHz・8 kHz を同じ式で扱える。帯域を切らない間引きや線形補間は、高い音が別の高さに化けて残るので
    使わない。末尾を 0 で詰めて長さをレートの比の倍数（44.1 kHz なら 441 標本）にそろえ、時間がずれないようにする。
    区間（数十秒）ごとに呼ぶので、録音全体をメモリに載せない。
    """
    import numpy as np

    samples = np.frombuffer(frames, dtype="<i2")
    samples = samples[: len(samples) // channels * channels].reshape(-1, channels)
    mono = samples.mean(axis=1, dtype=np.float64) / 32768.0
    count = len(mono) * SAMPLE_RATE // rate
    if count == 0:
        return np.zeros(0, dtype=np.float32)
    step = rate // math.gcd(rate, SAMPLE_RATE)
    padded = np.concatenate([mono, np.zeros(-len(mono) % step)])
    length = len(padded) * SAMPLE_RATE // rate
    spectrum = np.fft.rfft(padded)
    kept = np.zeros(length // 2 + 1, dtype=spectrum.dtype)
    width = min(len(kept), len(spectrum))
    kept[:width] = spectrum[:width]
    out = np.fft.irfft(kept, length) * (length / len(padded))
    return out[:count].astype(np.float32)


class Loaded:
    """Haas と Parakeet の TDT。ラベルと継続時間を貪欲に選び、状態は区間ごとに初期化する。"""

    def __init__(self, path: Path, threads: int, *, loader: ModelLoader):
        if loader not in ("haas", "parakeet"):
            raise ValueError("未対応のモデル読み込み方式です")
        import numpy as np
        import onnxruntime as ort

        root = path.parent
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1

        def session(name: str) -> Any:
            return ort.InferenceSession(str(root / name), sess_options=options, providers=["CPUExecutionProvider"])

        self.config = json.loads((root / "config.json").read_text(encoding="utf-8"))
        self.loader = loader
        if self.loader == "haas":
            self.encoder = session(path.name)
            self.step = session("decoder_step.onnx")
            self.joint = session("decoder_joint.onnx")
            self.vocab = json.loads((root / "vocab.json").read_text(encoding="utf-8"))
            pieces = json.loads((root / "tokenizer.json").read_text(encoding="utf-8"))["pieces"]
            self.control = {piece for piece, _, kind in pieces if kind == "control"}
            win = np.fromfile(root / "mel_window.f32", dtype="<f4")
            self.window = np.pad(win, (512 - win.size) // 2)
            self.filters = np.fromfile(root / "mel_filterbank.f32", dtype="<f4").reshape(128, 257)
        else:
            import onnx_asr

            # #518 と同じ CPU 用 NumPy 前処理。ローカルの固定ディレクトリだけを指定。
            self.parakeet = onnx_asr.load_model(
                "nemo-conformer-tdt",
                path=root,
                quantization="int8",
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )

    def close(self) -> None:
        # ORT セッションは最後の参照を解放した時点で閉じる。
        if self.loader == "haas":
            del self.encoder, self.joint, self.step
        else:
            del self.parakeet

    def run(self, samples: Any) -> str:
        import numpy as np

        if len(samples) < 320:
            return ""
        if self.loader == "haas":
            cfg = self.config["mel"]
            pre = samples.copy()
            pre[1:] -= cfg["preemph"] * samples[:-1]
            frames = np.lib.stride_tricks.sliding_window_view(np.pad(pre, 256), 512)[::160][: len(samples) // 160]
            spectrum = np.fft.rfft(frames * self.window)
            power = spectrum.real.astype(np.float32) ** 2 + spectrum.imag.astype(np.float32) ** 2
            mel = np.log(self.filters @ power.T + np.float32(cfg["log_guard"])).astype(np.float64)
            mel = (mel - mel.mean(axis=1, keepdims=True)) / (mel.std(axis=1, ddof=1, keepdims=True) + cfg["std_eps"])
            encoded, length = self.encoder.run(
                None,
                {
                    "mel": mel[None].astype(np.float32),
                    "speaker_embedding": np.zeros((1, self.config["speaker_embedding_dim"]), np.float32),
                    "speaker_weight": np.zeros(1, np.float32),
                },
            )
            return self._haas(encoded[0, : int(length[0])])
        return self.parakeet.recognize(samples, sample_rate=SAMPLE_RATE)

    def _haas(self, frames: Any) -> str:
        """発言どおりのモードを使い、空白ラベルでは予測器を進めない。"""
        import numpy as np

        blank = self.config["blank_id"]
        state = np.zeros((1, self.config["state_size"]), np.float32)
        projection = None
        label: int | None = blank
        pieces = []
        pos = count = 0
        while pos < len(frames):
            frame = frames[pos : pos + 1]
            if label is None:
                token, duration, _ = self.joint.run(None, {"encoded_projected": frame, "decoder_projected": projection})
            else:
                projection, state, token, duration, _ = self.step.run(
                    None,
                    {
                        "encoded_projected": frame,
                        "decoder_state": state,
                        "label": np.array([label], np.int32),
                        "mode": np.array([0], np.int32),
                    },
                )
            label = int(token[0])
            advance = self.config["durations"][int(duration[0])]
            if label == blank:
                label = None
                advance = max(1, advance)
            else:
                piece = self.vocab[label]
                if piece not in self.control:
                    pieces.append(piece)
                count += 1
                if count >= self.config["max_symbols"]:
                    advance = max(1, advance)
            pos += advance
            if advance:
                count = 0
        data = b"".join(
            bytes([int(piece[3:5], 16)])
            if re.fullmatch(r"<0x[0-9A-Fa-f]{2}>", piece)
            else piece.replace("▁", " ").encode()
            for piece in pieces
        )
        return re.sub(
            r"\s+(?=[" + re.escape("".join(self.config["punctuation"])) + r"])", "", data.decode(errors="replace")
        ).strip()
