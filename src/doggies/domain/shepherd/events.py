"""Shepherd listen セッションから吐き出されるイベント型。

CLI アダプタは `ListenTUI` に、server アダプタは SSE/WS に振り分ける。
Union 型 `ShepherdEvent` を消費側は `match` で分岐する想定。

会議中の助言の event（``AdviceProduced`` / ``AdviceFailed``）は #3185 で無くなった。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Union

from doggies.domain.shepherd.types import PreMeetingResult
from doggies.domain.common.ports import TurnMetrics


# --- ライフサイクル ---------------------------------------------------------


@dataclass
class SessionStarted:
    project_name: str
    session_ts: str


@dataclass
class SessionEnded:
    reason: Literal["completed", "interrupted", "error"]


# --- Pre-meeting ------------------------------------------------------------


@dataclass
class PreMeetingLoaded:
    """Pre-meeting で読み込んだコンテキストを通知する。

    ``result.context`` が ``None`` の場合は ``schema/shepherd_pre_meeting.json``
    の validation に失敗した soft-fail を意味し、``result.invalid_response`` に
    raw 応答が入る。消費側 (TUI / Slack) はこれを見て fallback 表示に切り替える。
    """

    result: PreMeetingResult


@dataclass
class PreMeetingFailed:
    error: str


# --- 音声キャプチャ準備 -----------------------------------------------------
#
# 「音声ソース ready ゲート」を表す語彙。listen モードでは whisper / SpeechAnalyzer
# のローカル STT、join モードでは browser (WebRTC) からの音声フロー開始を待つ。
# whisper はもはや fallback の一実装でしかないため、語彙はソース中立にしている (#591)。


@dataclass
class AudioSourceLoading:
    pass


@dataclass
class AudioSourceReady:
    pass


@dataclass
class AudioSourceRetrying:
    """join モードで音声フロー開始待ちがタイムアウトし、再試行に入った (#591)。"""

    attempt: int


@dataclass
class AudioSourceFailed:
    error: str


@dataclass
class IdleExitWarning:
    """join モードで無音が ``_IDLE_WARN_S`` 続き、退出予告の閾値に達した (#785)。

    driver（broadcast）がこれを受けて meeting chat へ「あと ``remaining_s`` 秒で
    退出する」予告を投稿する。domain は投稿経路を知らない（#624）。さらに無音が
    ``_IDLE_AUTO_EXIT_S`` まで続けば ``AutoExitIdle`` に至る。
    """

    remaining_s: float


@dataclass
class AutoExitIdle:
    """join モードで参加確定後 ``idle_s`` 秒、音声チャンクが一切来ず（remote
    audio トラック不在 = 空会議/放置）、graceful に自動退出した (#651)。

    即死 (``AudioSourceFailed``) ではなく通常停止と同じ経路で会議退出 →
    post-meeting へ進む。
    """

    idle_s: float


@dataclass
class AutoExitMaxDuration:
    """join モードで会議時間が ``_MAX_MEETING_S`` を超え、音声有無に関わらず
    graceful に自動退出した (#785)。

    無音フレームが流れ続けて idle 退出しない会議でも上限で必ず畳むための
    ハードキャップ。退出経路は ``AutoExitIdle`` と同じ（stop → post-meeting）。
    """

    elapsed_s: float


@dataclass
class SystapStarting:
    pass


@dataclass
class SystapReady:
    pass


@dataclass
class SystapUnavailable:
    reason: str


# --- 実況 -------------------------------------------------------------------


@dataclass
class TranscriptLine:
    """音声→テキスト後の 1 行。既に ``[onsite]`` / ``[remote]`` プレフィクス済。"""

    text: str


@dataclass
class EchoSuppressed:
    """``[onsite]`` 行が直近の ``[remote]`` 行とテキスト類似のため落とされたことを通知する。

    会議室スピーカー出力 → マイクへの音響回り込みで onsite チャネルに remote 発話が
    紛れ込むのを session 段の echo gate で抑制した際の診断 event。``suppressed`` は
    落とした onsite 行（プレフィクス込み）、``matched_remote`` は echo 元と判定した
    直近の remote 行（同じくプレフィクス込み）。
    """

    suppressed: str
    matched_remote: str


# --- 推論 -------------------------------------------------------------------


@dataclass
class Thinking:
    pass


@dataclass
class ChatMessage:
    """バックヤードチャットへのユーザ質問の echo（#1353）。

    TUI / private Desktop wire 用の観測 event。broadcast（Slack / Teams in-meeting chat）・transcript・
    議事録へは流さない（私密性は consumer 側の非登録で担保する）。
    """

    text: str


@dataclass
class ChatReply:
    """バックヤードチャットへの応答（自由文）。``ChatMessage`` 同様 private Desktop wire / TUI 専用。"""

    text: str


# --- モデル -----------------------------------------------------------------


@dataclass
class ModelResolved:
    """turn を実際に処理したモデル名が判明した（#409）。

    stage frontmatter で選んだモデルを backend の実応答から観測した事象。

    domain は「解決した」ことだけを知らせ、それをどこにどう出すかは host 側 driver が決める。
    ``phase`` は ``"pre"`` / ``"in"``（post-meeting は会議終了後に別 backend で走るため対象外）。
    """

    phase: str
    model: str


# --- Post-meeting -----------------------------------------------------------


@dataclass
class PostMeetingStarted:
    pass


@dataclass
class PostMeetingStepStarted:
    """post-meeting の各成果物ステップ（minutes / pdf / slack）の開始を通知する (#567)。

    adapter が「> {step} 実行中…」の進捗 1 行を出すために使う（行頭マーカーは cp932 で
    encode できる ASCII に揃えてある。#1996）。
    """

    step: str


@dataclass
class PostMeetingStepFailed:
    """成果物ステップの **soft-fail** を通知する (#2042)。

    ``PostMeetingFailed`` は run を failed に確定させる hard failure（議事録が無い結末）なので、
    「議事録はできたが付随成果物だけ落ちた」を表せない。議事録の後段の成果物（``pdf`` の生成、
    ``slack`` への投稿。#2072）が落ちても他の成果物は完走させたいので、run の結末を反転させない
    失敗をこちらで運ぶ。

    RunLog へ直接書くのではなく event にするのは、console の ``[!]`` 行と wire
    （``post_meeting_step_failed``）の両方へ届けるため。wire を見ている desktop に
    失敗が伝わらないと「PDF ができない」「Slack に来ない」が無言の欠落になる（観測性の原則）。
    """

    step: str
    error: str


@dataclass
class PostMeetingCompleted:
    """議事録生成 turn の完了。``minutes_path`` は解決済みの議事録 ``.md``（特定不能なら None）。

    Slack へのアップロードは consumer 側 driver（``commands/shepherd/broadcast.py``）が
    この event を受けて行う。domain は「議事録ができた / その場所」を伝えるだけ。
    """

    text: str
    wall_ms: int
    metrics: TurnMetrics | None = None
    minutes_path: Path | None = None


@dataclass
class PostMeetingFailed:
    error: str


@dataclass
class PostMeetingCancelled:
    pass


# --- 汎用ログ ---------------------------------------------------------------


@dataclass
class Info:
    """一般的な進捗メッセージ（CLI ならステータス表示、server ならログ）。"""

    message: str


@dataclass
class Warning:
    message: str


@dataclass
class Error:
    message: str


# --- Bot 参加（--join） -------------------------------------------------------


@dataclass
class JoinProgress:
    """入室と収音を区別するための参加段階。"""

    phase: str
    message: str


@dataclass
class BotJoining:
    """ブラウザBot が会議への参加を開始した。"""

    url: str


@dataclass
class BotJoined:
    """ブラウザBot が会議への参加に成功した。"""

    provider: str  # "teams"


@dataclass
class BotJoinFailed:
    """ブラウザBot が会議への参加に失敗した。"""

    error: str


@dataclass
class AudioCaptureStarted:
    """音声キャプチャが開始した（最初のチャンク到着）。"""

    source: str  # "systap-native" / "systap-whisper" / "webrtc"


AudioInputState = Literal["active", "silent", "failed", "waiting"]

#: PC 音声の収音が録っている対象の種類（#45）。``process`` はすべてのアプリ、``device`` は再生先 1 台。
AudioCaptureMode = Literal["process", "device"]

#: 「信号あり」の閾値（Float32 の絶対値）。listen の onsite / remote と join の meeting で同じ規則（#3104）。
_SIGNAL_THRESHOLD = 0.002


def input_state_of(peak: float) -> AudioInputState:
    """フレーム（または窓）の最大振幅 ``peak`` から ``active`` / ``silent`` を決める。
    ``active`` は内容が正しく認識された証明ではなく、``silent`` は「届いたが信号が無い」。
    ``peak == 0.0`` はデジタル無音（全サンプルが 0）で、``silent`` の中でも区別して読む。"""
    return "active" if peak >= _SIGNAL_THRESHOLD else "silent"


# 音源名（event / wire / manifest の ``sources`` のキー）→ 利用者向けの名前。TUI・会議後の要約・Desktop で同じ語を使う。
AUDIO_SOURCE_LABELS = {"onsite": "マイク", "remote": "PC音声", "meeting": "会議音声", "join": "会議音声"}


def audio_source_label(source: str) -> str:
    return AUDIO_SOURCE_LABELS.get(source, source)


@dataclass
class AudioInputStatus:
    """原音のフレームで観測した入力状態。認識結果とは独立。

    ``peak`` はその観測が根拠にしたフレーム（または直近 1 秒の窓）の最大振幅（Float32 の絶対値、
    #3104）。``state`` が ``silent`` のとき、``0.0`` なら全サンプルが 0、正の値なら閾値未満の
    微小信号と読み分けられる。測っていない経路は ``None``。
    """

    source: str  # onsite / remote / meeting
    state: AudioInputState
    peak: float | None = None


@dataclass
class AudioDeviceSelected:
    """取得の指定。自動は None。実際に開いた機器は AudioCaptureTarget で示す。"""

    source: str
    device_id: str | None


@dataclass
class AudioCaptureTarget:
    """マイク開始時と PC 音声の収音先が決まった時点の対象（#45、#440）。

    ``mode`` は ``device``（再生先 1 台。``name`` はその機器名で、取れなければ ``None``。#408 からはアプリの音が
    出ている再生先を追う）か ``process``（#45〜#408 の systap。doggies 以外のすべてのアプリの音を出力先の機器に
    依らず録っていた）。
    """

    source: str  # onsite / remote
    mode: AudioCaptureMode
    name: str | None = None


@dataclass
class RemoteAudioMissing:
    """マイクには音があるのに、PC 音声の packet が ``silent_for_s`` 秒届いていない（#45）。

    会議アプリの音が録れていない疑いを会議中に知らせる。packet が届くまで 1 回だけ出す。
    ``mode`` / ``name`` はその時点で録っている対象（``AudioCaptureTarget``）。
    """

    source: str  # remote
    mode: AudioCaptureMode
    name: str | None
    silent_for_s: float


@dataclass
class AudioInputsSilent:
    """マイクにも PC 音声にも、``silent_for_s`` 秒続けて音が無い（#345）。

    ヘッドセットで聞いている・マイクがミュート・会議の音が録れていない疑いを会議中に知らせる。
    どちらかに音が戻るまで、同じ無音の間には 1 回だけ出す。
    """

    silent_for_s: float


AUDIO_INPUTS_SILENT_MESSAGE = (
    "マイクにもPC音声にも音が届いていません。マイクのミュートと、会議の音がこの PC から出ているか"
    "（ヘッドセットで聞いていないか）を確認してください"
)


def audio_capture_target_label(mode: AudioCaptureMode, name: str | None) -> str:
    """録っている対象の表示名（TUI 用。desktop の ``audioTargetLabel`` と同じ語）。"""
    if mode == "process":
        return "すべてのアプリ"
    return name or "Windows の既定の出力先"


def remote_audio_missing_message(mode: AudioCaptureMode, name: str | None) -> str:
    """``RemoteAudioMissing`` の案内文（TUI 用。desktop は同じ内容を翻訳つきで組み立てる）。

    機器 1 台を録っているなら、会議アプリのスピーカーがその機器と違うのが第一の疑い。すべての
    アプリを録っているなら出力先の違いは原因にならないので、音が出ているかを確かめてもらう。
    """
    if mode == "device":
        device = audio_capture_target_label(mode, name)
        return (
            f"PC音声が届いていません。会議アプリのスピーカーと Windows の出力先（{device}）が違う可能性があります。"
            f"Teams の設定 → デバイス → スピーカーを {device} にそろえてください"
        )
    return "PC音声が届いていません。会議アプリの音が出ているか（ミュート・音量）を確認してください"


@dataclass
class AudioCaptureFailed:
    """listen の音源 1 つの原音取得が止まった。もう片方が生きていれば録音は続く（#2570）。

    セッションごと終わる ``AudioSourceFailed`` とは別物で、利用者に「どの音源が・なぜ」欠けたかを
    会議中に知らせるためだけに 1 回発行する。``at_startup`` はその音源の原音が 1 フレームも
    届かないまま失敗したこと（録音を開始できなかった）を示す。
    """

    source: str  # onsite / remote
    reason: str
    at_startup: bool


# --- spine 境界（#1909 ②） --------------------------------------------------
#
# listen は pre-meeting / chat / post-meeting の spine を別 backend で回すが、wire からはその
# 境界が読めなかった: 応答が無いのが「spine 自体が死んでいる / スキップされた」からなのかを、
# 消費側（desktop・検証スクリプト）が区別できない。Windows では worker の起動自体が失敗する
# （enforcement が launch 未実装、epic #1909 G1）ため、この区別が特に効く。
#
# 3 型とも純粋な観測 event で、挙動を変えない。worker の event を読み戻す host（listen.py の
# ``_tail_worker_events``）は Slack へ何も流さないので、ここに何を足しても会議の場には出ない。


@dataclass
class SpineStarted:
    """spine の実行が始まった。``spine`` は "pre_meeting" / "chat"（#3185 より前の run は "in_meeting" も）。

    post-meeting は既存の ``PostMeetingStarted`` が同じ役割を担うため重複させない。
    """

    spine: str


@dataclass
class SpineSkipped:
    """spine を意図的に実行しない判断をした（失敗ではない）。

    例: チャットの入口が無い起動で pre-meeting を回さない。「静かに何も起きない」と「壊れて何も起きない」を
    wire 上で分けるための語彙で、これが無いと検証は沈黙の意味を推測するしかない。
    """

    spine: str
    reason: str


@dataclass
class SpineFailed:
    """spine が例外で死んだ（セッション自体は継続しうる）。

    chat spine は best-effort（死んでも録音・議事録を巻き込まない、#910）だが、
    従来その死は人間向け ``Warning`` 文字列にしか化けず、機械には見えなかった。
    """

    spine: str
    error: str


ShepherdEvent = Union[
    SpineStarted,
    SpineSkipped,
    SpineFailed,
    SessionStarted,
    SessionEnded,
    PreMeetingLoaded,
    PreMeetingFailed,
    AudioSourceLoading,
    AudioSourceReady,
    AudioSourceRetrying,
    AudioSourceFailed,
    IdleExitWarning,
    AutoExitIdle,
    AutoExitMaxDuration,
    SystapStarting,
    SystapReady,
    SystapUnavailable,
    TranscriptLine,
    EchoSuppressed,
    Thinking,
    ChatMessage,
    ChatReply,
    ModelResolved,
    PostMeetingStarted,
    PostMeetingStepStarted,
    PostMeetingStepFailed,
    PostMeetingCompleted,
    PostMeetingFailed,
    PostMeetingCancelled,
    Info,
    Warning,
    Error,
    JoinProgress,
    BotJoining,
    BotJoined,
    BotJoinFailed,
    AudioCaptureStarted,
    AudioInputStatus,
    AudioDeviceSelected,
    AudioCaptureFailed,
    AudioCaptureTarget,
    RemoteAudioMissing,
    AudioInputsSilent,
]


# --- セットアップ（#948） --------------------------------------------------
#
# ``doggies shepherd setup``（重量依存の DL 進捗）専用の語彙。会議セッションの
# ライフサイクルとは無関係な one-shot 管理コマンドのため、``ShepherdEvent``
# Union には加えず別の Union として持つ（match の網羅性を無用に広げない）。


@dataclass
class AssetQueued:
    asset: str


@dataclass
class AssetDownloadStarted:
    asset: str


@dataclass
class AssetDownloadCompleted:
    asset: str


@dataclass
class AssetDownloadFailed:
    asset: str
    error: str


@dataclass
class SetupCompleted:
    succeeded: list[str]
    failed: list[str]


SetupEvent = Union[
    AssetQueued,
    AssetDownloadStarted,
    AssetDownloadCompleted,
    AssetDownloadFailed,
    SetupCompleted,
]
