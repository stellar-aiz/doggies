"""実行中ターンの in-flight マーカー（#1302 / #1659）。

犬が LLM ターンを開始した事実をプロジェクト配下のファイルとして残し、正常完了で消す。
プロセスが PC スリープ・アプリ終了・クラッシュで SIGKILL されるとクリーンアップが走らず
マーカーが残り、それが「中断されたターン」の目印になる（desktop がプロジェクトを開いた
時に読み、``--resume`` の再開導線を出す）。

1 run = 1 ファイル（``{run_id}.json``。run_id は RunLog dir 名で run 一意）にすることで、
同一プロジェクトで複数ターンが並走しても各プロセスが自分のファイルだけを書き、journal の
ような read-modify-write 競合を避ける。

置き場は犬（正確には会話面）ごとに異なるため ``reldir`` で受ける。ハスキー chat は
``.doggies/chat/husky/in-flight/``。マーカーの形（``run_id`` / ``prompt`` /
``session_id`` / ``resume_session_id`` / ``started_at`` / ``writer``）と読み書きの規則は
犬に依存しないので、RunLog（``services/runlog.py``）と同じく ``.doggies/`` 配下の run 状態を
司る service としてここに置く。

``.doggies/chat/`` はプロジェクト配下にあり OneDrive/SharePoint 同期対象になりうるため、
共有プロジェクトでは他メンバーの端末が書いたマーカーがそのまま同期されて現れる（#2075）。
``writer`` は「誰が書いたか」を示す軽量な識別子で、``is_mine()`` が自端末以外かどうかを
判定する。マーカー自体は誰の分でも読み書き対象から除外しない（他人の中断ターンも desktop
に見せて気づけるようにする）。何を表示・操作可能にするかは呼び出し側（``interrupted.py``）
の責務で、この共有層は判断しない。

書き込み系には best-effort 版（``*_best_effort``）を併置する。マーカーは補助永続化であり、
書けなかったことで LLM ターンそのものを失敗させてはならない（呼び出し側は ``warn`` に
自分の Console を渡して警告だけ出す）。
"""

from __future__ import annotations

import getpass
import json
import socket
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

# 警告の出し先。犬側の rich Console へ 1 行流すためだけの口。
Warn = Callable[[str], None]


def current_writer_id() -> str:
    """この端末・この OS ユーザーを指す軽量な識別子（#2075）。

    認証やセキュリティの用途ではなく、「このマーカーを書いたのは今動いているプロセスと
    同じ端末/ユーザーか」を判定するためだけの値。``.doggies/chat/`` はプロジェクト
    ディレクトリ配下にあり OneDrive/SharePoint 同期対象になりうる（README.md:174-175）ため、
    共有プロジェクトでは他メンバーの端末が書いたマーカーがそのまま同期されて現れる（#2075）。
    hostname だけだと同名端末の衝突があり得るため OS ログイン名も足す。
    """
    try:
        host = socket.gethostname()
    except OSError:
        host = "unknown-host"
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 — 識別子生成の失敗でマーカー書き込み自体を止めない
        user = "unknown-user"
    return f"{user}@{host}"


def is_mine(marker: dict) -> bool:
    """``marker`` が自端末で書かれたものか（#2075）。

    ``writer`` を持たない旧形式マーカーは自分のものと断定できないため ``False``
    （安全側＝他人扱い）にする。呼び出し側（desktop）はこれを見て、``False`` の
    マーカーには再開ボタンを出さない（別端末の Claude セッション transcript は
    ローカルの ``~/.claude/projects/`` 配下にしか無く、別端末からは resume できない
    ため）。破棄はどちらでも可能。
    """
    return marker.get("writer") == current_writer_id()


def _marker_path(project_dir: Path, reldir: Path, run_id: str) -> Path:
    return project_dir / reldir / f"{run_id}.json"


