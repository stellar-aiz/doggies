"""System audio capture subprocess management (doggies-systap)."""

from __future__ import annotations

import asyncio
import platform
from pathlib import Path

from doggies.models.settings import Settings
from doggies.models.whisper import systap_binary_path
from doggies.services.subprocess_stderr import StderrTap
from doggies.services.transcription_rules import clean_line
from doggies.services.whisper import (
    _require_model,
    dedup_within_line,
    find_whisper_binary,
    is_noise,
    require_whisper_binary,
    terminate_stream_process,
    whisper_setup_hint,
)


READY_SIGNAL = "[systap:ready]"

# ScreenCaptureKit の下限（macOS 13.0）。
_MIN_MACOS = (13, 0)
# WASAPI の event-driven loopback は Windows 10 1703 (build 15063) より前だと再生が
# 無い間イベントを発火せず、無音区間でキャプチャが止まる（PortAudio #935）。それ以降を
# 前提にすることで、無音レンダーストリームを並走させる回避策を持たずに済む（#1478）。
_MIN_WINDOWS_BUILD = 15063


def binary_path() -> Path:
    """Return the path to the doggies-systap binary."""
    return systap_binary_path()


def _macos_supported() -> bool:
    mac_ver = platform.mac_ver()[0]
    if not mac_ver:
        return False
    parts = mac_ver.split(".")
    major = int(parts[0])
    minor = int(parts[1]) if len(parts) > 1 else 0
    return (major, minor) >= _MIN_MACOS


def _windows_supported() -> bool:
    # platform.version() は Windows で "10.0.19045" 形式（major.minor.build）。
    parts = platform.version().split(".")
    if len(parts) < 3 or not parts[2].isdigit():
        return False
    return int(parts[2]) >= _MIN_WINDOWS_BUILD


def is_available() -> bool:
    """Report whether system audio capture can run on this machine.

    バイナリの実体は platform ごとに別（macOS: ScreenCaptureKit の Swift ビルド /
    Windows: WASAPI loopback の Rust ビルド）だが、``systap_binary_path`` が吸収するので
    ここでは「実体があるか」と「OS が下限を満たすか」だけを見る。Windows は whisper-cli を
    PATH から自力で探さず Python 側が渡す設計なので、その実体の有無もここで確認する（#1478）。
    """
    if not binary_path().exists():
        return False
    system = platform.system()
    if system == "Darwin":
        return _macos_supported()
    if system == "Windows":
        return find_whisper_binary("whisper-cli") is not None and _windows_supported()
    return False


def unavailable_hint() -> str:
    """``is_available()`` が False のときに表示する、この platform での前提条件。

    ユーザーが次に何をすればよいかは platform で全く違う（macOS: ``make systap`` /
    Windows: バイナリ欠落なら配布ビルド利用等、whisper-cli 欠落なら ``doggies shepherd
    setup``）ので、呼び出し側で分岐させず文言をここに閉じる。

    Windows は ``is_available()`` と同じ判定順序（バイナリ → whisper-cli → OS ビルド）で
    最初に失敗した条件だけを案内する。そうしないと、systap バイナリが欠落しているだけなのに
    「whisper.cpp を取得してください」という**既に満たされていて効かない**導線を返し、
    真因の特定を遠回りさせてしまう（#1936。#1807 の brew 誤誘導と同クラス）。whisper.cpp 側の
    導線（``doggies shepherd setup``）とは原因の在処が別で setup の管轄外なので、systap
    バイナリ自体は README.md 既存の導線（配布ビルド同梱 / vendor 配置 / 開発機は
    ``make systap-windows``）を案内する。
    """
    system = platform.system()
    if system == "Darwin":
        return "macOS 13+ and doggies-systap required"
    if system == "Windows":
        if not binary_path().exists():
            return (
                "doggies-systap.exe not found — "
                "配布ビルドを使うか vendor/ に配置するか、開発機では make systap-windows でビルドしてください"
            )
        if find_whisper_binary("whisper-cli") is None:
            return f"Windows 10 1703+ x64 and whisper.cpp required — {whisper_setup_hint()}"
        return "Windows 10 1703+ x64 required (systap binary and STT runtime are already present)"
    return f"{system} is not supported"


def native_stt_unsupported_reason() -> str | None:
    """``--stt native`` がこの platform で使えないなら、ユーザー向けの理由を返す（#1478）。

    native STT の実体は macOS 26+ の SpeechAnalyzer しか無い。それ以外で受理すると
    systap binary が ``--stt-backend native`` を蹴って「起動したのに ``[remote]`` が
    一生出ない」になり、transcript からは原因が読めない。CLI の入口で断るための seam。

    ``is_available`` / ``unavailable_hint`` と同じく **対応 OS を列挙する側**で書く。
    「Windows だけ除外」にすると、Linux が素通りして subprocess の奥で無言に失敗する。
    Windows 版 native STT は #1542 が扱う。
    """
    system = platform.system()
    if system == "Darwin":
        return None
    if system == "Windows":
        return (
            "--stt native is not supported on Windows yet (it uses the macOS 26+ SpeechAnalyzer).\n"
            "Use --stt whisper. Windows native STT is tracked in "
            "https://github.com/stellar-aiz/doggies/issues/1542"
        )
    return f"--stt native requires macOS 26+ (SpeechAnalyzer); {system} is not supported. Use --stt whisper."


