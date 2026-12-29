"""議事録のリネームと、その名前を参照している下流資産の追随（#1463）。

``shepherd correct`` の MCP tool（``minutes_tools``）から呼ばれる host 側の操作。モデルに
Bash を開けずに（stage の ``permission_policy: no_bash`` を維持したまま）名前変更を可能に
するための唯一の入口で、リネームは必ずここを通る。

議事録のファイル名（stem）は横断的な契約なので、``.md`` だけを mv すると以下が stale に
なる（#1382 が「設計判断が要る」として分離した本体）。本モジュールは 1 操作でまとめて追随する:

- ``.doggies/sessions/{ts}/.post-meeting-result.json`` の ``minutes_rel``
  — 放置すると記録が実在しない議事録を指したままになる（「未議事録の記録」には戻らない。#568）
- ``.doggies/sessions/{stem}/`` — 放置すると録音セッションとの対応が切れる
- 同居する ``{stem}.pdf``（broadcast の PDF 化成果物）— 放置すると UI から見えない孤児が残る

不変則:

- **上書きしない**。``_write_minutes_md``（同日・同 slug を上書きする議事録生成側）とは逆で、
  リネームは移動先が在れば必ず失敗する（別会議の議事録を潰さない）
- **``YYYYMMDD_HHMM_`` prefix は必須**（#1873）。desktop の議事録一覧は name 降順を日付降順
  として扱い、同日の会議は時刻で分かれる。検証するのは**リネーム先の名前だけ**なので、
  移行前の ``YYYYMMDD_`` 形式で既に在るファイルの閲覧・編集はこの規則の影響を受けない
- **追随は best-effort**。``.md`` のリネームが成功すれば成功とし、個々の追随失敗は
  ``warnings`` に積んで返す
"""

from __future__ import annotations

import json
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from doggies.paths import SESSIONS_DIR, is_link

# 議事録の置き場（project 相対）。correct の ``--minutes-path`` 境界と共有する正典。
MINUTES_RELDIR = Path("1_Communication") / "Minutes"

# post-meeting sidecar のファイル名。正典は ``post_meeting._minutes_sidecar_path``
# （重い import を避けて値だけ持つ。両者の一致は test_shepherd_minutes_rename が担保する）。
_SIDECAR_NAME = ".post-meeting-result.json"

# 受け入れるファイル名。``YYYYMMDD_HHMM_`` prefix + 非空の slug + ``.md``（#1873）。
_NEW_NAME_RE = re.compile(r"^\d{8}_\d{4}_.+\.md$")
# ファイル名に使えない文字（path separator / Windows 禁止文字 / 制御文字）。
# ``session._SLUG_UNSAFE_RE``（生成側の slug サニタイズ）と同じ集合を、こちらは
# 「除去」ではなく「拒否」に使う（ユーザーの意図した名前を黙って変形させない）。
_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
# ファイル名の長さ上限（バイト）。macOS / Windows の 255 バイト制限に対する余裕込みのガード。
_MAX_NAME_BYTES = 200


class MinutesRenameError(Exception):
    """リネームを実行できない（検証エラー / 衝突 / I/O 失敗）。文面はそのままモデルへ返る。"""


@dataclass
class RenameResult:
    """リネーム結果。``followups`` は追随できたもの、``warnings`` は追随に失敗したもの。"""

    new_rel: str
    followups: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def validate_new_name(new_name: str) -> str:
    """新しいファイル名を検証して正規化（前後の空白除去）した値を返す。

    パスは受け取らない（ファイル名のみ）。ディレクトリを跨ぐ移動を語彙から外すことで、
    ``1_Communication/Minutes/`` の外へ出す経路を構造的に持たない。
    """
    name = new_name.strip()
    if not name:
        raise MinutesRenameError("新しいファイル名が空です。")
    if _UNSAFE_RE.search(name):
        raise MinutesRenameError(
            f"ファイル名に使えない文字が含まれています（パス区切りは不可・ファイル名のみを指定してください）: {name}"
        )
    if not _NEW_NAME_RE.match(name):
        raise MinutesRenameError(
            f"議事録のファイル名は `YYYYMMDD_HHMM_{{slug}}.md` 規則に従う必要があります"
            f"（会議日の日付・会議開始時刻・.md はいずれも必須）: {name}\n"
            "会議の開始時刻が分からない場合は、名前を推測せずユーザーに時刻を尋ねること。"
        )
    if len(name.encode("utf-8")) > _MAX_NAME_BYTES:
        raise MinutesRenameError(f"ファイル名が長すぎます（{_MAX_NAME_BYTES} バイト以内）: {name}")
    return name


