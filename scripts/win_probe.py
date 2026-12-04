"""Windows の音声・STT 経路を LLM 0 ターンで測る probe。

## なぜ要るか

#1478（Windows で listen を使えるようにする）は 2026-08-02 に Close されたが、受入条件の
AC-3 / AC-4 / AC-5 は ``[MANUAL]`` で「Windows 実機でのリリース前 UAT で検証する。PR マージ
可否は自動検証（[LOGIC] / [BUILD]）で判定する」と明記されていた。その UAT は実施されておらず
（#1549 が「実機 UAT に入る前に潰す必要がある」と書いているのがその裏書き）、**Windows で
listen が実際に音を拾ったという観測はリポジトリのどこにも存在しない**。

本 probe はその AC を人手なしで機械化する。LLM を 1 ターンも呼ばないので費用は 0。

## 決定論的な音声をどう用意するか

リポジトリに音声ファイルを置かない。Windows 内蔵の SAPI（``System.Speech``）で日本語音声を
16kHz / mono / 16bit PCM の WAV へ**その場で合成する**。ja-JP 音声（Microsoft Haruka 等）は
日本語 Windows に標準で入っており、同じ台本からは毎回同じ音が出る。音声を commit しないので
容量もプライバシーも問題にならない。

## 何を測るか

| stage | 測るもの | 対応する AC |
|---|---|---|
| ``fixture`` | SAPI で日本語 WAV を合成できるか | - |
| ``whisper-cli`` | 合成音声をファイル転写できるか（音声取得から独立して STT だけを見る） | - |
| ``systap`` | WAV を既定の再生デバイスへ流し、WASAPI loopback が転写できるか | **AC-3** |
| ``listen_e2e`` | listen --json を 1 周させ spine イベント到達と graceful stop を assert | G1 の受入条件 |
| ``cp932_paths`` | desktop 向け JSON が UTF-8 バイトで出るか / console が CP932 外グリフで落ちないか | **#1996 AC-5** |
| ``orphan`` | 停止後に子プロセスと temp WAV が残らないか | **AC-5**（#1478） |

マイク経路（``[onsite]``、**AC-4**）は物理入力が要るため本 probe では機械化できない。
仮想オーディオデバイス無しに合成入力をマイクへ流す手段が無いので、**人手のままだと正直に
報告する**（ここを「たぶん動く」で埋めない）。

## 実装方針

判定も転写も**製品のコード経路をそのまま呼ぶ**（``services.whisper.transcribe_file`` /
``services.systap.stream``）。probe 側に転写や可用性判定を書き直すと、「probe は通るのに
listen は落ちる」というすれ違いが起きる。``doctor env`` と同じ原則。

## 使い方

    uv run python scripts/win_probe.py                                   # 人間向け・全 stage
    uv run python scripts/win_probe.py --json                            # 機械可読・全 stage
    uv run python scripts/win_probe.py --stage cp932_paths                # 単一 stage だけ実行（#2010）
    uv run python scripts/win_probe.py --stage fixture --stage orphans    # 複数指定（繰り返し）

``--stage`` は繰り返し指定で複数選択できる（未指定なら従来どおり全 stage）。未知の stage 名は
argparse の ``choices`` が拒否する。``whisper_cli`` / ``systap_loopback`` は ``fixture`` が
合成した wav に依存するため、``fixture`` を伴わずにどちらかを選ぶと **fail-fast**（前提不足を
明示するメッセージで即エラー、非 0 終了）にする。前提を黙って追加実行する（auto-include）方式は
「指定した stage だけを見たい」という利用意図（#2010 の動機である誤起動防止）に反するため採らない。

"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doggies.paths import SESSIONS_DIR

# 合成する台本。会議らしい日本語で、固有名詞を避けて転写のブレを小さくする。
FIXTURE_SCRIPT = (
    "本日の議題は、新規事業の市場参入戦略についてです。"
    "まず現状の課題を整理します。"
    "次に、想定される競合の動きを確認します。"
    "最後に、来週までの宿題を決めましょう。"
)

# 転写結果がこの何割かを含んでいれば「音が通った」と見なすためのキーワード。
# 完全一致は求めない（STT は表記ゆれを出すし、loopback は再生音を録るので劣化する）。
FIXTURE_KEYWORDS = ("議題", "新規事業", "課題", "競合", "来週")

_SAPI_SCRIPT = r"""
param([string]$OutPath, [string]$Text)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$ja = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'ja*' } | Select-Object -First 1
if (-not $ja) { Write-Error 'no ja-JP voice installed'; exit 2 }
$s.SelectVoice($ja.VoiceInfo.Name)
$s.Rate = -1
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($OutPath, $fmt)
$s.Speak($Text)
$s.SetOutputToNull()
$s.Dispose()
Write-Output $ja.VoiceInfo.Name
"""

_PLAY_SCRIPT = r"""
param([string]$WavPath)
$p = New-Object System.Media.SoundPlayer $WavPath
$p.PlaySync()
"""


def _hit_ratio(text: str) -> float:
    """台本のキーワードをどれだけ拾えたか（0.0〜1.0）。"""
    if not text:
        return 0.0
    return sum(1 for k in FIXTURE_KEYWORDS if k in text) / len(FIXTURE_KEYWORDS)


def _powershell(script: str, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """PowerShell スクリプトを実行する。

    ``encoding`` を明示する。``text=True`` だけだと Windows は locale（ja-JP なら cp932）で
    デコードし、UTF-8 を出す子では reader thread の例外が握り潰されて出力が ``None`` になる
    （#1908）。probe がそれを踏むと「測ったつもりで何も測れていない」状態になる。
    """
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8-sig") as f:
        f.write(script)
        script_path = f.name
    try:
        return subprocess.run(  # noqa: S603
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    finally:
        Path(script_path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------


def stage_fixture(wav: Path) -> dict[str, Any]:
    """SAPI で日本語 WAV を合成する（16kHz / mono / 16bit PCM）。"""
    if sys.platform != "win32":
        return {"ok": False, "skipped": "win32 以外では SAPI を使えない"}
    started = time.monotonic()
    proc = _powershell(_SAPI_SCRIPT, str(wav), FIXTURE_SCRIPT)
    if proc.returncode != 0 or not wav.is_file():
        return {"ok": False, "error": (proc.stderr or proc.stdout or "").strip()[:400]}
    raw = wav.read_bytes()
    # WAV ヘッダを直接読む。whisper.cpp は 16kHz mono を要求するので、ここが違うと
    # 後段の失敗が「モデルが悪い」ように見えてしまう。
    header = {
        "channels": int.from_bytes(raw[22:24], "little"),
        "sample_rate": int.from_bytes(raw[24:28], "little"),
        "bits": int.from_bytes(raw[34:36], "little"),
    }
    return {
        "ok": header == {"channels": 1, "sample_rate": 16000, "bits": 16},
        "voice": proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else None,
        "path": str(wav),
        "bytes": len(raw),
        "seconds": round((len(raw) - 44) / (16000 * 2), 2),
        "header": header,
        "elapsed_s": round(time.monotonic() - started, 2),
    }


async def stage_whisper_cli(wav: Path, language: str) -> dict[str, Any]:
    """合成音声をファイル転写する（音声取得から独立して STT だけを見る）。

    製品の ``services.whisper.transcribe_file`` をそのまま呼ぶ。
    """
    from doggies.domain.shepherd.ports import AudioSourceUnavailable
    from doggies.services.whisper import transcribe_file

    started = time.monotonic()
    try:
        text = await transcribe_file(wav, language=language)
    except AudioSourceUnavailable as exc:
        return {"ok": False, "unavailable": str(exc)}
    ratio = _hit_ratio(text or "")
    return {
        "ok": ratio >= 0.6,
        "text": text,
        "keyword_hit_ratio": round(ratio, 2),
        "elapsed_s": round(time.monotonic() - started, 2),
    }


async def stage_systap_loopback(wav: Path, language: str, *, settle_s: float = 3.0) -> dict[str, Any]:
    """WAV を既定の再生デバイスへ流し、WASAPI loopback 経由で転写できるかを見る（AC-3）。

    製品の ``services.systap.stream`` をそのまま使う。``[systap:ready]`` を待ってから再生を
    始めるのは、起動前に鳴らした分を取りこぼして「音が来ない」と誤判定しないため。
    """
    from doggies.services import systap

    if not systap.is_available():
        return {"ok": False, "unavailable": systap.unavailable_hint(), "path": str(systap.binary_path())}

    queue: asyncio.Queue[str] = asyncio.Queue()
    ready = asyncio.Event()
    started = time.monotonic()
    lines: list[str] = []

    task = asyncio.create_task(systap.stream(queue, ready_event=ready, source="system", language=language))
    try:
        try:
            await asyncio.wait_for(ready.wait(), timeout=90)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "[systap:ready] が 90s 以内に来なかった"}

        play = asyncio.create_task(asyncio.to_thread(_powershell, _PLAY_SCRIPT, str(wav)))
        await play
        # 再生が終わってもチャンク境界の分がまだ転写中なので、少し待って拾い切る。
        deadline = time.monotonic() + settle_s + 30
        while time.monotonic() < deadline:
            try:
                lines.append(await asyncio.wait_for(queue.get(), timeout=settle_s))
            except asyncio.TimeoutError:
                if lines:
                    break
    finally:
        # CancelledError は BaseException 派生なので Exception では捕まらない。両方畳む。
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task

    text = " ".join(lines)
    ratio = _hit_ratio(text)
    return {
        "ok": ratio >= 0.4,  # loopback は再生 → 集音を経るのでファイル転写より緩くする
        "lines": lines,
        "keyword_hit_ratio": round(ratio, 2),
        "elapsed_s": round(time.monotonic() - started, 2),
    }


def stage_orphans(*, grace_s: float = 15.0) -> dict[str, Any]:
    """停止後に子プロセスが残っていないか（AC-5）。

    ``tasklist`` を使うのは、この probe が psutil を要求しないため（配布 sidecar にも無い）。

    **即時ゼロは要求しない**: systap を TerminateProcess で落とすと chunk 処理中の
    ``whisper-cli.exe`` が孤児になるが、単発 chunk 処理のため数秒で自然終了する — これは
    #1478 意思決定 #4 が受容した契約である（実測: 停止直後は残っており、数秒後に消える）。
    契約どおり ``grace_s`` の猶予内に消えれば OK、残り続けたら NG（本物のリーク）とする。
    """
    if sys.platform != "win32":
        return {"skipped": "win32 以外"}
    names = ("whisper-cli.exe", "whisper-stream.exe", "doggies-systap.exe")
    deadline = time.monotonic() + grace_s
    leftover: list[str] = []
    while True:
        proc = subprocess.run(  # noqa: S603
            ["tasklist", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        out = proc.stdout or ""
        leftover = [n for n in names if n.lower() in out.lower()]
        if not leftover or time.monotonic() >= deadline:
            break
        time.sleep(1.0)
    return {"ok": not leftover, "leftover": leftover, "grace_s": grace_s}


# ---------------------------------------------------------------------------
# listen E2E（wire assert）
# ---------------------------------------------------------------------------

# listen --json を実際に 1 周させ、#1909 ② の spine イベントを wire で assert する。
# **今日この stage は G1 で構造化された NG になる**（enforcement が launch 未実装）。
# tool-gate に launch が実装された瞬間、コードを変えずにこの stage が緑へ反転する —
# つまり G1 の受入条件を修理より先にここへ置いてある。
#
# $0 で走る理由: 緑判定は「spine_started(chat) と spine_started(pre_meeting) が
# 観測され、stop で graceful に終わる」ことだけで、LLM turn の**成功**は要求しない
# （認証 env が無ければ pre-meeting turn は失敗するが、SpineStarted は turn より前に
# emit されるので構造の assert には十分）。議事録の実生成（minutes_written）までの
# full acceptance は G6（systap）と認証を揃えた上の別 stage とする。

_LISTEN_SPINE_TIMEOUT_S = 120  # 初回は worker 起動 + skills install があるので余裕を取る
_LISTEN_EXIT_TIMEOUT_S = 90


def _doggies_argv(*args: str) -> list[str]:
    """probe と同じ venv の doggies CLI を起動する argv（console script のパス差異に依存しない）。"""
    return [sys.executable, "-c", "from doggies.cli import cli; cli()", *args]


def _clean_child_env() -> dict[str, str]:
    """検証ハーネス由来の encoding 上書きを外した env。

    Claude Code 等のエージェントは ``PYTHONIOENCODING=utf-8`` を注入するため、そのまま
    子へ渡すと G3（wire が locale encoding で出る）が観測から消える（2026-08-31 実測）。
    利用者の実環境と同じ条件で listen を走らせるのが本 stage の意味なので、必ず剥がす。

    """
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    return env


def _decode_wire_line(raw: bytes) -> tuple[str, str]:
    """wire の 1 行を (text, encoding) で返す。UTF-8 厳密 → cp932 fallback。

    G3 が未修理の間、日本語を含む行（エラー文言等）は cp932 バイトで来る。fallback で
    読めた事実自体が G3 の観測値なので、どちらで読めたかを呼び出し側へ返す。
    """
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp932", errors="replace"), "cp932"


def _make_probe_project(workdir: Path) -> Path:
    """listen を向ける最小のプロジェクトフォルダ（0_KeyContext 付き）を作る。"""
    project = workdir / "probe-project"
    charter = project / "0_KeyContext"
    charter.mkdir(parents=True, exist_ok=True)
    (charter / "charter.md").write_text(
        "# probe\n\n検証用の最小プロジェクト。win_probe の listen E2E stage が使う。\n",
        encoding="utf-8",
    )
    return project


@dataclass
class _WireObservation:
    """listen --json の出力から拾った観測値。"""

    spines_started: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    session_ts: str | None = None
    launch_failure: dict[str, Any] | None = None
    encodings: set[str] = field(default_factory=set)

    @property
    def both_spines(self) -> bool:
        # 会議中の助言（in_meeting spine）は #3185 で無くなった。worker はチャットの入口がある起動でだけ立ち、
        # chat spine の冒頭で pre-meeting を 1 回回す。
        return "chat" in self.spines_started and "pre_meeting" in self.spines_started


async def _watch_wire(stdout: asyncio.StreamReader, deadline: float) -> _WireObservation:
    """wire を読み、緑条件成立・G1 失敗・EOF・timeout のいずれかまで観測を続ける。"""
    obs = _WireObservation()
    while time.monotonic() < deadline:
        try:
            raw = await asyncio.wait_for(stdout.readline(), timeout=max(0.1, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if not raw:
            break  # EOF = プロセス終了
        text, enc = _decode_wire_line(raw)
        obs.encodings.add(enc)
        try:
            record = json.loads(text)
        except json.JSONDecodeError:
            continue  # wire 契約外の行は無視
        event = record.get("event")
        payload = record.get("payload", {})
        obs.events.append(str(event))
        if event == "listen_started":
            obs.session_ts = payload.get("session_ts")
        elif event == "spine_started":
            obs.spines_started.append(str(payload.get("spine")))
        elif event == "spine_failed" and payload.get("stage") == "worker_launch":
            # ③ が構造化した G1 の失敗。ここに enforcement と追跡先が載っている。
            obs.launch_failure = payload
            break
        if obs.both_spines:
            break
    return obs


async def _request_graceful_stop(project: Path, session_ts: str) -> None:
    """graceful stop を要求する（Windows は signal でなく sentinel、#1699）。"""
    stop_proc = await asyncio.create_subprocess_exec(
        *_doggies_argv("shepherd", "stop", "--session-ts", session_ts, "--", str(project)),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=_clean_child_env(),
    )
    await stop_proc.wait()


