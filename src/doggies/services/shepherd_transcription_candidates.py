"""会議中の先行結果。最終音声を正本とし、検査できない候補は採用しない（#3092）。

子は完了レコードだけを書き、親だけがmanifestに回収確認を書く。途中結果のidentityとは
別の領域であり、ここに結果があることは文字起こし完了を意味しない。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import wave
from pathlib import Path

from doggies.models.transcription import QUIET_RULE, Plan
from doggies.services import file_transcription, shepherd_session_manifest
from doggies.services.json_store import write_json_atomic
from doggies.services.runlog import current_runlog

RATE = 16000
MIX_RULE = "clock-1000ppm-rms4-duplicate98-v1"


def event(name: str, **fields) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(name, stage="delayed_transcription", **fields)


def fingerprint(plan: Plan) -> str:
    """認識器の順序・利用可能性・資源・境界規則。最終音声identityとは混ぜない。"""
    resources = []
    for rec in plan.candidates:
        for path in file_transcription.required_paths(rec):
            if path is not None and path.is_file():
                stat = path.stat()
                resources.append((str(path), stat.st_size, stat.st_mtime_ns))
    spec = {
        "language": plan.language,
        "candidates": [r.id for r in plan.candidates],
        "unready": [r.id for r, _ in plan.unready],
        "resources": resources,
        "chunking": [plan.chunking.kind, plan.chunking.seconds, QUIET_RULE],
        "mix_rule": MIX_RULE,
    }
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def waveform(pcm: bytes) -> dict:
    """暫定照合用の10ms振幅と1秒RMS。認識本文・原音はログに出さない。"""
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)

    def rms(width):
        return [
            float(np.sqrt(np.mean(part * part)))
            for i in range(0, len(samples), width)
            if len(part := samples[i : i + width])
        ]

    return {"frames": len(samples), "amplitude": rms(RATE // 100), "rms": rms(RATE), "silent": not any(pcm)}


def waveforms_match(old: dict, new: dict) -> bool:
    """試作の暫定値: 50ms平滑化、±50ms相関0.97、1秒RMS差2dB。品質保証ではない。"""
    import numpy as np

    if old["frames"] != new["frames"] or old["silent"] != new["silent"]:
        return False
    if old["silent"]:
        return True
    a, b = np.asarray(old["amplitude"], dtype=float), np.asarray(new["amplitude"], dtype=float)
    expected = math.ceil(new["frames"] / (RATE // 100))
    if a.shape != (expected,) or b.shape != a.shape or not np.isfinite(a).all() or (a < 0).any():
        return False
    if not _volume_matches(old["rms"], new["rms"]):
        return False
    return _amplitude_matches(a, b)


def _volume_matches(old, new):
    if len(old) != len(new):
        return False
    for x, y in zip(old, new, strict=True):
        if not math.isfinite(x) or x < 0:
            return False
        if x < 64 and y < 64:
            continue
        if min(x, y) <= 0 or abs(20 * math.log10(x / y)) > 2:
            return False
    return True


def _amplitude_matches(a, b):
    import numpy as np

    a, b = (np.convolve(v, np.ones(5) / 5, mode="same") for v in (a, b))
    for shift in range(-5, 6):
        x = a[max(0, shift) : len(a) + min(0, shift)]
        y = b[max(0, -shift) : len(b) - max(0, shift)]
        if len(x) < 2:
            continue
        if np.array_equal(x, y):
            return True
        x, y = x - x.mean(), y - y.mean()
        norm = np.linalg.norm(x) * np.linalg.norm(y)
        if norm and float(np.dot(x, y) / norm) >= 0.97:
            return True
    return False


class SourceStateError(ValueError):
    """音源の状態が理由で、先行認識も照合もできない。``reason`` はログに残す名前（#3505）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def source_identity(directory: Path, timing: dict) -> dict:
    """入力の実体と起点。ファイルの長さは録音中に伸びるので識別子には含めない。

    失敗して始まらなかった音源は ``{"absent": True}``、失敗はしていないがまだ始まっていない音源は
    ``{"not_started": True}``（その時点では無い音源として扱う。#3505）。
    途中で欠測した音源・未知の音源・構成の欠けは :class:`SourceStateError`。
    """
    result = {}
    for name, info in timing.items():
        if name not in ("onsite", "remote"):
            raise SourceStateError("unknown_source", "未知の音源")
        if info.get("incomplete") and info.get("started_at") is not None:
            raise SourceStateError("source_dropped", "途中で欠測した音源")
        if info.get("started_at") is None:
            result[name] = {"absent": True} if info.get("incomplete") else {"not_started": True}
            continue
        stat = (directory / f"{name}.wav").stat()
        result[name] = {"started_at": info["started_at"], "device": stat.st_dev, "inode": stat.st_ino}
    if set(result) != {"onsite", "remote"}:
        raise SourceStateError("sources_unsettled", "音源の構成が確定していません")
    return result


def sources_agree(old: dict, new: dict, interval_end_at: float) -> bool:
    """先行認識の時点の音源（``old``）と確定後の音源（``new``）が、その区間について同じか（#3505）。

    先行認識の時点で未開始だった音源は、確定後も始まらなかったか、区間の終わり（``interval_end_at``、
    壁時計の秒）以降に始まったなら同じとみなす。その区間の確定後の録音にも、その音源の音は入らない。
    """
    if set(old) != set(new):
        return False
    for name, before in old.items():
        after = new[name]
        if before == after:
            continue
        if not before.get("not_started"):
            return False
        started = after.get("started_at")
        if not (after.get("absent") or (started is not None and started >= interval_end_at)):
            return False
    return True


