"""``doberman groom`` の規則の一覧。規則を足すときは ``RULES`` に 1 つ足し、候補になる条件を ``groom`` に書く。

## 規則

1. ``sessions/{ts}/onsite.wav``・``remote.wav`` — 同じ会議フォルダの ``audio.wav`` が WAV として読めて
   フレーム数が 0 より大きい（合成の途中で落ちた ``audio.wav`` はヘッダのフレーム数が 0 のまま残る）
2. ``sessions/{ts}/transcription/`` — 議事録ができている
3. ``sessions/{ts}/audio.*`` — 議事録ができていて、会議の日時から 30 日以上経ち、``transcript.txt`` が空でない
4. 端末内の案件の ``{dog}/{run}/`` — 実行から 30 日以上経ち、その犬の新しい 20 件に入らない（今回の実行自身は数えない）
5. 会話用フォルダ — そのプロジェクトに発言の履歴が残っている会話のうち、最後に使ってから 30 日以上経ったものの
   会話用フォルダ（#3364）。id は ``r5:{種別}:{会話の鍵}:{パスの形}``、``path`` はフォルダの名前だけ。
   識別子に入るプロジェクトのパスは起動した経路で形が違う（desktop は拡張長の形）ので、1 つの会話に形ごとの
   フォルダがありうる。候補はフォルダごと（``conversation_folders.project_forms``）
6. 旧4目次 — 全員の移行・同期と旧版利用終了を確認し、原本・全員の目録と一致したもの（#397）
7. ``sessions/{ts}/audio.*``・``onsite.wav``・``remote.wav`` — 会議の日時から 30 日以上経ち、規則 1・3 の候補に
   ならないもの（議事録が無い、文字起こしが空、``audio.wav`` が無いか不完全。Issue #532）。外から取り込んだ音声も
   区別しない。議事録を作り直せなくなることがあるので、規則 3 に混ぜず、失うものを分けて示す。1 つの録音は 1 つの
   規則にだけ出す。適用で調べ直すのは日数だけで、調べた後に議事録ができていても消す
8. 案件内の旧ログは 30 日以上経った実行を、直近の件数によらず連番ごと消す。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from doggies.commands.doberman import retired_pages
from doggies.paths import LOGS_DIR, SESSIONS_DIR

TS = r"\d{8}-\d{6}"
SAFE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_SESSION = rf"{re.escape(SESSIONS_DIR.as_posix())}/({TS})"
_LOGS = re.escape(LOGS_DIR.as_posix())
_TRACKS = r"(?:onsite|remote)\.wav"
_AUDIO = r"audio\.[A-Za-z0-9]{1,10}"

MIN_AGE = timedelta(days=30)
LOCAL_LOG = 4
CONVERSATION = 5
OLD_RECORDING = 7
LEGACY_LOG = 8


@dataclass(frozen=True)
class Rule:
    """規則 1 つ分の定義。``text`` と ``loses`` は一覧の表示用で、RunLog には番号と ``reason`` だけを残す。"""

    unit: str  # 走査の単位
    reason: str
    text: str
    loses: str
    # 消してよいパスの形。適用は id から組み立てたパスがこの形に合うときしか消さない（唯一の関門）。
    # 規則 7 の形は規則 1・3 と重なるので、規則はパスからではなく id から決める。id の形が違う規則 5・6 は持たない。
    shape: re.Pattern[str] | None = None
    directory: bool = False
    auto_policy: Literal["manual", "automatic", "recording_permission"] = "manual"


RULES: dict[int, Rule] = {
    1: Rule(
        auto_policy="automatic",
        unit="sessions",
        reason="mixed_audio_present",
        text="合成済みの録音（audio.wav）があります",
        loses="なし",
        shape=re.compile(rf"{_SESSION}/({_TRACKS})\Z"),
    ),
    2: Rule(
        auto_policy="automatic",
        unit="sessions",
        reason="minutes_done",
        text="議事録ができています",
        loses="文字起こしをやり直すとき、最初からになります",
        shape=re.compile(rf"{_SESSION}/(transcription)\Z"),
        directory=True,
    ),
    3: Rule(
        auto_policy="automatic",
        unit="sessions",
        reason="minutes_done_over_30_days",
        text="議事録ができて30日以上経っています",
        loses="録音からの議事録の作り直し（文字起こしからの作り直しは残ります）",
        shape=re.compile(rf"{_SESSION}/({_AUDIO})\Z"),
    ),
    LOCAL_LOG: Rule(
        auto_policy="automatic",
        unit="logs",
        reason="old_beyond_newest_20",
        text="この端末で30日以上前に実行し、直近20件に含まれないログです",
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
    retired_pages.RULE: Rule(
        unit="indexes",
        reason=retired_pages.REASON,
        text="旧目次と目録が一致（削除にも --confirm-migrated が必要）",
        loses="同期先全員の旧目次。タグ・個人の目録は残ります",
    ),
    OLD_RECORDING: Rule(
        auto_policy="recording_permission",
        unit="sessions",
        reason="recording_over_30_days",
        text="30日以上前の録音です（議事録が無い、文字起こしが空、または合成済みの録音がそろっていません）",
        loses="この会議の録音（文字起こしも無ければ、議事録を作れなくなります）",
        shape=re.compile(rf"{_SESSION}/({_TRACKS}|{_AUDIO})\Z"),
    ),
    LEGACY_LOG: Rule(
        auto_policy="automatic",
        unit="logs",
        reason="legacy_run_over_30_days",
        text="案件内に残る30日以上前の旧実行ログです",
        loses="共有先全員の旧実行ログ（同期でできた複製を含みます）",
        shape=re.compile(rf"{_LOGS}/({SAFE})/({TS}-{SAFE})\Z"),
        directory=True,
    ),
}


def stamp_from_name(name: str) -> datetime | None:
    try:
        return datetime.strptime(name[:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return None