async def _stop_and_await_exit(proc: "asyncio.subprocess.Process", project: Path, session_ts: str | None) -> bool:
    """graceful stop を要求し、子プロセスの終了を待つ（真偽で graceful_exit を返す）。

    launch 成功時の通常フロー（#1909 G1 の緑判定）と、launch 失敗（degrade）後の
    後始末（#2024）の双方から呼ばれる共通処理。``session_ts`` が無ければ stop 要求はせず
    自然終了だけを待つ（listen_started を観測できなかった防御的分岐。通常は起こらない）。
    """
    if session_ts:
        await _request_graceful_stop(project, session_ts)
    try:
        await asyncio.wait_for(proc.wait(), timeout=_LISTEN_EXIT_TIMEOUT_S)
        return True
    except asyncio.TimeoutError:
        return False


async def _finish_after_launch_failure(
    proc: "asyncio.subprocess.Process", project: Path, obs: "_WireObservation"
) -> dict[str, Any]:
    """degrade（worker launch 失敗）検知後の後始末（#2024）。

    #1453 は「launch 失敗は録音（deliverable spine）を巻き込まず degrade する」契約だが、
    旧実装はそれを見届けずに即 return していた。ここで graceful stop を要求し、
    ``transcript.txt``（録音が実際に継続していた証跡）の生成を確認する。injection の
    有無を問わず常に行う（実機で自然発生した degrade でも同じ保証を持たせるため）。
    """
    failure = obs.launch_failure or {}
    result: dict[str, Any] = {
        "ok": False,
        "blocked": failure.get("tracking", "G1"),
        "enforcement": failure.get("enforcement"),
        "error": failure.get("error"),
        # #1453 以降、launch 失敗は録音を巻き込まず degrade する。G1（launch 未実装）が
        # 残っている事実と、セッションが生き残った事実を別々に読めるようにする。
        "degraded": bool(failure.get("degraded")),
    }
    result["graceful_exit"] = await _stop_and_await_exit(proc, project, obs.session_ts)
    result["transcript_exists"] = (
        (project / SESSIONS_DIR / obs.session_ts / "transcript.txt").is_file() if obs.session_ts else False
    )
    return result