def _should_skip(line: str, prev: str) -> bool:
    """Return True if the transcript line should be discarded."""
    if not line:
        return True
    if line == prev:
        return True
    return is_noise(line)


async def _start_systap_process(
    stt_backend: str = "whisper",
    source: str = "system",
    language: str = "ja",
) -> asyncio.subprocess.Process:
    """Launch the doggies-systap subprocess.

    ``stt_backend`` は ``"whisper"`` (既存挙動、whisper-cli) または ``"native"``
    (macOS 26+ SpeechAnalyzer)。``source`` は ``"system"`` (SCK スピーカー出力) または
    ``"mic"`` (AVAudioEngine マイク)。``"mic"`` は ``stt_backend="native"`` でのみ動作する
    (Swift 側で validation)。``language`` は ISO 639-1 (whisper / native とも Swift 側へ
    そのまま渡す。native は SpeechTranscriber.supportedLocales と照合して locale 解決する)。
    """
    args: list[str] = [str(binary_path()), "--stt-backend", stt_backend, "--source", source]
    if stt_backend == "whisper":
        cfg = Settings.load_user().whisper
        model_path = cfg.model_path(language)
        # doggies-systap の whisper-cli はモデル必須。未DLのまま binary に渡すと
        # [remote] 側が無言失敗するため、起動前に存在を確認して明示エラーにする (#901)。
        # whisper-stream バイナリの有無は systap 経路では不要（別経路のマイク側の関心事）なので
        # check しない。source-neutral 例外＋導線組み立ては共有 seam ``_require_model`` に委譲。
        _require_model(
            model_path,
            cfg.model_for_language(language),
            language=language,
            model_key=cfg.resolve_model_key(language),
        )
        args += [
            "--model",
            str(model_path),
            "--language",
            language,
            "--chunk-seconds",
            "5",
            "--threads",
            "4",
        ]
        if platform.system() == "Windows":
            # macOS ビルドは whisper-cli を PATH から自力で探すが、Windows では実行ファイルの
            # 置き場が doggies 管理下（``whisper_bin_dir``）で PATH に載らないため、解決を
            # Python 側に寄せて絶対パスを渡す（#1478）。
            args += ["--whisper-cli", str(require_whisper_binary("whisper-cli"))]
    else:
        # native: モデル DL は AssetInventory 任せ、chunk/threads は不要
        args += ["--language", language]
    return await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def _signal_ready(ready_event: asyncio.Event | None) -> None:
    """Set the ready event once (idempotent)."""
    if ready_event is not None and not ready_event.is_set():
        ready_event.set()


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    """後方互換の別名。実体は ``whisper.terminate_stream_process``（#1939 で共有化）。

    whisper-stream 側にも同じ停止規律が必要になったため、下層の whisper.py へ移した
    （systap は whisper を import 済みで、逆向きは循環になる）。macOS の SCStream/coreaudiod
    リソース解放・Windows の TerminateProcess 契約の詳細は移設先の docstring を参照。
    """
    await terminate_stream_process(proc)


async def stream(
    queue: asyncio.Queue[str],
    ready_event: asyncio.Event | None = None,
    stt_backend: str = "whisper",
    source: str = "system",
    language: str = "ja",
) -> None:
    """Start doggies-systap and send transcript lines to queue.

    ``stt_backend`` / ``source`` / ``language`` を Swift binary にそのまま pass-through する。
    既定は既存挙動 (whisper + system + ja)。``[onsite]`` / ``[remote]`` の prefix は
    呼び出し側 (session._stream_with_prefix) が付与するため、ここでは tagging しない。

    ``[systap:ready]`` に至らないまま非 0 で終了した場合は、stderr 末尾と exit code を
    載せた ``AudioSourceUnavailable`` を送出する（#552）。従来は stderr を捨てていたため、
    引数不一致で即死した古いバイナリが ``[remote]`` の無言欠落にしか見えなかった。
    """
    proc = await _start_systap_process(stt_backend=stt_backend, source=source, language=language)
    assert proc.stdout is not None
    async with StderrTap(proc, name="doggies-systap") as tap:
        try:
            ready = False
            prev = ""
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = clean_line(raw.decode(errors="replace"))
                if line == READY_SIGNAL:
                    _signal_ready(ready_event)
                    ready = True
                    continue
                line = dedup_within_line(line)
                if _should_skip(line, prev):
                    continue
                prev = line
                await queue.put(line)

            await tap.raise_if_startup_failed(ready=ready)
        finally:
            await _terminate_process(proc)
