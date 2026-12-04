"""Shepherd ドメインが要求する外部依存の port 定義。

`typing.Protocol` で structural に定義する。アダプタ（CLI / server）が
具体実装を注入する。domain/shepherd/ は具体実装を知らない。

## 音声パイプラインの 4 Strategy

    MeetingJoiner  ×  AudioCapture  →  (bytes)  →  STTEngine  →  (str)  →  AudioSource
    (--join)          (音源)                        (--stt)               domain が消費

MeetingJoiner は音声を知らない。AudioCapture は会議参加を知らない。完全に直交する。

## ShepherdRuntime: 実行コンテキストの集約

domain の session コードが直接消費する最終インターフェース。
内部の Strategy 組み合わせを完全に隠蔽し、accessor のみを公開する。

    adapter 層が  MeetingJoiner × AudioCapture × STTEngine × LLM × Transcript
                  を組み合わせて ShepherdRuntime を構築し、domain に注入する。
    domain 層は   ShepherdRuntime を通じてのみ外部と対話する。

## 人間向けサーフェスへの配信は domain の責務ではない

告知・議事録を Slack / Meeting Chat へ「どう見せ・いつ投稿するか」は consumer 側 driver
（``commands/shepherd/broadcast.py``）が ``services/slack`` の汎用 ``EgressChannel`` を介して担う。
domain は provider 中立な ``ShepherdEvent`` を発火するだけで、Slack も Block Kit も知らない
（#624 の provider 非依存 Channel の設計哲学を shepherd に展開）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Literal, Protocol

from doggies.domain.common.ports import TurnResult

# 会議参加の失敗理由。joiner が分類し、session が「retry するか即終了するか」を
# reason 駆動で決める (#651)。``lobby_waiting`` は「ホストの許可待ち」で終端では
# ない（admit されれば joined に遷移しうる）。それ以外は終端で retry しない。
# 実 DOM でのセレクタは join_lifecycle.py の marker 表に実装する (#664)。
JoinFailureReason = Literal[
    "lobby_waiting",
    "declined",
    "removed",
    "ended",
    "anti_bot",
    "meeting_not_found",  # ID / passcode 不一致で該当会議なし (#664/#876)
    "requires_signin",  # Zoom: ホストがサインイン必須設定 (#664)
    "join_button_disabled",  # Teams: prejoin の参加ボタンが disabled のまま enable されない (#1965)
    # STT engine の死。join 非固有で、join click の前後どちらでも起こる (#2241)。
    # 「click を通過した」を意味しない ``phase`` と混ぜないための独立値。
    "stt_engine_died",
    "unknown",
]

# 失敗が join click の前後どちらで起きたか (#689)。retry 規律を分ける唯一の軸。
# ``pre_click`` は click 前の transient 失敗（goto 失敗 / prejoin マーカー不在）で
# 冪等＝``_join_page`` を再実行してよい。``post_click`` は既に「参加」を click 済みの
# 非冪等失敗で、再実行すると 2 匹目が入室しうる（#688 ②）ため retry してはならない。
JoinPhase = Literal["pre_click", "post_click"]


class JoinFailed(Exception):
    """会議参加が失敗したことを reason + phase 付きで伝える (#651, #689)。

    joiner が送出し、AudioSource を介して session まで伝播する。session は
    ``reason`` を見て terminal なら retry せず即終了、非 terminal なら待機/retry する。

    ``phase`` は失敗が join click の前後どちらで起きたかを示す (#689)。
    ``post_click`` の失敗は**非冪等**（joiner が既に「参加」を click 済み）で、
    ``_join_page`` を再実行すると 2 匹目が入室しうるため retry してはならない。
    ``pre_click``（既定）は冪等で従来通り retry してよい。
    """

    def __init__(
        self,
        reason: JoinFailureReason,
        detail: str = "",
        *,
        phase: JoinPhase = "pre_click",
    ) -> None:
        self.reason: JoinFailureReason = reason
        self.detail = detail
        self.phase: JoinPhase = phase
        super().__init__(f"join failed: {reason}" + (f" ({detail})" if detail else ""))


class AudioSourceUnavailable(Exception):
    """音源が利用不能（STT バイナリ / モデル等の依存欠落）を source-neutral に伝える (#799, #898)。

    adapter（whisper 等の音源実装）が「原因＋取得導線」を組み立てた**実行可能メッセージ**を
    ``message`` に載せて送出し、session はこれを不透明に運んで ``AudioSourceFailed.error`` に
    そのまま載せる。``JoinFailed`` と同じ port-as-typed-exception 構図。domain は ``message`` の
    中身（``brew install whisper-cpp`` / ggml パス / ``doggies deps ensure --stt-models`` 等の whisper 固有
    導線）を解釈しない。依存欠落は本質的に terminal なので retry してはならない。
    """

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class SttEngineDied(Exception):
    """STT engine（音声→テキスト変換の consumer）が異常終了したことを型で標す (#1097)。

    engine の死は browser/join（capture）とは独立した障害。``AudioPipeline`` が engine
    由来の例外だけをこの型に包み、``_classify_capture_failure`` が capture/join 由来の
    bare 例外（phase 不明で retry 可）と区別して **non-retryable** に分類できるようにする。
    ``JoinFailed`` / ``AudioSourceUnavailable`` と同じ port-as-typed-exception 構図。

    入室（join click）成功後に起きる STT 死を join click を再発行する retry (#689) に
    載せると 2 匹目が入室するため、これを型で断ち切るのが目的。``cause`` に元例外
    （``ConnectionResetError`` 等）を保持し、同期ログだけで死因層を辿れるようにする。

    ``stderr_summary`` は engine の stderr 末尾から取れた具体的な死因（例:
    ``"No GeneralASR asset for language ja"``）。``cause`` だけでは
    "ConnectionResetError: Connection lost" のような汎用文言にしかならず、真因が
    summary.json まで届かない問題があった (#1267)。keyword-only・既定 ``None`` は
    stderr を持たない呼び出し元（既存呼び出し・他 engine）との後方互換のため。

    ``traceback_tail`` は元例外の traceback 末尾を 1 行に畳んだもの（#2240）。型名とメッセージ
    だけでは、``ValueError: bad value(s) in fds_to_keep`` のように「どの ``Popen`` 呼び出しが
    投げたのか」が 2 回の実機再現でも分からなかった。起動元のファイル名と行番号を ``detail``
    まで届け、1 回の再現で起動元を確定できるようにする。組み立てるのは traceback を持つ
    adapter 層で、domain は文字列を不透明に運ぶだけ。

    ``join_reached`` は「死んだ時点で会議参加が確定していたか」(#2241)。engine と capture
    （join）は同時に走り始めるため、engine は click 前にも死ぬ。domain は RunLog を読み返さず
    この bool を運ぶだけで「join 未着手の死」と「入室後の死」を分けて記録できる。値を立てるのは
    参加確定を観測できる ``AudioPipeline``（adapter 層）で、既定 ``False`` は観測点を持たない
    呼び出し元（テスト・他経路）との後方互換のため。
    """

    def __init__(
        self,
        cause: BaseException,
        *,
        stderr_summary: str | None = None,
        join_reached: bool = False,
        traceback_tail: str | None = None,
    ) -> None:
        self.cause = cause
        self.stderr_summary = stderr_summary
        self.join_reached = join_reached
        self.traceback_tail = traceback_tail
        message = f"STT engine died: {type(cause).__name__}: {cause}"
        if stderr_summary:
            message += f" (stderr: {stderr_summary})"
        if traceback_tail:
            message += f" (traceback: {traceback_tail})"
        super().__init__(message)


class MeetingJoiner(Protocol):
    """会議参加の戦略。ブラウザを操作して参加し、stop まで維持する。

    音声キャプチャには一切関知しない。AudioCapture / STTEngine と完全に直交する。

    ``on_joined`` は参加が確定した瞬間（toolbar 検出等）に呼ぶ。session の liveness
    ゲートはこの確定をもって「生存」と判定する。参加に失敗した場合は ``JoinFailed``
    を送出する (#651)。
    """

    async def join(
        self,
        stop: asyncio.Event,
        on_joined: Callable[[], None] | None = None,
    ) -> None: ...


class AudioCapture(Protocol):
    """生音声バイト列のストリーミングソース。STTEngine と組み合わせて AudioSource を構成する。

    フォーマット: Float32 LE, 48 kHz, mono（FasterWhisperEngine が直接消費する形式）。
    stop が set されるか内部音源が終了したら return する。
    ready_event は最初の音声チャンクが流れ始めたときに set する。
    """

    async def stream(
        self,
        queue: asyncio.Queue[bytes],
        stop: asyncio.Event,
        ready_event: asyncio.Event | None = None,
    ) -> None: ...


class STTEngine(Protocol):
    """音声バイト列 → テキスト変換エンジン。AudioCapture と組み合わせて AudioSource を構成する。

    audio から bytes を取り出し、転写結果を text に 1 行ずつ push する。
    audio に終端番兵 (b"") が入るか stop が set されたら return する。
    """

    async def transcribe(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None: ...


class AudioSource(Protocol):
    """音声→テキストのストリーミングソース。domain が直接消費する最終 port。

    ``stream`` は ``queue`` に 1 行ずつ push する。CLI アダプタ側で
    ``[onsite]`` / ``[remote]`` のプレフィクスを付けて同じキューに流し込む
    運用とする（shepherd ドメインが dual-mic 合成ルールを決める）。

    AudioCapture × STTEngine → AudioPipeline → AudioSource という合成で実装するか、
    モノリシックな subprocess（whisper-stream 等）で直接実装するかは adapter の選択。

    ``ready_event`` は「session が生存とみなしてよい」瞬間に set する。listen は
    ローカル STT のモデルロード完了、join は**会議参加の確定**（最初の音声チャンク
    ではない、#651）。``on_audio`` は音声チャンク到来ごとに呼ぶ activity pulse で、
    session の idle 自動退出タイマーのリセット源になる（join モードのみ消費）。引数は
    そのチャンクの最大振幅（Float32 の絶対値）で、「届いているが信号が無い」を idle とは
    別に観測するためのもの（#3104）。無信号でも pulse は立てる。
    """

    async def stream(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None: ...


class AgentGateway(Protocol):
    """shepherd ドメインが要求する LLM ゲートウェイ（provider 非依存）。

    具体実装（adapter）は shepherd 用プロンプト文字列を ``domain/shepherd/prompts.py``
    から読み、``services/llm`` の backend（Claude / Codex）経由で実行する。消費側は
    実装が Claude SDK を使うのか Codex SDK を使うのかを知らない。CLI と server で
    別実装を持つ想定。
    """

    async def pre_meeting(self) -> TurnResult: ...

    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult: ...

    async def chat(self, question: str) -> TurnResult:
        """バックヤードチャット（#1353）の自由文応答 turn。chat 専用の session で答える（#1347）。"""
        ...

    async def post_meeting_minutes(self, full_transcript: str) -> TurnResult: ...


class TranscriptStore(Protocol):
    """トランスクリプトの永続化先。

    CLI はファイル（`.doggies/sessions/YYYYMMDD-HHMMSS/transcript.txt`）、
    server は DB / オブジェクトストレージなどで実装する。
    """

    def append(self, line: str) -> None: ...

    def read_all(self) -> str: ...


class ShepherdRuntime(Protocol):
    """shepherd の実行コンテキスト。

    内部の Strategy（AudioSource / AgentGateway / TranscriptStore）の組み合わせを
    完全に隠蔽し、domain が必要とする accessor のみを公開する。Slack / Meeting Chat への
    配信は port に持たない（consumer 側 driver が ``EgressChannel`` 経由で担う; モジュール docstring 参照）。

    adapter 層（CLI / server）が具体実装を注入する。
    domain/shepherd/session.py はこのインターフェースのみを通じて外部と対話する。
    """

    # --- セッション情報 ---
    @property
    def project_name(self) -> str: ...
    @property
    def session_ts(self) -> str: ...
    @property
    def verbose(self) -> bool: ...
    @property
    def dual_mode(self) -> bool: ...
    @property
    def is_join(self) -> bool:
        """会議に bot 参加する join モードか（音声ソースが browser/WebRTC か）。

        ``True`` のとき ready は**会議参加の確定**（最初の音声チャンクではない、
        #651）を意味する。参加確定後は無音でもセッションを殺さず、idle 自動退出
        タイマー（``on_audio`` でリセット）が放置・空会議を graceful に畳む。
        """
        ...

    @property
    def agent(self) -> str: ...
    @property
    def backend_name(self) -> str: ...
    @property
    def language(self) -> str:
        """会議の言語（``--lang`` の ISO 639-1、#1943）。"""
        ...

    @property
    def abs_dir(self) -> Path: ...
    # --- 音声 ---
    async def stream_audio(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None: ...

    @property
    def has_system_audio(self) -> bool: ...

    async def stream_system_audio(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
    ) -> None: ...

    # --- LLM ---
    async def pre_meeting(self) -> TurnResult: ...
    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult: ...
    async def chat(self, question: str) -> TurnResult: ...
    async def post_meeting_minutes(self, full_transcript: str) -> TurnResult: ...
    # --- Transcript ---
    def append_transcript(self, line: str) -> None: ...
    def read_transcript(self) -> str: ...