async def stage_listen_e2e(workdir: Path) -> dict[str, Any]:
    """`listen --json` を起動し、spine イベントの到達と graceful stop を assert する。"""
    project = _make_probe_project(workdir)
    proc = await asyncio.create_subprocess_exec(
        # チャットの入口（--backyard-chat）が無いと worker を起動しない（#3185）。desktop と同じ起動にする。
        *_doggies_argv("shepherd", "listen", "--json", "--backyard-chat", "--", str(project)),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_clean_child_env(),
        cwd=str(project),
    )
    stdout = proc.stdout
    assert stdout is not None
    started = time.monotonic()
    try:
        obs = await _watch_wire(stdout, started + _LISTEN_SPINE_TIMEOUT_S)
        result: dict[str, Any] = {
            "session_ts": obs.session_ts,
            "spines_started": obs.spines_started,
            "wire_encodings_observed": sorted(obs.encodings),
            "elapsed_s": round(time.monotonic() - started, 2),
        }
        if obs.launch_failure is not None:
            result.update(await _finish_after_launch_failure(proc, project, obs))
            return result
        if not obs.both_spines:
            result["ok"] = False
            result["error"] = f"spine_started が {_LISTEN_SPINE_TIMEOUT_S}s 以内に揃わなかった"
            return result
        result["graceful_exit"] = await _stop_and_await_exit(proc, project, obs.session_ts)
        result["ok"] = bool(result["graceful_exit"])
        if not result["ok"]:
            result["error"] = f"stop 後 {_LISTEN_EXIT_TIMEOUT_S}s 以内に終了しなかった"
        return result
    finally:
        if proc.returncode is None:
            proc.terminate()
            with suppress(asyncio.TimeoutError, ProcessLookupError):
                await asyncio.wait_for(proc.wait(), timeout=10)