def write_marker(
    project_dir: Path,
    reldir: Path,
    *,
    run_id: str,
    prompt: str,
    resume_session_id: str | None,
    session_id: str | None = None,
    now: datetime | None = None,
    session_key: str | None = None,
    pid: int | None = None,
    target: str | None = None,
) -> Path:
    """実行中ターンのマーカーを 1 ファイル書く（``{run_id}.json``）。

    ``session_id`` はターン開始時点では未確定（``None``）で、backend が init から
    session_id を surface した時点で同じ run_id に上書きする。戻り値は書いたパス。
    ``session_key`` / ``pid`` は optional provenance（#1928）。未指定なら旧JSON形を
    保つ。所属の検証は caller の責務で、この共有層では判断しない。
    ``target`` はターンが編集しているファイルの project 相対パス（#3205。Doberman が
    修正中の議事録を動かさないために読む）。未指定なら JSON に出さない。
    """
    path = _marker_path(project_dir, reldir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "prompt": prompt,
                "session_id": session_id,
                "resume_session_id": resume_session_id,
                "started_at": (now or datetime.now()).isoformat(timespec="seconds"),
                # 書き手の端末/ユーザー識別子（#2075）。is_mine() がこれで自分/他人を判定する。
                "writer": current_writer_id(),
                **({"session_key": session_key} if session_key is not None else {}),
                **({"pid": pid} if pid is not None else {}),
                **({"target": target} if target is not None else {}),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def clear_marker(project_dir: Path, reldir: Path, run_id: str) -> None:
    """指定 run のマーカーを消す（正常完了・破棄時のクリーンアップ）。"""
    _marker_path(project_dir, reldir, run_id).unlink(missing_ok=True)


def load_markers(project_dir: Path, reldir: Path) -> list[dict]:
    """残存するマーカーを新しい順（started_at 降順）で返す。

    ``session_id`` が無い（init 到達前に落ちた）マーカーは再開のとっかかりが無いため
    除外する。壊れた JSON は黙って飛ばす（補助データなので消失より継続を優先）。
    """
    marker_dir = project_dir / reldir
    if not marker_dir.is_dir():
        return []
    markers: list[dict] = []
    for f in marker_dir.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("session_id"):
            markers.append(data)
    markers.sort(key=lambda m: str(m.get("started_at", "")), reverse=True)
    return markers


def clear_markers_for_session(project_dir: Path, reldir: Path, session_id: str) -> None:
    """``session_id`` に一致するマーカーを消す（その会話の再開が始まったので陳腐化）。

    resume ターンの開始時に呼ぶ。中断ターンを ``--resume`` で継続すると、元の中断
    マーカーはもう「未再開」ではなくなるため掃除する。
    """
    marker_dir = project_dir / reldir
    if not marker_dir.is_dir():
        return
    for f in marker_dir.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("session_id") == session_id:
            f.unlink(missing_ok=True)


def write_marker_best_effort(
    project_dir: Path,
    reldir: Path,
    *,
    warn: Warn,
    run_id: str,
    prompt: str,
    resume_session_id: str | None,
    session_id: str | None = None,
    session_key: str | None = None,
    pid: int | None = None,
    target: str | None = None,
) -> None:
    """マーカー書き込みは補助永続化。失敗を警告に落とし turn を止めない。"""
    try:
        write_marker(
            project_dir,
            reldir,
            run_id=run_id,
            prompt=prompt,
            resume_session_id=resume_session_id,
            session_id=session_id,
            session_key=session_key,
            pid=pid,
            target=target,
        )
    except Exception as e:  # noqa: BLE001 — 失敗種別を問わず turn の成功を優先する
        warn(f"in-flight marker write failed: {e}")


def clear_marker_best_effort(project_dir: Path, reldir: Path, *, warn: Warn, run_id: str) -> None:
    try:
        clear_marker(project_dir, reldir, run_id)
    except Exception as e:  # noqa: BLE001 — 失敗種別を問わず turn の成功を優先する
        warn(f"in-flight marker clear failed: {e}")


def clear_markers_for_session_best_effort(project_dir: Path, reldir: Path, *, warn: Warn, session_id: str) -> None:
    try:
        clear_markers_for_session(project_dir, reldir, session_id)
    except Exception as e:  # noqa: BLE001 — 失敗種別を問わず turn の成功を優先する
        warn(f"in-flight marker resume-clear failed: {e}")