def rename_minutes(project_dir: Path, *, current: Path, new_name: str) -> RenameResult:
    """``current`` の議事録を ``new_name`` へリネームし、下流参照を追随させる。

    ``current`` は呼び出し側（correct の ``_resolve_target_minutes``）が project 内の実在
    ファイルとして解決済みであることを前提とする。実行不能な場合は ``MinutesRenameError``。
    """
    name = validate_new_name(new_name)
    project_dir = project_dir.resolve()
    source = current.resolve()
    minutes_dir = (project_dir / MINUTES_RELDIR).resolve()
    if (
        ".." in current.parts
        or not minutes_dir.is_relative_to(project_dir)
        or not source.is_relative_to(minutes_dir)
        or is_link(current)
    ):
        raise MinutesRenameError("リネーム対象が議事録ディレクトリ外または symlink です")
    if not source.is_file():
        raise MinutesRenameError(f"リネーム対象の議事録が見つかりません: {current}")
    info = source.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise MinutesRenameError("リネーム対象が安全な通常ファイルではありません")
    dest = source.with_name(name)
    if dest == source:
        raise MinutesRenameError(f"現在のファイル名と同じです: {name}")
    if dest.exists() or is_link(dest):
        raise MinutesRenameError(f"同名の議事録が既に存在するためリネームしません（上書き禁止）: {name}")
    old_rel = source.relative_to(project_dir).as_posix()
    try:
        source.rename(dest)
    except OSError as e:
        raise MinutesRenameError(f"リネームに失敗しました: {e}") from e

    result = RenameResult(new_rel=dest.relative_to(project_dir).as_posix())
    _follow_up(project_dir, old_path=source, new_path=dest, old_rel=old_rel, result=result)
    return result


def _follow_up(project_dir: Path, *, old_path: Path, new_path: Path, old_rel: str, result: RenameResult) -> None:
    """``.md`` 以外の参照を新しい名前へ追随させる（各手順は独立に best-effort）。"""
    for label, step in (
        ("PDF", lambda: _rename_sidecar_pdf(old_path, new_path)),
        ("session フォルダ", lambda: _rename_session_dir(project_dir, old_path.stem, new_path.stem)),
        ("post-meeting sidecar", lambda: _update_post_meeting_sidecars(project_dir, old_rel, result.new_rel)),
    ):
        try:
            done = step()
        except Exception as e:  # noqa: BLE001 — 追随の失敗で .md のリネーム成功を巻き戻さない
            result.warnings.append(f"{label} の追随に失敗しました: {e}")
            continue
        if done is not None:
            result.followups.append(f"{label}: {done}")


def _rename_sidecar_pdf(old_path: Path, new_path: Path) -> str | None:
    """同居する ``{stem}.pdf``（broadcast の PDF 化成果物）を追随させる。"""
    old_pdf = old_path.with_suffix(".pdf")
    new_pdf = new_path.with_suffix(".pdf")
    if not old_pdf.is_file() or new_pdf.exists():
        return None
    old_pdf.rename(new_pdf)
    return f"{old_pdf.name} → {new_pdf.name}"


def _rename_session_dir(project_dir: Path, old_stem: str, new_stem: str) -> str | None:
    """stem で対応づく session フォルダを追随させる。"""
    sessions = project_dir / SESSIONS_DIR
    old_dir = sessions / old_stem
    new_dir = sessions / new_stem
    if not old_dir.is_dir() or new_dir.exists():
        return None
    old_dir.rename(new_dir)
    return f"{old_stem}/ → {new_stem}/"


def _update_post_meeting_sidecars(project_dir: Path, old_rel: str, new_rel: str) -> str | None:
    """録音セッションの ``minutes_rel`` を新パスへ書き換える（記録と議事録の対応を保つ）。"""
    updated = 0
    for sidecar in sorted((project_dir / SESSIONS_DIR).glob(f"*/{_SIDECAR_NAME}")):
        payload = _load_json_dict(sidecar)
        if payload is None or payload.get("minutes_rel") != old_rel:
            continue
        payload["minutes_rel"] = new_rel
        sidecar.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        updated += 1
    return f"{updated} 件" if updated else None


def _load_json_dict(path: Path) -> dict | None:
    """JSON を dict として読む。壊れている / dict でないものは触らない（``None``）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None