# ---------------------------------------------------------------------------
# cp932 encoding paths（#1996）
# ---------------------------------------------------------------------------

# ja-JP Windows（ACP=932）でだけ壊れる 2 系統を、``PYTHONIOENCODING`` を剥いだ子 env で測る
# （harness が注入する ``utf-8`` はバグを隠す。``_clean_child_env`` の注記と同じ理由）:
#
# - **mode b**: desktop が読む JSON が cp932 バイトで出る（「フォルダを読み込めませんでした:
#   invalid utf-8」）。子の stdout を **バイトのまま** 受け取り、UTF-8 で厳密デコードする —
#   desktop の ``LineBuffer`` がやることと同じ
# - **mode a**: 人間向け console が CP932 外グリフ（``▶`` 等）で ``UnicodeEncodeError`` を
#   出してプロセスごと死ぬ。入口 seam を当てた状態で実際に描かせ、非 0 終了しないことを見る
#
# LLM は 1 ターンも呼ばない（list-tree / list-recordings は読み取りのみ、console は描画のみ）。

_CONSOLE_PROBE_SCRIPT = """
import sys

from doggies.commands.console_encoding import harden_console_streams
from doggies.commands.shepherd import post_meeting
from doggies.domain.shepherd import events as ev

harden_console_streams()  # doggies.cli.cli（click group callback）と同じ seam
renderers = post_meeting._POST_MEETING_RENDERERS
renderers[ev.PostMeetingStepStarted](ev.PostMeetingStepStarted(step="minutes"))
renderers[ev.PostMeetingStepStarted](ev.PostMeetingStepStarted(step="slack"))
renderers[ev.PostMeetingFailed](ev.PostMeetingFailed(error="probe"))
sys.stdout.flush()
sys.stderr.flush()
"""


