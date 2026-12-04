"""Shepherd 固有のドメイン型。

`services/claude.py` から移設。`ListenResult` / `PostMeetingMetrics` は
複数の犬で共有されるため services 側に残している。

pre-meeting の構造化結果は ``PreMeetingContext`` (schema と 1:1) と
それを wrap する ``PreMeetingResult`` で表す。``PreMeetingResult`` は
parser が validation 失敗時に ``invalid_response`` 合成を返せるよう、
``context: PreMeetingContext | None`` + ``invalid_response: str | None``
の selector 型として設計している（schema ⊆ Python type）。

``session_stamp`` だけは型ではないが、``ListenSessionConfig.session_ts`` の表記規約を
解釈する関数なので、その定義の隣（同 module）に置いて解釈を 1 箇所に閉じている。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from doggies.domain.common.stamp import folder_stamp


def session_stamp(session_ts: str) -> str | None:
    """``session_ts``（``YYYYMMDD-HHMMSS``）を ``YYYYMMDD_HHMM`` に整形する（#1873）。

    議事録のファイル名 prefix（``session._write_minutes_md``）と Slack スレッドの表題
    （``commands/shepherd/broadcast``）が同じ刻印を使うため、変換をここ 1 箇所に閉じる。
    刻印の書式そのものは犬をまたぐので ``domain/common/stamp`` が持つ（#1876）。
    想定形式でなければ ``None`` を返し、fallback は用途ごとに呼び出し側が決める
    （ファイル名は日付だけに落とす / 表題は素の値をそのまま出す）。
    """
    try:
        return folder_stamp(datetime.strptime(session_ts, "%Y%m%d-%H%M%S"))
    except ValueError:
        return None


@dataclass
class AgendaPosition:
    """``suggested_agenda`` の 1 つの問いに対する shepherd の position と根拠。

    schema 上は ``position_to_agenda[i]`` が ``suggested_agenda[i]`` に
    インデックス対応する規約。``position`` は「あえて白黒つけた」一文、
    ``reasons`` は 1〜2 件の根拠（利用者が表示で参照する判断材料）。
    """

    position: str
    reasons: list[str]


@dataclass
class PreMeetingContext:
    """Pre-meeting で読み込んだコンテキスト。``schema/shepherd_pre_meeting.json`` と 1:1 対応。

    フィールドは意図的に 5 つに絞っており、desktop の論点と TUI の Context に表示する。チャット入力ではない：
    - ``root_question``: 会議の論点（プロジェクトの問い）
    - ``day_one_hypothesis``: 検討の出発点（プロジェクト次元の Day 1 Answer）
    - ``recent_decisions``: これまでの合意
    - ``suggested_agenda``: 議題の候補（今日のミーティングで解くべき問い）
    - ``position_to_agenda``: 議題ごとの見解と根拠
      （``suggested_agenda`` と同じ件数、配列の i 番目が i 番目の問いに対応）
    """

    root_question: str
    day_one_hypothesis: list[str]
    recent_decisions: list[str]
    suggested_agenda: list[str]
    position_to_agenda: list[AgendaPosition]


@dataclass(frozen=True)
class MinutesSummary:
    """議事録に添える議論サマリの型付き 4 欄（#2196）。

    LLM は要約を固定ラベルの 4 行で書き、host の機械（``parse_minutes_summary``）が拾う。欄の数は
    4 で固定する（憲章 4: 穴の数を固定）。Slack の議論サマリカードの 4 section に 1 対 1 で対応する。
    """

    background: str
    topic: str
    discussion: str
    conclusion: str


@dataclass
class PreMeetingResult:
    """Parser の戻り値。``context`` か ``invalid_response`` のいずれか一方が入る。

    schema validation に成功したら ``context`` に typed dataclass、失敗したら
    ``invalid_response`` に raw 文字列が入る soft-fail 設計。呼び出し側は
    ``context is None`` で分岐する。
    """

    context: PreMeetingContext | None = None
    invalid_response: str | None = None


DEFAULT_LANGUAGE = "ja"
"""``--lang`` 未指定時の既定。従来挙動（日本語文字起こし）を保つ。"""

SOURCE_LIVE_MEETING = "live_meeting"
SOURCE_AUDIO_IMPORT = "audio_import"
SOURCE_TRANSCRIPT_IMPORT = "transcript_import"
IMPORT_SOURCE_TYPES: frozenset[str] = frozenset({SOURCE_AUDIO_IMPORT, SOURCE_TRANSCRIPT_IMPORT})
"""会議の種別（session の manifest の ``source_type``、議事録の frontmatter の ``source_type``。#3202）。
その場の会議（listen / join）か、録音・文字起こしの取り込み（``shepherd ingest``）か。"""

SUPPORTED_LANGUAGES: tuple[str, ...] = ("ja", "en")
"""``--lang`` が受け付ける ISO 639-1 言語コード。``cli.py`` の ``click.Choice`` と
``_ISO_TO_BCP47`` の key を本タプルに一致させ、受理値・正規化・動作保証の 3 者を
drift させない単一ソースとする。言語追加時はここに 1 語足し、``_ISO_TO_BCP47`` を同時に埋める。"""

_ISO_TO_BCP47 = {"ja": "ja-JP", "en": "en-US"}
"""ISO 639-1 → BCP-47 locale。SpeechAnalyzer (doggies-speech / systap native) は
BCP-47 を要求するため、whisper 系へは ISO のまま渡しつつ SpeechAnalyzer 経路でのみ
本マップで locale 化する。"""


def to_bcp47(lang: str) -> str:
    """ISO 639-1 言語コードを BCP-47 locale に正規化する（SpeechAnalyzer 用）。

    マップに無いコードはそのまま返す（呼び出し側の Choice で受理値は縛られている前提）。
    """
    return _ISO_TO_BCP47.get(lang, lang)


@dataclass
class ListenSessionConfig:
    """`run_listen_session` への入力パラメータ。

    CLI / server いずれのアダプタから呼ばれても同じ情報を持つように
    プリミティブだけで構成する。
    """

    abs_dir: Path
    session_ts: str = ""
    """``YYYYMMDD-HHMMSS`` 形式のセッション識別子。CLI アダプタが生成し、Slack スレッドラベルと、
    録音物（transcript.txt / audio.wav）を置く ``.doggies/sessions/{session_ts}/`` フォルダ名に使われる。"""
    agent: str = "shepherd"
    verbose: bool = False
    dual_mode: bool = False
    slack_enabled: bool = False
    backend_name: str = "claude"
    """``--backend`` で選んだ LLM backend 名 ("claude" / "codex")。Slack 起動投稿の
    options 行および session の observability に使う。"""
    stt_backend: str | None = "whisper"
    """``--stt`` で選んだ STT backend 名 ("whisper" / "native" / "faster-whisper")。
    "native" は macOS 26+ の SpeechAnalyzer を使う。マイク・システム音声ともに
    Swift binary (doggies-systap) 内で完結する。``--join`` 経路では ``--stt`` 未指定を
    表す ``None`` も取り得る（``build_audio_source`` が SpeechAnalyzer 優先の従来挙動へ
    フォールバックする）。"""
    join_url: str | None = None
    """``--join <url>`` で指定した会議 URL。None の場合はローカルマイク/systap モード。
    URL ドメインから Teams / Zoom を自動判定し BrowserCapture を選択する。"""
    language: str = DEFAULT_LANGUAGE
    """``--lang`` で選んだ文字起こし言語 (ISO 639-1)。whisper 系へはそのまま、
    SpeechAnalyzer 経路へは ``to_bcp47`` で locale 化して渡す。"""
