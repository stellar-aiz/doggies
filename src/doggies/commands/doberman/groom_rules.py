"""``doberman groom`` の規則の一覧。規則を足すときは ``RULES`` に 1 つ足し、候補になる条件を ``groom`` に書く。

## 規則

会議フォルダの規則 1〜3・9 は、対象の種類だけで決める（Issue #567）。議事録・文字起こし本文・合成の成否は問わず、
議事録と生成結果の管理情報は対象にしない。手動ではいつでも選んで消せる。自動整備（``groom.automatic``）は
案件の設定 ``doberman.auto_delete_recordings`` が ON（未設定を含む）で、会議の日時から 30 日以上経ったものだけを消す。

1. ``sessions/{ts}/onsite.wav``・``remote.wav`` — 合成前の録音
2. ``sessions/{ts}/transcription/`` — 文字起こしの途中経過のフォルダ
3. ``sessions/{ts}/audio.*`` — 合成済み・取り込んだ録音
4. 端末内の案件の ``{dog}/{run}/`` — 終了済みの実行ログ（今回の実行自身・実行中のものは対象にしない）
5. 会話用フォルダ — そのプロジェクトに発言の履歴が残っている会話のうち、最後に使ってから 30 日以上経ったものの
   会話用フォルダ（#3364）。id は ``r5:{種別}:{会話の鍵}:{パスの形}``、``path`` はフォルダの名前だけ。
   識別子に入るプロジェクトのパスは起動した経路で形が違う（desktop は拡張長の形）ので、1 つの会話に形ごとの
   フォルダがありうる。候補はフォルダごと（``conversation_folders.project_forms``）
6. 欠番（旧4目次の規則。Issue #572 で容量の整理の対象から外した。``r6:`` の id は ``path_not_allowed``）
7. 欠番（議事録の無い古い録音の規則。Issue #567 で規則 1〜3 に統合した。``r7:`` の id は ``path_not_allowed``）
8. 欠番（案件内の旧実行ログの規則。Issue #572 で外した。``r8:`` の id は ``path_not_allowed``）

9. 会議の文字起こし本文（transcript.txt・transcript.live.txt）

欠番の番号は詰めない（過去の候補 id が別の規則に読まれないようにする）。
旧目次・案件内の旧実行ログ（``.doggies/logs``）は走査せず、消さない（既存のファイルはそのまま残る）。

規則 4 は、手動ではいつでも終了済みのものを選んで消せる（件数・日数は問わない。Issue #571）。
自動整備は実行フォルダ名の日時から 30 日以上経ったものだけを消す（``run_retention``）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from doggies.paths import SESSIONS_DIR

TS = r"\d{8}-\d{6}"
SAFE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_SESSION = rf"{re.escape(SESSIONS_DIR.as_posix())}/({TS})"
_TRACKS = r"(?:onsite|remote)\.wav"
_AUDIO = r"audio\.[A-Za-z0-9]{1,10}"

MIN_AGE = timedelta(days=30)
LOCAL_LOG = 4
CONVERSATION = 5


@dataclass(frozen=True)
class Rule:
    """規則 1 つ分の定義。``text`` と ``loses`` は一覧の表示用で、RunLog には番号と ``reason`` だけを残す。"""

    unit: str  # 走査の単位
    reason: str
    text: str
    loses: str
    # 消してよいパスの形。適用は id から組み立てたパスがこの形に合うときしか消さない（唯一の関門）。
    # id の形が違う規則 5 は持たない。
    shape: re.Pattern[str] | None = None
    directory: bool = False
    # 自動整備で消すか。manual は消さない、automatic は候補を消す、recording_retention は案件の設定が ON（未設定を
    # 含む）で会議の日時から 30 日以上経ったものだけ消す（Issue #567）。run_retention は実行の日時から 30 日以上
    # 経ったものだけ消す（Issue #571）。
    auto_policy: Literal["manual", "automatic", "recording_retention", "run_retention"] = "manual"


RULES: dict[int, Rule] = {
    1: Rule(
        auto_policy="recording_retention",
        unit="sessions",
        reason="split_recording",
        text="合成前の録音です（onsite.wav・remote.wav）",
        loses="合成のやり直し（合成済みの録音が無ければ、この会議の録音そのもの。共有先からも原本が消えます）",
        shape=re.compile(rf"{_SESSION}/({_TRACKS})\Z"),
    ),
    2: Rule(
        auto_policy="recording_retention",
        unit="sessions",
        reason="transcription_work",
        text="文字起こしの途中経過のフォルダです",
        loses="文字起こしの再開・やり直し（やり直すときは最初からになります）",
        shape=re.compile(rf"{_SESSION}/(transcription)\Z"),
        directory=True,
    ),
    3: Rule(
        auto_policy="recording_retention",
        unit="sessions",
        reason="recording",
        text="会議の録音です（合成済み・取り込んだ録音）",
        loses="この会議の録音（録音から議事録を作り直せなくなります。共有先からも原本が消えます）",
        shape=re.compile(rf"{_SESSION}/({_AUDIO})\Z"),
    ),
    9: Rule(
        auto_policy="recording_retention",
        unit="sessions",
        reason="transcript",
        text="文字起こし本文（ライブを含む）",
        loses="文字起こし本文からの議事録の再作成",
        shape=re.compile(rf"{_SESSION}/(transcript(?:\.live)?\.txt)\Z"),
    ),
    LOCAL_LOG: Rule(
        auto_policy="run_retention",
        unit="logs",
        reason="local_run_ended",
        text="この端末に残る終了済みの実行ログです",
        loses="doctor が遡れる履歴",
        shape=re.compile(rf"({SAFE})/({TS}-{SAFE})\Z"),
        directory=True,
    ),
    # 会話用フォルダには Provider の再開データがある。消すと続けられず、分岐で続ける（Issue #387）。
    CONVERSATION: Rule(
        auto_policy="automatic",
        unit="conversations",
        reason="conversation_unused_30_days",
        text="30日以上使っていない会話の会話用フォルダです",
        loses="接続先が覚えている会話の続き（続けるには、この会話から新しく始めます）",
        directory=True,
    ),
}


def stamp_from_name(name: str) -> datetime | None:
    try:
        return datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return None