def _make_cp932_project(workdir: Path) -> Path:
    """日本語のフォルダ名と transcript を持つプロジェクト（cp932 でも encode できてしまう素材）。"""
    project = workdir / "cp932-project"
    (project / "0_KeyContext").mkdir(parents=True, exist_ok=True)
    (project / "3_Work" / "20260907_0930_原価分析").mkdir(parents=True, exist_ok=True)
    session = project / ".doggies" / "sessions" / "20260907-093000"
    session.mkdir(parents=True, exist_ok=True)
    (session / "transcript.txt").write_text("[onsite] 議論しました。\n", encoding="utf-8")
    return project


def _strict_utf8(raw: bytes, stream: str) -> str | None:
    """``raw`` が strict UTF-8 で読めなければエラー文言を返す（読めれば ``None``）。

    desktop の ``tauri-plugin-shell`` は **stdout と stderr の両方**を strict UTF-8 で
    decode するため、片方だけ検査しても転送契約を保証できない（#2026。実機では
    ``shepherd lead`` が stdout、``regenerate-minutes`` が stderr で別々に落ちた）。
    """
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        # まさに desktop 側の "invalid utf-8 sequence of 1 bytes from index N"。
        return f"{stream}: {exc}"
    return None


def _probe_utf8_wire(argv: list[str], event: str) -> dict[str, Any]:
    """子の stdout / stderr を**バイトで**受け取り、UTF-8 として厳密に読めるかを見る（desktop と同じ判定）。"""
    proc = subprocess.run(argv, capture_output=True, env=_clean_child_env(), timeout=120, check=False)  # noqa: S603
    result: dict[str, Any] = {
        "returncode": proc.returncode,
        "stdout_bytes": len(proc.stdout),
        "stderr_bytes": len(proc.stderr),
    }
    if proc.returncode != 0:
        result["ok"] = False
        result["error"] = proc.stderr.decode("utf-8", errors="replace").strip()[:400]
        return result
    # stderr も検査する（#2026）。exit 0 でも stderr が cp932 なら desktop は失敗する。
    if stderr_error := _strict_utf8(proc.stderr, "stderr"):
        result["ok"] = False
        result["error"] = stderr_error
        return result
    try:
        text = proc.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        result["ok"] = False
        result["error"] = f"stdout: {exc}"
        return result
    try:
        envelope = json.loads(text.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        result["ok"] = False
        result["error"] = f"envelope を読めない: {exc}"
        return result
    result["event"] = envelope.get("event")
    result["ok"] = envelope.get("event") == event
    return result


def stage_cp932_paths(workdir: Path) -> dict[str, Any]:
    """desktop 向け JSON と人間向け console を cp932 の子 env で測る（#1996 AC-5）。"""
    if sys.platform != "win32":
        return {"skipped": "win32 以外では stdout が cp932 にならない"}
    project = _make_cp932_project(workdir)
    checks = {
        "list_tree": _probe_utf8_wire(_doggies_argv("list-tree", "--json", "--", str(project)), "tree_listed"),
        "recordings": _probe_utf8_wire(
            _doggies_argv("shepherd", "list-recordings", "--json", "--", str(project)), "recordings_listed"
        ),
    }
    console = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _CONSOLE_PROBE_SCRIPT],
        capture_output=True,
        env=_clean_child_env(),
        timeout=120,
        check=False,
    )
    if console.returncode:
        console_error = console.stderr.decode("utf-8", errors="replace").strip()[-400:]
    else:
        # exit code だけでは足りない（#2026）。人間向け出力の日本語が cp932 バイトで出ると、
        # プロセスは落ちないのに desktop の decode が失敗する。両 stream をバイトで検査する。
        console_error = _strict_utf8(console.stdout, "stdout") or _strict_utf8(console.stderr, "stderr")
    checks["post_meeting_console"] = {
        "returncode": console.returncode,
        "stdout_bytes": len(console.stdout),
        "stderr_bytes": len(console.stderr),
        "ok": console.returncode == 0 and console_error is None,
        "error": console_error,
    }
    failed = [name for name, check in checks.items() if not check.get("ok")]
    return {**checks, "ok": not failed, "error": f"NG: {', '.join(failed)}" if failed else None}


