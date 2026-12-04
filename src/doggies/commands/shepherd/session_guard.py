"""録音セッション単位の排他（#2893）。同じセッションの会議後処理を同時に 2 本走らせない。

listen の会議後処理と ``regenerate-minutes`` は同じ音声の同じ区間ファイル・checkpoint を使う
（``services/shepherd_transcription``）。2 本走ると片方が作った区間 WAV をもう片方が消し、Windows では
``PermissionError`` で文字起こし全体が失敗する（#2889 の実事故）。

- **単位**: 録音セッション（``session_ts``）。listen は録音開始から会議後処理の終了まで持つ（録音確定前に
  作り直しが先に取ると、listen 自身の会議後処理が断られるため）。``regenerate-minutes`` / ``ingest`` は
  実行中だけ持つ。別セッションは互いに制限しない
- **後から来た方は待たずに断る**（``SessionBusy``）。意図しない処理が後から走るのを避ける
- **ロックを取れないときも処理を始めない**（``SessionLockUnavailable``）。処理中とは区別して残す
- **host が取る**。Zoom コンテナの前段（``post_meeting=False``）は取らない。host の ``join`` run が持つ

機構は husky / doberman の会話セッションと同じ ``commands/session_lock``（OS が持つ flock / byte-range
lock。置き場と鍵の形式もそこが持つ）。持ち主はプロセスが開いている handle（返り値の ``SessionLock``）
そのもので、プロセスが死ねば OS が解放するので、pid の生死で stale を判定する必要が無い。handle の寿命は
取った run 関数（``run_listen`` / ``run_regenerate_minutes`` / ``run_container_join``）が finally で閉じる。
ここは「何を 1 単位として守るか」と「取れなかったときの扱い」だけを持つ。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from doggies.commands import session_lock


class SessionRefused(Exception):
    """セッションを取れなかった。``reason`` と ``detail()`` を wire と RunLog に同じ形で載せる。"""

    reason: ClassVar[str]

    def detail(self) -> dict[str, object]:
        return {}

    def payload(self) -> dict[str, object]:
        return {"reason": self.reason, **self.detail()}


@dataclass(frozen=True)
class SessionBusy(SessionRefused):
    """同じセッションを別の生きている処理が持っている。"""

    reason: ClassVar[str] = "session_busy"
    session_ts: str

    def __str__(self) -> str:
        return (
            f"このセッション（{self.session_ts}）は別の処理が処理中です。"
            "終わるのを待つか、残っていなければ強制終了してから再実行してください。"
        )


@dataclass(frozen=True)
class SessionLockUnavailable(SessionRefused):
    """ロックを取れなかった（ディレクトリが作れない・別名・形式不正等）。処理中とは区別する。"""

    reason: ClassVar[str] = "session_lock_unavailable"
    session_ts: str
    cause: str

    def __str__(self) -> str:
        return f"セッション（{self.session_ts}）の排他を確保できません: {self.cause}"

    def detail(self) -> dict[str, object]:
        return {"cause": self.cause}


def acquire_session(project_dir: Path, session_ts: str) -> session_lock.SessionLock:
    """``session_ts`` をこのプロセスの処理として予約し、持ち主の handle を返す。取れなければ待たずに送出する。

    返った handle は ``release()``（または ``with``）で返す。閉じずにプロセスが死んでも OS が解放する。
    """
    try:
        return session_lock.acquire_meeting_lock(project_dir, session_ts)
    except session_lock.SessionBusy as exc:
        raise SessionBusy(session_ts) from exc
    except session_lock.SessionLockError as exc:
        raise SessionLockUnavailable(session_ts, str(exc)) from exc


def session_busy(project_dir: Path, session_ts: str) -> tuple[bool | None, str | None]:
    """``session_ts`` を今、別の処理が持っているかを確かめる（一覧表示用。#2931）。

    OS のロックには「持たれているか」を見るだけの口が無いので、取れるか試して取れたら即返す。返り値は
    ``(busy, cause)``: 別の処理が持っていれば ``(True, None)``、空いていれば ``(False, None)``、確かめられなければ
    ``(None, 理由名)``（``SessionLockUnavailable.cause``）。試した一瞬に本物の処理が来るとその処理が ``SessionBusy``
    で断られる（再実行で通る）ことは、#2931 で許容した。
    """
    try:
        acquire_session(project_dir, session_ts).release()
    except SessionBusy:
        return True, None
    except SessionLockUnavailable as exc:
        return None, exc.cause
    return False, None