def candidate_dir(directory: Path, run_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("先行処理の実行IDが不正です")
    target = directory / "transcription" / "delayed" / run_id
    if not target.resolve().is_relative_to(directory.resolve()):
        raise ValueError("先行結果の保存先がsessionの外です")
    return target


def save(
    directory: Path,
    run_id: str,
    start: int,
    end: int,
    *,
    pcm: bytes,
    text: str,
    signature: str,
    sources: dict,
    timing: dict,
    read_info: dict,
    engine: str | None,
    model: str | None,
) -> None:
    if len(pcm) != (end - start) * 2 or (any(pcm) and not text.strip()):
        raise ValueError("先行結果の音声または本文が未完です")
    target = candidate_dir(directory, run_id) / f"{start}-{end}.json"
    if target.exists():
        raise FileExistsError(target)
    write_json_atomic(
        target,
        {
            "schema": 1,
            "session": str(directory.resolve()),
            "run_id": run_id,
            "start": start,
            "end": end,
            "signature": signature,
            "sources": sources,
            "timing": timing,
            "read_info": read_info,
            "waveform": waveform(pcm),
            "text": text,
            "engine": engine,
            "model": model,
        },
    )


class Candidates:
    """最終認識1回の区間照合。manifestで回収を確認後、終了理由によらず完了レコードを検査する。"""

    def __init__(self, directory: Path, plan: Plan):
        self.directory, self.plan = directory, plan
        self.section = shepherd_session_manifest.read(directory).get("delayed_transcription", {})
        self.signature = None
        self.sources = None
        self.reused_seconds = 0.0

    def match(self, start: int, end: int, pcm: bytes) -> str | None:
        if not isinstance(self.section, dict) or not self.section:
            return None
        reason = "unconfirmed_reap"
        run_id = self.section.get("run_id")
        try:
            if self.section.get("reaped") is not True:
                return None
            if not isinstance(run_id, str):
                return None
            path = candidate_dir(self.directory, run_id) / f"{start}-{end}.json"
            if not path.is_file():
                reason = "no_matching_interval"
                return None
            reason = "invalid_record"
            row = json.loads(path.read_text(encoding="utf-8"))
            reason = self._validate(row, run_id, start, end, pcm)
            if reason != "matched":
                return None
            self.reused_seconds += (end - start) / RATE
            return row["text"]
        except SourceStateError as exc:
            # 確定後の音源の状態で照合できない。その状態の名前を残す（#3505）。
            reason = exc.reason
            return None
        except (
            OSError,
            EOFError,
            wave.Error,
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
            AttributeError,
            IndexError,
        ):
            return None
        finally:
            event(
                "delayed_candidate_checked",
                session=self.directory.name,
                child_run_id=run_id,
                start_frame=start,
                end_frame=end,
                reason=reason,
                reused=reason == "matched",
            )

    def _validate(self, row, run_id, start, end, pcm):
        if (row["schema"], row["session"], row["run_id"], row["start"], row["end"]) != (
            1,
            str(self.directory.resolve()),
            run_id,
            start,
            end,
        ):
            return "invalid_record"
        if self.signature is None:
            self.signature = fingerprint(self.plan)
        if row["signature"] != self.signature:
            return "recognition_changed"
        recognized = any(row["engine"] == rec.runtime and row["model"] == rec.model for rec in self.plan.candidates)
        if not row["waveform"]["silent"] and not recognized:
            return "recognition_changed"
        if self.sources is None:
            timing, _ = shepherd_session_manifest.read_section(self.directory, "sources")
            self.sources = source_identity(self.directory, timing)
        interval_end_at = row["read_info"]["origin"] + end / RATE
        if not sources_agree(row["sources"], self.sources, interval_end_at) or not self._input_ranges_match(row):
            return "sources_changed"
        if not waveforms_match(row["waveform"], waveform(pcm)):
            return "waveform_changed"
        if not isinstance(row["text"], str) or (any(pcm) and not row["text"].strip()):
            return "invalid_text"
        return "matched"

    def _input_ranges_match(self, row):
        """候補が参照した原音範囲が確定原音にも存在する。時計補正の差は続く波形照合で判定する。"""
        assert self.sources is not None
        if set(row["timing"]) != set(self.sources):
            return False
        active = [(name, info) for name, info in row["timing"].items() if info.get("started_at") is not None]
        if row["read_info"]["origin"] != min(info["started_at"] for _, info in active):
            return False
        ranges = row["read_info"]["ranges"]
        if len(ranges) != len(active):
            return False
        for (name, info), span in zip(active, ranges, strict=True):
            if name not in self.sources or span["started_at"] != self.sources[name].get("started_at"):
                return False
            first, last, written = span["first"], span["last"], info["written_frames"]
            if not all(type(v) is int for v in (first, last, written)) or not 0 <= first <= last <= written:
                return False
            with wave.open(str(self.directory / f"{name}.wav"), "rb") as source:
                if written > source.getnframes():
                    return False
        return True