# ---------------------------------------------------------------------------
# entrypoint
# ---------------------------------------------------------------------------

# stage 一覧の正本（実行順）。argparse の ``choices`` と ``_render`` の表示順の両方がこれを見る。
ALL_STAGES = ("fixture", "whisper_cli", "systap_loopback", "listen_e2e", "cp932_paths", "orphans", "mic")

# ``fixture`` が合成する wav に依存する stage（#2010）。他の stage は依存を持たないので、
# 現状は単一の前提（fixture）を共有する集合で足りる。増えたら dict[str, frozenset] へ拡張する。
_NEEDS_FIXTURE = frozenset({"whisper_cli", "systap_loopback"})


def _missing_deps(selected: set[str]) -> frozenset[str]:
    """selected の中で ``fixture`` を要求するのに fixture 自体が選ばれていない stage を返す。"""
    if "fixture" in selected:
        return frozenset()
    return _NEEDS_FIXTURE & selected


async def run(language: str, keep: bool, stages: set[str] | None = None) -> dict[str, Any]:
    """`stages` が None なら従来どおり全 stage（フラグ無し実行の挙動を保つ）。"""
    selected = set(ALL_STAGES) if stages is None else stages
    workdir = Path(tempfile.mkdtemp(prefix="doggies-win-probe-"))
    wav = workdir / "fixture_ja.wav"
    report: dict[str, Any] = {"language": language, "workdir": str(workdir)}
    try:
        if "fixture" in selected:
            report["fixture"] = stage_fixture(wav)
        fixture_ok = report.get("fixture", {}).get("ok")
        if "whisper_cli" in selected and fixture_ok:
            report["whisper_cli"] = await stage_whisper_cli(wav, language)
        if "systap_loopback" in selected and fixture_ok:
            report["systap_loopback"] = await stage_systap_loopback(wav, language)
        if "listen_e2e" in selected:
            report["listen_e2e"] = await stage_listen_e2e(workdir)
        if "cp932_paths" in selected:
            report["cp932_paths"] = stage_cp932_paths(workdir)
        if "orphans" in selected:
            report["orphans"] = stage_orphans()
        if "mic" in selected:
            # AC-4（マイク = [onsite]）は物理入力が要る。埋めずに未検証と明示する。
            report["mic"] = {"ok": None, "manual": "AC-4（マイク経路）は合成入力を流せないため人手検証が要る"}
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
    return report


