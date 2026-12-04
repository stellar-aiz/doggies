"""Whisper subprocess management (stream + file) and noise filtering."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.models.settings import Settings
from doggies.models.transcription import MODELS, FileRun, Model, model_path_for_key
from doggies.models.whisper import LANGUAGE_DEFAULT_MODELS, whisper_bin_dir
from doggies.services.subprocess_stderr import StderrTap
from doggies.services.transcription_rules import (
    FILE_TRANSCRIBE_TIMEOUT_SEC,
    STT_MODELS_RECOVERY,
    clean_line,
    file_body,
    file_threads,
    is_bracketed_marker,
    require_model,
)

log = logging.getLogger(__name__)


#: whisper.cpp（whisper-stream / whisper-cli）が標準出力に混ぜる診断の行の接頭辞。whisper.cpp に固有なので、
#: 共通の決まり（``transcription_rules``）ではなくここに置く（#3176）。
DEBUG_PREFIXES = ["load_backend:", "ggml_", "whisper_", "init:"]


def is_debug_line(line: str) -> bool:
    return any(line.startswith(p) for p in DEBUG_PREFIXES)


NOISE_SUBSTRINGS = [
    "ご視聴",
    "字幕",
    "チャンネル登録",
    "次の動画",
    "ありがとうございま",
    "[BLANK_AUDIO]",
    "[Start speaking]",
]

# Filler tokens that whisper hallucinates during silence. A transcript line
# is treated as noise when *every* whitespace-separated token is one of these
# (after stripping trailing punctuation). This covers both single fillers that
# escape the `len <= 3` filter ("ごめんなさい") and whisper-stream's
# whitespace-joined hallucination lines, where each short token would pass
# individually once concatenated ("ごめん はい"). Matching is token-exact, so
# real speech that merely contains a filler morpheme is left alone
# (e.g. "ごめんなさい、遅れます").
FILLER_TOKENS = frozenset(
    {
        "うん",
        "うんうん",
        "ええ",
        "ええと",
        "えっと",
        "ごちそう",
        "ごめん",
        "ごめんね",
        "ごめんなさい",
        "そうそう",
        "なるほど",
        "はい",
    }
)

_TRAILING_PUNCT = "。、！？!?.…"


def _is_filler_only(line: str) -> bool:
    """Return True if every whitespace-separated token is a filler token.

    whisper-stream concatenates several hallucinated fillers into one line
    during silence ("ごめん はい"); checking each token individually catches
    those even though the joined line escapes the `len <= 3` filter. A line
    with at least one non-filler token is treated as real speech.
    """
    tokens = line.split()
    if not tokens:
        return False
    return all(tok.rstrip(_TRAILING_PUNCT) in FILLER_TOKENS for tok in tokens)


def is_noise(line: str) -> bool:
    if is_bracketed_marker(line):
        return True
    if any(sub in line for sub in NOISE_SUBSTRINGS):
        return True
    if len(line) <= 3:
        return True
    if _is_filler_only(line):
        return True
    return False


def _longest_common_prefix_len(a: str, b: str) -> int:
    n = 0
    for ca, cb in zip(a, b, strict=False):
        if ca != cb:
            break
        n += 1
    return n


def _is_near_duplicate(a: str, b: str) -> bool:
    """Return True if ``a`` and ``b`` look like the same utterance transcribed
    twice across a whisper-stream chunk boundary.

    Handles the three patterns observed in shepherd listen transcripts:
    - exact match (``"了解です" == "了解です"``)
    - one is a prefix of the other (``"合計の"`` ⊂ ``"合計の例えば3回リターン"``)
    - long shared prefix with very short divergent tails — the typical
      sliding-window hedge where whisper disagreed only on punctuation or a
      final particle (``"…なの?"`` vs ``"…なのか"``)
    """
    longer = max(len(a), len(b))
    if longer == 0:
        return False
    lcp = _longest_common_prefix_len(a, b)
    if lcp == min(len(a), len(b)):
        return True
    return lcp / longer >= 0.9 and (len(a) - lcp) <= 2 and (len(b) - lcp) <= 2


def dedup_within_line(line: str) -> str:
    """Collapse consecutive near-duplicate whitespace tokens within a line.

    whisper-stream's sliding window (``--step 4000 --length 15000``) re-
    transcribes overlap regions and emits the result as a single line with
    duplicated phrases separated by whitespace. This collapses such
    consecutive duplicates, keeping the longer (more informative) variant.
    Within-token repetitions (no whitespace separator) are out of scope.
    """
    tokens = line.split()
    if len(tokens) < 2:
        return line
    out = [tokens[0]]
    for tok in tokens[1:]:
        if _is_near_duplicate(out[-1], tok):
            if len(tok) > len(out[-1]):
                out[-1] = tok
        else:
            out.append(tok)
    return " ".join(out)


def _require_model(model_path: Path, model: Model, *, language: str, model_key: str) -> None:
    """ggml モデルが揃っているかを subprocess 起動前に確認する (#799, #898, #901, #1755)。

    whisper-stream 経路（``_preflight``）と doggies-systap の whisper-cli 経路（``services/systap.py``）と
    5 秒ごとのファイル転写の whisper-cli 経路（:func:`preflight_file`）から呼ばれる。どれも会議中の文字起こしの
    経路で、#3185 で listen・join からは呼ばれなくなった（経路ごと後続の PR で外す）。確認と文面の組み立ては
    共通の :func:`~doggies.services.transcription_rules.require_model` に委ね、ここは whisper.cpp に固有の
    取得導線（言語別の既定でないモデルは ``whisper.model`` の書き方を案内する）だけを決める。
    """
    if model_key in LANGUAGE_DEFAULT_MODELS.values():
        recovery = STT_MODELS_RECOVERY
    else:
        recovery = (
            f"→ ~/.doggies/config/settings.json の whisper.model に "
            f'{{"{language}": "{model_key}"}} を明示してから、'
            "doggies deps ensure --stt-models を実行してください。"
        )
    require_model(model_path, model, language=language, model_key=model_key, recovery=recovery)


def find_whisper_binary(name: str) -> Path | None:
    """whisper.cpp の実行ファイルを PATH → doggies 管理ディレクトリの順で探す (#1478)。

    PATH を先に見るので、パッケージマネージャで入れた（あるいはユーザーが意図して置いた）
    ものが常に優先される。Windows には brew 相当が無く ``doggies shepherd setup`` が
    :func:`~doggies.models.whisper.whisper_bin_dir` へ公式リリースを展開するため、
    そこも候補に含める。``shutil.which`` は Windows では PATHEXT を見るので、PATH 経由なら
    ``.exe`` の補完は自動で効く。

    実行ビットも ``shutil.which`` と同じ基準で見る（#1549）。``is_file()`` だけで受理すると、
    展開が途中で切れた・実行ビットの落ちたコピーを「見つかった」と返してしまい、spawn まで
    進んで生の ``PermissionError`` になる。バイナリ欠落を導線つきエラーへ変換するのが
    ``_preflight`` の役目なので、そこを素通りさせない。
    """
    found = shutil.which(name)
    if found:
        return Path(found)
    filename = f"{name}.exe" if sys.platform == "win32" else name
    candidate = whisper_bin_dir() / filename
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        return None
    return candidate


def whisper_setup_hint() -> str:
    """whisper.cpp 実行ファイルが欠けているときの取得導線（platform 別）。

    Windows には brew が無く、実行ファイルは ``doggies shepherd setup`` が公式リリース zip
    から展開する（#1478）。文言を 1 箇所に集約して、実行時（``_preflight``）と
    ``doggies deps ensure --stt-models`` の両導線が食い違わないようにする。
    """
    if sys.platform == "win32":
        return "→ doggies shepherd setup を実行して whisper.cpp を取得してください。"
    return "→ brew install whisper-cpp でインストールしてください。"


def require_whisper_binary(name: str) -> Path:
    """whisper.cpp 実行ファイルを解決する。無ければ導線つき :class:`AudioSourceUnavailable`。

    同じ文言が whisper-stream（``_preflight``）/ whisper-cli のファイル転写（``preflight_file``）/
    systap の Windows 経路（``services/systap.py``）の 3 箇所に散っていたのをここへ集約した
    （#1557）。取得導線の文言そのものは引き続き ``whisper_setup_hint`` が単一の正。
    """
    binary = find_whisper_binary(name)
    if binary is None:
        raise AudioSourceUnavailable(f"音声認識バイナリ {name} が見つかりません。\n{whisper_setup_hint()}")
    return binary


def _preflight(model_path: Path, model: Model, *, language: str, model_key: str) -> Path:
    """whisper-stream バイナリと ggml モデルが揃っているかを subprocess 起動前に確認する (#799, #898)。

    欠落していれば source-neutral な :class:`AudioSourceUnavailable` を、ユーザー向けの
    実行可能メッセージ（原因＋取得導線）付きで送出する。これにより、バイナリ未インストール
    （従来 ``FileNotFoundError`` → 「タイムアウト」誤誘導）も、モデル未DL（従来 whisper-stream
    が即終了 → 無言タイムアウト）も、明示的なエラーに変わる。whisper 固有の導線文字列を組み立てる
    のはこの adapter 層だけで、domain（session）は ``message`` を不透明に運ぶ。

    バイナリ → モデルの順で確認する（バイナリは無条件に必要なので先に弾く）。モデル check は
    systap whisper-cli 経路と共有する ``_require_model`` に委譲する (#901)。解決したバイナリの
    パスを返すので、呼び出し側は PATH 外（Windows の doggies 管理ディレクトリ）にあるものも
    そのまま起動できる。
    """
    binary = require_whisper_binary("whisper-stream")
    _require_model(model_path, model, language=language, model_key=model_key)
    return binary


def preflight_file(language: str = "ja", *, model_key: str | None = None) -> tuple[Path, Path]:
    """``whisper-cli`` 実行ファイルと ggml モデルの存在を確認し ``(binary, model_path)`` を返す (#1557)。

    ``_preflight``（whisper-stream）のファイル転写版で、会議中の 5 秒ごとの転写（``FileSTTEngine``）と
    ``scripts/win_probe.py`` が使う。``shepherd ingest`` と会議後の文字起こしは使わない（#3176。取り込み前の判定は
    ``services/file_transcription``）。欠落時は導線つきの :class:`AudioSourceUnavailable` を送出する。

    ``model_key`` は呼び出し側が始めた時点で決めたモデル（#2993）。1 つの録音を区間に分けて
    何度も呼ぶ経路は、これを渡して途中の設定変更でモデルが混ざらないようにする。``None`` なら
    その時点の設定から解決する。
    """
    key = model_key or Settings.load_user().whisper.resolve_model_key(language)
    binary = require_whisper_binary("whisper-cli")
    model_path = model_path_for_key(key)
    _require_model(model_path, MODELS[key], language=language, model_key=key)
    return binary, model_path


# 利用者は PC で作業を続けるので、ファイル転写の whisper-cli は利用者の操作に譲る（#2987）。
# スレッド数は論理プロセッサ数から 2 を引き（最低 1）、優先度は 1 段下げる。OS によらない。
# Windows は起動時に優先度クラスを指定し、それ以外は起動直後に nice を上げる。
# 会議中の速報（whisper-stream）・systap 内部の whisper・doggies-speech はこの決まりの外。
_BELOW_NORMAL_NICE = 10


def _below_normal_spawn() -> dict[str, Any]:
    """Windows で子を「通常以下」の優先度クラスで起動する引数。それ以外の OS では空。"""
    if sys.platform == "win32":
        return {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
    return {}


def _lower_priority(pid: int) -> str:
    """起動した子の優先度を 1 段下げ、結果を返す。下げられなくても転写は続ける。"""
    if sys.platform == "win32":
        return "below_normal"  # 起動時の creationflags で下がっている
    try:
        os.setpriority(os.PRIO_PROCESS, pid, _BELOW_NORMAL_NICE)
    except ProcessLookupError:
        # 下げる前に子が終わって回収されていた。失敗ではないので lower_failed と分ける（#3045）
        log.info("whisper-cli は優先度を下げる前に終了していました（pid=%d）", pid)
        return "already_exited"
    except OSError as e:
        log.warning("whisper-cli の優先度を下げられませんでした（pid=%d）: %s", pid, e)
        return "lower_failed"
    return "below_normal"


async def transcribe_file(audio_path: Path, language: str = "ja", *, model_key: str | None = None) -> str | None:
    """音声ファイルを ``whisper-cli`` で一括転写した本文（:func:`run_file` の本文だけ）。"""
    return (await run_file(audio_path, language=language, model_key=model_key)).text


async def run_file(
    audio_path: Path,
    language: str = "ja",
    *,
    on_spawn: Callable[[int], None] | None = None,
    model_key: str | None = None,
) -> FileRun:
    """音声ファイルを ``whisper-cli`` で一括転写する (#1557)。

    ライブ経路の :func:`stream` が whisper-stream（PCM ストリーム専用）を使うのに対し、
    こちらはファイルを直接受ける ``whisper-cli`` を使う。引数体系は doggies-systap の
    Windows 実装（``rust/doggies-systap``）が chunk WAV に対して使っているものと同じに揃える。

    バイナリ / モデルの欠落は :class:`AudioSourceUnavailable`（導線つき）。転写そのものが
    失敗した場合は ``None`` を返す。``model_key`` は :func:`preflight_file` と同じ。
    """
    binary, model_path = preflight_file(language, model_key=model_key)
    threads = file_threads()
    proc = await asyncio.create_subprocess_exec(
        str(binary),
        "--model",
        str(model_path),
        "--language",
        language,
        "--threads",
        str(threads),
        "--no-timestamps",
        str(audio_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **_below_normal_spawn(),
    )
    priority = _lower_priority(proc.pid)
    if on_spawn is not None:
        # 終了後に CPU 時間を読むため、呼び出し側が起動直後に子プロセスを開ける（Windows）。
        on_spawn(proc.pid)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=FILE_TRANSCRIBE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        log.error("whisper-cli timed out after %ds: %s", FILE_TRANSCRIBE_TIMEOUT_SEC, audio_path)
        return FileRun(None, "whisper-cli", threads=threads, priority=priority, returncode=proc.returncode)
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    run = FileRun(None, "whisper-cli", threads=threads, priority=priority, returncode=proc.returncode, stderr=stderr)
    if proc.returncode != 0:
        log.error("whisper-cli exited %d: %s", proc.returncode, stderr.decode(errors="replace").strip())
        return run
    # whisper-cli は転写を stdout、進捗ログを stderr に出す。stdout に混ざる診断の行は先に落とす。
    lines = stdout.decode("utf-8", errors="replace").splitlines()
    return dataclasses.replace(
        run, text=file_body("\n".join(line for line in lines if not is_debug_line(clean_line(line))))
    )


async def _start_whisper_process(language: str = "ja") -> asyncio.subprocess.Process:
    """Launch the whisper-stream subprocess."""
    cfg = Settings.load_user().whisper
    model_key = cfg.resolve_model_key(language)
    model = cfg.model_for_language(language)
    model_path = cfg.model_path(language)
    binary = _preflight(model_path, model, language=language, model_key=model_key)
    return await asyncio.create_subprocess_exec(
        str(binary),
        "--model",
        str(model_path),
        "--language",
        language,
        "--step",
        "4000",
        "--length",
        "15000",
        "--vad-thold",
        "0.8",
        "--threads",
        "4",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def _signal_ready(ready_event: asyncio.Event | None) -> None:
    """Set the ready event once (idempotent)."""
    if ready_event is not None and not ready_event.is_set():
        ready_event.set()


async def terminate_stream_process(proc: asyncio.subprocess.Process) -> None:
    """STT サブプロセスを確実に畳む（terminate → wait(5s) → kill）。

    cancel 経路で proc を放置すると、macOS では SCStream/coreaudiod のリソースが掴まれたままに
    なり（systap の従来コメント参照）、Windows では subprocess transport が loop close 後の GC で
    "Event loop is closed" を stderr へ吐く（#1939）。whisper-stream（本モジュール）と
    doggies-systap（``services/systap.py``）の 2 経路で同じ規律が要るため、下層のここに置いて
    共有する（systap は whisper を import 済みで、逆向きは循環になる）。

    Windows の ``terminate()`` は TerminateProcess（即死）。失われるのは処理中チャンク分だけで、
    出力済み行は flush 済みという契約は #1478 意思決定 #4 のとおり。
    """
    try:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
    finally:
        # Windows Proactor では、wait() 完了後も stdio パイプの transport が「EOF を読み切る」まで
        # 開いたままになりうる。loop close 後の GC で __del__ が close を試み
        # "Event loop is closed" を stderr へ吐く（#1939）ため、ここで明示的に閉じる。
        # ``_transport`` は private だが、asyncio に public な close API が無く、
        # 存在しなければ suppress で無害に流れる。
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()


def _should_skip(line: str, prev: str) -> bool:
    """Return True if the transcript line should be discarded."""
    if not line:
        return True
    if is_debug_line(line) or is_noise(line):
        return True
    return line == prev


async def stream(
    queue: asyncio.Queue[str],
    ready_event: asyncio.Event | None = None,
    language: str = "ja",
) -> None:
    """Start whisper-stream and send clean transcript lines to queue.

    If *ready_event* is provided it will be set when the first stdout line
    arrives – meaning the model has finished loading and audio processing
    has begun.

    stdout が 1 行も来ないまま非 0 で終了した場合は、stderr 末尾と exit code を載せた
    :class:`AudioSourceUnavailable` を送出する（#552）。従来はこれを捨てていたため、
    録音デバイス 0 件のような即死が「準備がタイムアウトしました」に化けていた。
    """
    proc = await _start_whisper_process(language=language)
    assert proc.stdout is not None

    async with StderrTap(proc, name="whisper-stream") as tap:
        try:
            ready = False
            prev = ""
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                _signal_ready(ready_event)
                ready = True
                line = dedup_within_line(clean_line(raw.decode(errors="replace")))
                if _should_skip(line, prev):
                    continue
                prev = line
                await queue.put(line)

            await tap.raise_if_startup_failed(ready=ready)
        finally:
            # cancel（listen の通常停止）でも whisper-stream を必ず畳む。systap.stream には
            # 同じ finally が最初からあったが、こちらには無く、停止経路で proc が放置されて
            # subprocess transport が loop close 後の GC で "Event loop is closed" を stderr へ
            # 吐いていた（#1939。実測で host / worker 両プロセスから計 4 件）。
            await terminate_stream_process(proc)
