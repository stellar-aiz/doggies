"""議事録リネームの unit test（#1463）。

検証の柱は 4 つ:

- ファイル名の受入規則: ``YYYYMMDD_`` prefix / ``.md`` / パス区切り不可（AC-1）
- 上書き禁止: 移動先が在れば中止し、既存議事録を潰さない（AC-2）
- 下流参照の追随: sidecar ``minutes_rel`` / session フォルダ / 同居 PDF（AC-3・AC-4）
- MCP tool の契約: 引数は ``new_name`` のみで、対象は共有ハンドルが決める（AC-6 の相方）
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from doggies.commands.shepherd.minutes_rename import (
    MINUTES_RELDIR,
    MinutesRenameError,
    rename_minutes,
)
from doggies.commands.shepherd.minutes_tools import MinutesTarget, build_minutes_tools
from doggies.paths import SESSIONS_DIR

_OLD_NAME = "20260723_20260723_社内PS_テスト会議.md"  # 日付が二重に入った実例（#1463 のテスト題材）
_NEW_NAME = "20260723_1015_社内PS_テスト会議.md"
_BODY = "# 社内PS_テスト会議\n\n**参加者**: 未特定\n"


def _project(tmp_path: Path, *, name: str = _OLD_NAME) -> Path:
    """議事録 1 本だけを持つ project を作り、その議事録のパスを返す。"""
    target = tmp_path / MINUTES_RELDIR / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_BODY, encoding="utf-8")
    return target


def _rel(name: str) -> str:
    return (MINUTES_RELDIR / name).as_posix()


class TestNewNameValidation:
    """AC-1: 規則から外れた名前は中止し、元ファイルを残す。"""

    @pytest.mark.parametrize(
        "bad_name",
        [
            "社内PS_テスト会議.md",  # 日付 prefix なし
            "20260723_テスト会議.md",  # 時刻 prefix なし（移行前の旧形式。#1873）
            "20260723_101_テスト会議.md",  # 時刻が 4 桁でない
            "20260723_1015_テスト会議.txt",  # .md でない
            "20260723_1015_テスト会議",  # 拡張子なし
            "20260723_1015_.md",  # slug が空
            "1_Communication/Minutes/20260723_1015_テスト会議.md",  # パス指定（ファイル名のみ）
            "../20260723_1015_テスト会議.md",
            "20260723_1015_テ:ス*ト.md",  # Windows 禁止文字
            "",
            "   ",
        ],
    )
    def test_rejects_invalid_names(self, tmp_path: Path, bad_name: str):
        target = _project(tmp_path)
        with pytest.raises(MinutesRenameError):
            rename_minutes(tmp_path, current=target, new_name=bad_name)
        assert target.is_file(), "検証エラー時に元ファイルが残っていない"

    def test_rejects_missing_time_with_actionable_message(self, tmp_path: Path):
        """時刻なしを弾く文面に、必要な形式と「時刻を尋ねる」指示を含める（#1873）。

        文面はそのままモデルへ返る。何が足りないかだけを告げると、モデルが時刻を当て推量で
        埋めた名前で再試行するループに入るため、聞き返す先まで書く。
        """
        target = _project(tmp_path)
        with pytest.raises(MinutesRenameError) as e:
            rename_minutes(tmp_path, current=target, new_name="20260723_社内PS_テスト会議.md")
        assert "YYYYMMDD_HHMM_" in str(e.value)
        assert "ユーザーに時刻を尋ねる" in str(e.value)
        assert target.is_file()

    def test_rejects_too_long_name(self, tmp_path: Path):
        target = _project(tmp_path)
        with pytest.raises(MinutesRenameError, match="長すぎます"):
            rename_minutes(tmp_path, current=target, new_name=f"20260723_1015_{'あ' * 100}.md")
        assert target.is_file()

    def test_rejects_same_name(self, tmp_path: Path):
        target = _project(tmp_path, name=_NEW_NAME)
        with pytest.raises(MinutesRenameError, match="同じ"):
            rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)

    def test_accepts_surrounding_whitespace(self, tmp_path: Path):
        target = _project(tmp_path)
        result = rename_minutes(tmp_path, current=target, new_name=f"  {_NEW_NAME}  ")
        assert result.new_rel == _rel(_NEW_NAME)


class TestNoOverwrite:
    """AC-2: 移動先が既に在れば中止する（別会議の議事録を潰さない）。"""

    def test_rejects_existing_destination(self, tmp_path: Path):
        target = _project(tmp_path)
        occupied = tmp_path / MINUTES_RELDIR / _NEW_NAME
        occupied.write_text("# 別の会議\n", encoding="utf-8")
        with pytest.raises(MinutesRenameError, match="上書き"):
            rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)
        assert occupied.read_text(encoding="utf-8") == "# 別の会議\n"
        assert target.is_file()

    def test_rejects_missing_source(self, tmp_path: Path):
        target = tmp_path / MINUTES_RELDIR / _OLD_NAME
        target.parent.mkdir(parents=True)
        with pytest.raises(MinutesRenameError, match="見つかりません"):
            rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)


class TestRenameFollowUps:
    """AC-3・AC-4: 名前を参照している下流資産が新パスに追随する。"""

    def _seed_downstream(self, tmp_path: Path) -> None:
        """録音 sidecar・session・同居 PDF を旧パス前提で作る。"""
        sessions = tmp_path / SESSIONS_DIR
        # 録音セッション（{ts}）: 議事録済みを示す sidecar
        ts_dir = sessions / "20260723-101500"
        ts_dir.mkdir(parents=True)
        (ts_dir / ".post-meeting-result.json").write_text(
            json.dumps({"minutes_rel": _rel(_OLD_NAME), "summary_text": "要約"}, ensure_ascii=False),
            encoding="utf-8",
        )
        # stem で対応づく session
        stem_dir = sessions / Path(_OLD_NAME).stem
        stem_dir.mkdir(parents=True)
        # 同居 PDF（broadcast の PDF 化成果物）
        (tmp_path / MINUTES_RELDIR / f"{Path(_OLD_NAME).stem}.pdf").write_bytes(b"%PDF-1.4\n")

    def test_renames_md_and_follows_up(self, tmp_path: Path):
        target = _project(tmp_path)
        self._seed_downstream(tmp_path)

        result = rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)

        assert result.new_rel == _rel(_NEW_NAME)
        assert result.warnings == []
        assert [item.split(":", 1)[0] for item in result.followups] == [
            "PDF",
            "session フォルダ",
            "post-meeting sidecar",
        ]
        # (a) .md
        assert not target.exists()
        assert (tmp_path / MINUTES_RELDIR / _NEW_NAME).read_text(encoding="utf-8") == _BODY
        # (b) 録音 sidecar の minutes_rel（放置すると「未議事録」に逆戻りする）
        sidecar = json.loads(
            (tmp_path / SESSIONS_DIR / "20260723-101500" / ".post-meeting-result.json").read_text(encoding="utf-8")
        )
        assert sidecar == {"minutes_rel": _rel(_NEW_NAME), "summary_text": "要約"}
        # (c) session フォルダ名
        new_stem_dir = tmp_path / SESSIONS_DIR / Path(_NEW_NAME).stem
        assert new_stem_dir.is_dir()
        assert not (tmp_path / SESSIONS_DIR / Path(_OLD_NAME).stem).exists()
        # 同居 PDF
        assert (tmp_path / MINUTES_RELDIR / f"{Path(_NEW_NAME).stem}.pdf").is_file()
        assert not (tmp_path / MINUTES_RELDIR / f"{Path(_OLD_NAME).stem}.pdf").exists()

    def test_keeps_unrelated_references_untouched(self, tmp_path: Path):
        """他の議事録を指す sidecar は書き換えない。"""
        target = _project(tmp_path)
        other = tmp_path / SESSIONS_DIR / "20260720-090000"
        other.mkdir(parents=True)
        payload = {"minutes_rel": _rel("20260720_別の会議.md"), "summary_text": "他"}
        (other / ".post-meeting-result.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)
        assert json.loads((other / ".post-meeting-result.json").read_text(encoding="utf-8")) == payload

    def test_survives_broken_downstream_json(self, tmp_path: Path):
        """壊れた sidecar は触らず、.md のリネーム自体は成功する。"""
        target = _project(tmp_path)
        broken = tmp_path / SESSIONS_DIR / "20260723-101500"
        broken.mkdir(parents=True)
        (broken / ".post-meeting-result.json").write_text("{ not json", encoding="utf-8")
        result = rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)
        assert result.new_rel == _rel(_NEW_NAME)
        assert (broken / ".post-meeting-result.json").read_text(encoding="utf-8") == "{ not json"

    def test_keeps_pdf_when_destination_pdf_exists(self, tmp_path: Path):
        """新 stem の PDF が既に在れば PDF は動かさない（上書きしない）。"""
        target = _project(tmp_path)
        (tmp_path / MINUTES_RELDIR / f"{Path(_OLD_NAME).stem}.pdf").write_bytes(b"old")
        (tmp_path / MINUTES_RELDIR / f"{Path(_NEW_NAME).stem}.pdf").write_bytes(b"new")
        rename_minutes(tmp_path, current=target, new_name=_NEW_NAME)
        assert (tmp_path / MINUTES_RELDIR / f"{Path(_NEW_NAME).stem}.pdf").read_bytes() == b"new"
        assert (tmp_path / MINUTES_RELDIR / f"{Path(_OLD_NAME).stem}.pdf").read_bytes() == b"old"


class TestSidecarNameContract:
    """sidecar のファイル名は post_meeting 側が正典。値のドリフトをここで塞ぐ。"""

    def test_matches_post_meeting_sidecar_name(self, tmp_path: Path):
        from doggies.commands.shepherd.minutes_rename import _SIDECAR_NAME
        from doggies.commands.shepherd.post_meeting import _minutes_sidecar_path

        assert _minutes_sidecar_path(tmp_path).name == _SIDECAR_NAME


class TestRenameTool:
    """MCP tool の契約: 引数は ``new_name`` のみ。対象は共有ハンドルが決める。"""

    def _handler(self, project_dir: Path, target: MinutesTarget):
        tools = build_minutes_tools(project_dir, target)
        assert len(tools) == 1, "tool は 1 つだけ（リネーム以外の穴を開けない）"
        return tools[0].handler

    def test_renames_and_advances_shared_handle(self, tmp_path: Path):
        target = _project(tmp_path)
        holder = MinutesTarget(target)
        response = asyncio.run(self._handler(tmp_path, holder)({"new_name": _NEW_NAME}))
        payload = json.loads(response["content"][0]["text"])
        assert payload["ok"] is True
        assert payload["minutes_path"] == _rel(_NEW_NAME)
        assert "is_error" not in response
        # 以降のターン・after スナップショットが新パスを見る。
        assert holder.path == (tmp_path / MINUTES_RELDIR / _NEW_NAME).resolve()

    def test_reports_error_without_touching_handle(self, tmp_path: Path):
        target = _project(tmp_path)
        holder = MinutesTarget(target)
        response = asyncio.run(self._handler(tmp_path, holder)({"new_name": "prefix_なし.md"}))
        payload = json.loads(response["content"][0]["text"])
        assert response["is_error"] is True
        assert payload["ok"] is False
        assert "YYYYMMDD" in payload["error"]
        assert holder.path == target