def _render(report: dict[str, Any], selected: set[str]) -> None:
    def mark(v: Any) -> str:
        return {True: "OK", False: "NG", None: "--"}.get(v, "??")

    print(f"language: {report['language']}")
    for name in ALL_STAGES:
        section = report.get(name)
        if section is None:
            # 「選択外（--stage で外された）」と「前段の失敗で未実行」を区別する。
            reason = "未選択（--stage で除外）" if name not in selected else "前段が失敗したため未実行"
            print(f"  {name:16s} --  ({reason})")
            continue
        detail = (
            section.get("unavailable")
            or section.get("error")
            or section.get("skipped")
            or section.get("manual")
            or section.get("text")
            or ""
        )
        print(f"  {name:16s} {mark(section.get('ok')):3s} {str(detail)[:110]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="機械可読な JSON を出す")
    parser.add_argument("--lang", default="ja", help="転写言語（既定: ja）")
    parser.add_argument("--keep", action="store_true", help="生成した WAV を消さずに残す")
    parser.add_argument(
        "--stage",
        action="append",
        choices=ALL_STAGES,
        dest="stages",
        default=None,
        help="実行する stage を指定する（繰り返し指定で複数選択可。既定は全 stage）",
    )
    args = parser.parse_args()

    selected = set(ALL_STAGES) if args.stages is None else set(args.stages)
    missing = _missing_deps(selected)
    if missing:
        names = ", ".join(sorted(missing))
        parser.error(f"--stage の組み合わせが前提を満たさない: {names} には fixture も必要")

    report = asyncio.run(run(args.lang, args.keep, stages=selected))
    if args.json:
        # console の encoding に関わらず JSON は UTF-8 で出す（#1908 と同じ理由）。
        sys.stdout.buffer.write((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    else:
        _render(report, selected)

    checked = [s.get("ok") for s in report.values() if isinstance(s, dict) and s.get("ok") is not None]
    return 0 if checked and all(checked) else 1


if __name__ == "__main__":
    sys.exit(main())
