"""``shepherd correct`` の unit test（#1277 の実装 / #1382 の書き込み検証）。

実 LLM を呼ぶ経路は fake backend（``resolve_backend`` 差し替え）で決定論化する。
検証の柱は 4 つ:

- stage 定義の不変則: Edit / Write を持ち（議事録の更新）、Bash を持たない
- ``--minutes-path`` の境界: ``1_Communication/Minutes/`` 配下の実在ファイルだけを受ける
- 議事録前置の gating（reframe #1172 / husky #1156 と同型）: 本文を前置するのは対話開始
  ターンのみ。**対象のパスは resume ターンにも毎回前置する**（#1998）
- 対象の機構的な限定（#1998）: ``write_gate`` が Edit / Write を対象 1 本へ閉じ、リネーム後は
  新パスへ追随する。対象外が実際に書き換わったら ``minutes_offtarget_write`` を error で残す
- 書き込み検証（#1382）: ``turn_completed`` の ``minutes_changed`` が、応答本文の
  言い分ではなくターン前後の FS 差分を表すこと。同内容の書き戻しは「変更なし」
- リネーム（#1463）: 議事録リネームの MCP tool が stage に載り、リネームしたターンは
  ``minutes_path`` に新パスを返し、内容が変わらなくても「更新」として扱われること

ターン実行の共有ランナー（``edit_turn``、#1872）へ載せ替えた後も上記が全件通ることで、
抽出が挙動を変えていないことを担保する。backend 差し替え・指紋の失敗注入は共有ランナー側
（``edit_turn.resolve_backend`` / ``edit_turn.fingerprint``）に対して行う。
"""

from __future__ import annotations

import contextlib
import json
import unicodedata
from io import StringIO
from pathlib import Path
from typing import Literal

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands import edit_turn
from doggies.commands.shepherd import correct as correct_module
from doggies.commands.shepherd import stages
from doggies.paths import CORRECTION_INFLIGHT_DIR
from doggies.services import confinement
from doggies.commands.shepherd.correct import (
    OFFTARGET_WRITE_DENY_REASON,
    _build_turn_prompt,
    _CorrectStageContext,
    _MinutesWriteGate,
    run_correct,
)
from doggies.commands.shepherd.minutes_rename import MinutesRenameError, validate_new_name
from doggies.commands.shepherd.minutes_tools import (
    MINUTES_SERVER_KEY,
    MinutesTarget,
    build_minutes_tools,
)
from doggies.domain.common.ports import TurnResult
from doggies.services.inflight import write_marker
from doggies.services.runlog import current_runlog
from doggies.utils.object_id import new_id
from tests.commands.conftest import MissingResumeSDKClient

# 移行前（#1873 以前）の時刻なし形式。既存ファイルの名前は検証対象ではないので、
# correct はこの形式を今まで通り開いて編集できなければならない。
_MINUTES_NAME = "20260723_テスト会議.md"
_MINUTES_REL = f"1_Communication/Minutes/{_MINUTES_NAME}"
_ORIGINAL_BODY = "# テスト会議\n\n**参加者**: 未特定\n"


def _write_minutes(project_dir: Path, body: str = _ORIGINAL_BODY) -> Path:
    target = project_dir / "1_Communication" / "Minutes" / _MINUTES_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class _FakeBackend:
    """受け取った prompt を記録し、任意でファイルを書き換えてから完走する fake backend。

    ``writes`` に文字列を渡すと、ターン中にモデルが Edit した状況を再現する（``turn``
    の中で書くことで、correct の before/after スナップショットが正しく前後を挟んで
    いるかも同時に検証できる）。``renames_to`` を渡すと、ターン中にモデルが
    ``rename_minutes`` tool を呼んだ状況を再現する（実 tool handler を通す。#1463）。
    """

    def __init__(
        self,
        *,
        target: Path | None = None,
        writes: str | None = None,
        renames_to: str | None = None,
    ) -> None:
        self.received_prompt: str | None = None
        self.ctx: _CorrectStageContext | None = None
        self.rename_response: dict | None = None
        self._target = target
        self._writes = writes
        self._renames_to = renames_to

    async def __aenter__(self) -> "_FakeBackend":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.received_prompt = prompt
        if self._writes is not None and self._target is not None:
            self._target.write_text(self._writes, encoding="utf-8")
        if self._renames_to is not None:
            assert self.ctx is not None, "ctx を捕まえていない（_run が resolve_backend で渡す）"
            handler = build_minutes_tools(Path(self.ctx.cwd()), self.ctx._target)[0].handler
            self.rename_response = await handler({"new_name": self._renames_to})
        # 応答本文は常に「更新しました」と主張する。minutes_changed が本文ではなく
        # FS を見ていることを、この嘘つき backend で担保する（#1382）。
        return TurnResult(text="更新しました", session_id="sess-out")


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    prompt: str = "参加者を直して",
    resume: str | None = None,
    backend: _FakeBackend | None = None,
    claude_auth: bool = True,
) -> tuple[list[dict], _FakeBackend]:
    """``run_correct`` を ``--json`` で回し、emit された envelope 一覧を返す。"""
    be = backend if backend is not None else _FakeBackend()

    def _resolve(spec: object, *, ctx: _CorrectStageContext, backend_name: str) -> _FakeBackend:
        # ctx は tool（リネーム）経路のテストが対象ハンドルを掴むために保持する。
        be.ctx = ctx
        return be

    monkeypatch.setattr(edit_turn, "resolve_backend", _resolve)
    # 長命トークン未設定の予告（#1976）は host env を見るので、既定では「設定済み」に固定して
    # wire 契約の検証を hermetic に保つ。未設定側の発火は TestAuthPreflight が別に押さえる。
    if claude_auth:
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-dummy")
    else:
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)
    # 本テスト群が見るのは **confined 子の中の挙動**（in-process のターン実行）。#1662 で
    # ``run_correct`` の入口に ``reexec_confined`` が入ったので、sentinel を立てて「既に
    # confined の中」にしないと host 経路として実 sandbox を起動しにいく。confined 化そのものは
    # ``TestConfinedReexec`` が別に検査する。
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    out = StringIO()
    with contextlib.redirect_stdout(out):
        run_correct(str(tmp_path), prompt, resume, minutes_path=_MINUTES_REL, json_output=True)
    events = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    return events, be


def _runlog_records(tmp_path: Path) -> list[dict]:
    """当該 run の ``events.jsonl`` を読む（run は 1 実行 = 1 ディレクトリ）。"""
    runlog_dirs = sorted((project_logs(tmp_path) / "shepherd").glob("*-correct"))
    assert len(runlog_dirs) == 1
    return [
        json.loads(line)
        for line in (runlog_dirs[0] / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _runlog_summary(tmp_path: Path) -> dict:
    """当該 run の ``summary.json`` を読む（``mark_failed`` はイベントではなくここへ畳む）。"""
    runlog_dirs = sorted((project_logs(tmp_path) / "shepherd").glob("*-correct"))
    assert len(runlog_dirs) == 1
    return json.loads((runlog_dirs[0] / "summary.json").read_text(encoding="utf-8"))


def _turn_completed(events: list[dict]) -> dict:
    completed = [e for e in events if e["event"] == "turn_completed"]
    assert len(completed) == 1, f"turn_completed が 1 件でない: {[e['event'] for e in events]}"
    return completed[0]["payload"]


class TestStageSpecInvariants:
    def test_stage_allows_file_edit_tools(self):
        """議事録本文をモデルが直接更新するため Edit / Write を持つ。"""
        assert {"Edit", "Write"} <= set(stages.SHEPHERD_CORRECT.allowed_tools)

    def test_stage_has_no_bash(self):
        assert "Bash" not in stages.SHEPHERD_CORRECT.allowed_tools

    def test_stage_requires_file_write(self):
        assert stages.SHEPHERD_CORRECT.requires_file_write is True

    def test_stage_requires_custom_tools(self):
        """リネームは in-process MCP tool で実現するため、host できない backend を弾く（#1463）。"""
        assert stages.SHEPHERD_CORRECT.requires_custom_tools is True

    def test_stage_supports_both_backends(self):
        assert stages.SHEPHERD_CORRECT.models.claude
        assert stages.SHEPHERD_CORRECT.models.codex == "gpt-6.1-sol"


class TestCorrectStageContext:
    def _ctx(self, *, resume: str | None = None) -> _CorrectStageContext:
        return _CorrectStageContext(
            cwd=Path("/tmp/project"),
            backend_name="claude",
            resume_session_id=resume,
            target=MinutesTarget(Path("/tmp/project") / _MINUTES_REL),
        )

    def test_extra_args_forwards_resume(self):
        assert self._ctx(resume="sess-abc").resume_session_id() == "sess-abc"

    def test_extra_args_omits_resume_when_unset(self):
        args = self._ctx().extra_args()
        assert "resume" not in args
        assert "debug-file" not in args

    def test_no_structured_output(self):
        """対話応答は自由文なので output_schema を要求しない。"""
        assert self._ctx().output_schema() is None

    def test_exposes_rename_tool(self):
        """リネーム tool が allow-list に載り、in-process MCP server が渡る（#1463 / AC-6）。"""
        ctx = self._ctx()
        assert ctx.memory_access() == "write"
        assert {item.server for item in ctx.custom_tools()} == {MINUTES_SERVER_KEY}
        assert {item.name for item in ctx.custom_tools()} == {"rename_minutes"}

    def test_keeps_bash_denied(self):
        """tool を足しても Bash は開かない（no_bash の保証は不変）。"""
        ctx = self._ctx()
        assert "Bash" not in ctx.allowed_tools()
        assert ctx.permission_policy().evaluate_bash("mv a b") == "deny"


class TestMinutesPathBoundary:
    """``--minutes-path`` は ``1_Communication/Minutes/`` 配下の実在ファイルのみ受ける（AC-3）。"""

    def test_rejects_path_outside_minutes_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        (tmp_path / "0_KeyContext").mkdir()
        (tmp_path / "0_KeyContext" / "charter.md").write_text("問い: X", encoding="utf-8")
        monkeypatch.setattr(edit_turn, "resolve_backend", lambda spec, *, ctx, backend_name: _FakeBackend())
        with pytest.raises(SystemExit) as exc:
            run_correct(str(tmp_path), "直して", None, minutes_path="0_KeyContext/charter.md", json_output=True)
        assert exc.value.code == 1

    def test_rejects_path_traversal(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        monkeypatch.setattr(edit_turn, "resolve_backend", lambda spec, *, ctx, backend_name: _FakeBackend())
        with pytest.raises(SystemExit) as exc:
            run_correct(
                str(tmp_path),
                "直して",
                None,
                minutes_path="1_Communication/Minutes/../../../etc/hosts",
                json_output=True,
            )
        assert exc.value.code == 1

    def test_rejects_missing_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        (tmp_path / "1_Communication" / "Minutes").mkdir(parents=True)
        monkeypatch.setattr(edit_turn, "resolve_backend", lambda spec, *, ctx, backend_name: _FakeBackend())
        with pytest.raises(SystemExit) as exc:
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)
        assert exc.value.code == 1


class TestLegacyMinutesName:
    """時刻を持たない移行前の議事録も、従来どおり対象として解決・編集できる（#1873）。

    ``rename_minutes`` が締めたのは**リネーム先**の名前の規則で、既に在るファイルの名前は
    検証しない。旧形式の議事録が開けなくなる回帰をここで止める。
    """

    def test_resolves_and_edits_minutes_without_time_prefix(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        # 前提: この名前は「リネーム先」としてなら弾かれる。それでも既存ファイルとしては開ける。
        with pytest.raises(MinutesRenameError):
            validate_new_name(_MINUTES_NAME)
        target = _write_minutes(tmp_path)
        edited = "# テスト会議\n\n**参加者**: 星野\n"
        backend = _FakeBackend(target=target, writes=edited)
        events, _ = _run(tmp_path, monkeypatch, prompt="参加者を直して", backend=backend)
        payload = _turn_completed(events)
        assert payload["minutes_path"] == _MINUTES_REL
        assert payload["minutes_changed"] is True
        assert target.read_text(encoding="utf-8") == edited


class TestSessionTitle:
    """#1963 AC-11: correct のタイトルは対象議事録から決定論で付き、LLM を呼ばない。"""

    def test_first_turn_is_titled_from_the_minutes_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        events, _ = _run(tmp_path, monkeypatch)
        names = [e["event"] for e in events]
        assert names.index("session_titled") == names.index("session_started") + 1
        assert names.index("session_titled") < names.index("turn_completed")
        (titled,) = [e for e in events if e["event"] == "session_titled"]
        assert titled["payload"]["title"] == f"議事録メンテ: {Path(_MINUTES_REL).name}"
        # LLM は呼ばない: turn_metrics は本体ターンの 1 件だけ
        assert [r["stage"] for r in _runlog_records(tmp_path) if r["event"] == "turn_metrics"] == ["correct"]

    def test_resume_turn_is_not_titled(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        events, _ = _run(tmp_path, monkeypatch, resume="sess-in")
        assert "session_titled" not in [e["event"] for e in events]


class TestMinutesContextInjection:
    """本文は対話開始ターンだけ・対象パスは毎ターン前置する（#1998 AC-3）。"""

    def test_first_turn_prepends_target_minutes(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        _, be = _run(tmp_path, monkeypatch, prompt="参加者を直して", resume=None)
        assert be.received_prompt is not None
        assert be.received_prompt.startswith(f"# 対象の議事録（{_MINUTES_REL}）")
        assert "**参加者**: 未特定" in be.received_prompt
        assert be.received_prompt.endswith("参加者を直して")

    def test_resume_turn_still_names_the_target(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """AC-3: resume ターンにも対象パスの 1 行は載る（本文は載せない）。

        以前は生 prompt をそのまま渡していたため、依頼文に別の会議名・日付が出てくると
        モデルが Glob で別の議事録を選ぶのを止めるものが無かった（#1998 の現象）。
        """
        _write_minutes(tmp_path)
        _, be = _run(tmp_path, monkeypatch, prompt="もう一箇所直して", resume="sess-1")
        assert be.received_prompt is not None
        assert be.received_prompt.startswith(f"# 対象の議事録（{_MINUTES_REL}）")
        assert be.received_prompt.endswith("もう一箇所直して")
        # 本文（議事録の中身）は積み直さない — session が保持している。
        assert "**参加者**: 未特定" not in be.received_prompt

    def test_first_turn_fails_when_the_target_cannot_be_read(self, tmp_path: Path):
        """AC-4: 本文が読めないなら生 prompt へ degrade せず失敗させる（#1998）。

        degrade していた頃は、stage の「前置が無い場合は Read で確かめてから作業する」と
        噛み合って**モデルが自分で議事録を探す**経路になっていた。対象が読めないなら
        「探させる」のではなく失敗させるのが正しい。
        """
        target = _write_minutes(tmp_path)
        target.unlink()
        with pytest.raises(OSError):
            _build_turn_prompt("直して", target, tmp_path, None)

    def test_resume_turn_does_not_read_the_target(self, tmp_path: Path):
        """resume ターンは本文を読まないので、対象が消えていても前置だけは成立する。"""
        target = _write_minutes(tmp_path)
        target.unlink()
        assert _build_turn_prompt("直して", target, tmp_path, "sess-1").startswith(f"# 対象の議事録（{_MINUTES_REL}）")


_ID = new_id("minutes")
_OTHER_ID = new_id("minutes")


def _tag(*lines: str) -> str:
    return "---\n" + "".join(line + "\n" for line in lines) + "---\n" + _ORIGINAL_BODY


_TITLE = 'title: "テスト会議"'
_DATE = 'date: "2026-07-23T10:15:00"'
_TAGGED = _tag(f'id: "{_ID}"', _TITLE, _DATE)
_EDITED = 'participants: ["星野"]'


def _restored_records(project: Path) -> list[dict]:
    return [r for r in _runlog_records(project) if r["event"] == "minutes_id_restored"]


class TestMinutesIdIsKept:
    """Issue #92 AC-4: ID のある議事録を訂正の段で作り直しても、ID は変わらない（機械が共有の replace_id で戻す）。"""

    @pytest.mark.parametrize(
        ("rewritten", "change"),
        [
            # LLM が全文を書き直して ID を別の議事録の ID に変えた
            (_tag(f'id: "{_OTHER_ID}"', _TITLE, _DATE, _EDITED), "changed"),
            # LLM が ID を形の違う値に変えた（YAML のブロック形で書いた Property も読める）
            (_tag("id: minutes_x", _TITLE, _DATE, "participants:", "- 星野"), "changed"),
            # LLM がタグから ID を消した
            (_tag(_TITLE, _DATE, _EDITED), "removed"),
        ],
        ids=["other_id", "bad_id", "removed"],
    )
    def test_id_is_restored_and_other_edits_are_kept(self, tmp_path, monkeypatch, rewritten, change):
        target = _write_minutes(tmp_path, _TAGGED)
        events, _ = _run(tmp_path, monkeypatch, backend=_FakeBackend(target=target, writes=rewritten))
        # タグは型の定義の順に書き直され、LLM が直した参加者と本文はそのまま
        assert target.read_text(encoding="utf-8") == _tag(f'id: "{_ID}"', _TITLE, _DATE, _EDITED)
        assert _turn_completed(events)["minutes_changed"] is True
        restored = _restored_records(tmp_path)
        assert len(restored) == 1 and restored[0]["level"] == "warn"
        assert restored[0]["payload"] == {"restored": True, "change": change, "minutes_path": _MINUTES_REL}
        assert _ID not in json.dumps(restored[0], ensure_ascii=False)

    @pytest.mark.parametrize(
        ("rewritten", "reason", "location"),
        [
            # タグごと消された（先頭の塊が無い）。ID だけのタグは作らない
            ("# テスト会議\n\n**参加者**: 星野\n", "no_tag", None),
            # ID のほかが型の定義に合わない（話題 6 つ）
            (_tag(f'id: "{_OTHER_ID}"', _TITLE, 'topics: ["a", "b", "c", "d", "e", "f"]'), "too_many", "topics"),
        ],
        ids=["no_tag", "other_property"],
    )
    def test_unrestorable_tag_is_left_and_named(self, tmp_path, monkeypatch, rewritten, reason, location):
        target = _write_minutes(tmp_path, _TAGGED)
        _run(tmp_path, monkeypatch, backend=_FakeBackend(target=target, writes=rewritten))
        assert target.read_text(encoding="utf-8") == rewritten
        (record,) = _restored_records(tmp_path)
        assert record["level"] == "warn"
        assert record["payload"] == {
            "restored": False,
            "change": "removed" if reason == "no_tag" else "changed",
            "reason": reason,
            "location": location,
            "minutes_path": _MINUTES_REL,
        }

    def test_editing_only_other_properties_records_nothing(self, tmp_path, monkeypatch):
        target = _write_minutes(tmp_path, _TAGGED)
        edited = _tag(f'id: "{_ID}"', _TITLE, _DATE, 'topics: ["予算"]')
        _run(tmp_path, monkeypatch, backend=_FakeBackend(target=target, writes=edited))
        assert target.read_text(encoding="utf-8") == edited
        assert not _restored_records(tmp_path)

    def test_minutes_without_id_are_left_alone(self, tmp_path, monkeypatch):
        """ID の無い議事録（タグなし）には ID を足さない（付けるのは Doberman の整備）。"""
        target = _write_minutes(tmp_path)
        _run(tmp_path, monkeypatch, backend=_FakeBackend(target=target, writes="# テスト会議\n\n**参加者**: 星野\n"))
        assert target.read_text(encoding="utf-8") == "# テスト会議\n\n**参加者**: 星野\n"
        assert not _restored_records(tmp_path)


class TestMinutesChangeDetection:
    """``minutes_changed`` は応答本文ではなくターン前後の FS 差分を表す（#1382 / AC-1・AC-2）。"""

    def test_reports_changed_when_backend_writes(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        target = _write_minutes(tmp_path)
        backend = _FakeBackend(target=target, writes="# テスト会議\n\n**参加者**: 星野\n")
        events, _ = _run(tmp_path, monkeypatch, backend=backend)
        payload = _turn_completed(events)
        assert payload["minutes_changed"] is True
        assert payload["minutes_path"] == _MINUTES_REL

    def test_reports_unchanged_when_backend_writes_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """応答本文が「更新しました」でも、ファイルが無傷なら false（今回の主眼）。"""
        _write_minutes(tmp_path)
        events, _ = _run(tmp_path, monkeypatch)
        payload = _turn_completed(events)
        assert payload["minutes_changed"] is False
        assert payload["text"] == "更新しました"

    def test_reports_unchanged_on_identical_rewrite(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """同内容の書き戻し（mtime だけ動く）を更新と誤検知しない。"""
        target = _write_minutes(tmp_path)
        backend = _FakeBackend(target=target, writes=_ORIGINAL_BODY)
        events, _ = _run(tmp_path, monkeypatch, backend=backend)
        assert _turn_completed(events)["minutes_changed"] is False

    def test_reports_unknown_when_snapshot_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """読み取りに失敗したら false ではなく null（判定不能）を返す。"""
        _write_minutes(tmp_path)
        monkeypatch.setattr(edit_turn, "fingerprint", lambda _path: None)
        events, _ = _run(tmp_path, monkeypatch)
        assert _turn_completed(events)["minutes_changed"] is None

    def test_reports_changed_on_rename_without_content_change(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """リネームは内容が変わらなくても「更新」。false だと成功が失敗と区別できない（#1463）。"""
        _write_minutes(tmp_path)
        new_name = "20260723_1015_テスト会議_改題.md"
        backend = _FakeBackend(renames_to=new_name)
        events, be = _run(tmp_path, monkeypatch, prompt=f"ファイル名を {new_name} にして", backend=backend)
        payload = _turn_completed(events)
        assert payload["minutes_changed"] is True
        assert payload["minutes_path"] == f"1_Communication/Minutes/{new_name}"
        assert be.rename_response is not None and "is_error" not in be.rename_response
        assert (tmp_path / "1_Communication" / "Minutes" / new_name).is_file()
        assert not (tmp_path / "1_Communication" / "Minutes" / _MINUTES_NAME).exists()

    def test_rejected_rename_keeps_original_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """規則違反のリネームは tool が拒否し、対象パスも変更なし判定も元のまま。"""
        _write_minutes(tmp_path)
        backend = _FakeBackend(renames_to="日付prefixなし.md")
        events, be = _run(tmp_path, monkeypatch, backend=backend)
        payload = _turn_completed(events)
        assert payload["minutes_path"] == _MINUTES_REL
        assert payload["minutes_changed"] is False
        assert be.rename_response is not None and be.rename_response["is_error"] is True

    def test_runlog_records_rename(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """リネームの from / to を events.jsonl から追える（#1463）。"""
        _write_minutes(tmp_path)
        new_name = "20260723_1015_テスト会議_改題.md"
        _run(tmp_path, monkeypatch, backend=_FakeBackend(renames_to=new_name))
        renamed = [r for r in _runlog_records(tmp_path) if r["event"] == "minutes_renamed"]
        assert len(renamed) == 1
        assert renamed[0]["payload"] == {"from": _MINUTES_REL, "to": f"1_Communication/Minutes/{new_name}"}

    def test_runlog_records_minutes_changed(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """events.jsonl だけで「更新されたか」を後から追えること。"""
        target = _write_minutes(tmp_path)
        backend = _FakeBackend(target=target, writes="# テスト会議\n\n**参加者**: 星野\n")
        _run(tmp_path, monkeypatch, backend=backend)
        changed = [r for r in _runlog_records(tmp_path) if r["event"] == "minutes_changed"]
        assert len(changed) == 1
        assert changed[0]["payload"] == {"minutes_path": _MINUTES_REL, "changed": True}


class TestConfinedReexec:
    """``run_correct`` が confined 経路を通ること（#1662）。

    上の各テストは sentinel を立てて「confined 子の中」を模しているので、**host 経路の分岐は
    誰も見ていない**。ここがその穴を塞ぐ。
    """

    def _spy(self, monkeypatch) -> list[dict]:
        calls: list[dict] = []

        def _fake_reexec(argv, **kwargs):
            calls.append({"argv": argv, **kwargs})
            # 本物と同じ分岐を模す: confined の中なら None（呼び出し側は in-process へ落ちる）。
            # ここを常に 0 にすると sentinel を立てたテストまで再実行扱いになる。
            return None if confinement.is_confined() else 0

        monkeypatch.setattr(correct_module.confinement, "reexec_confined", _fake_reexec)
        return calls

    def test_host_path_reexecs_into_confinement(self, tmp_path, monkeypatch):
        """host 経路では自分を confined 再実行し、その exit code で終える（AC-3）。"""
        _write_minutes(tmp_path)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit) as exc:
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)

        assert exc.value.code == 0
        assert len(calls) == 1, "confined 再実行が 1 回だけ走ること"

    def test_project_is_passed_as_placeholder_not_a_host_path(self, tmp_path, monkeypatch):
        """argv には ``PROJECT_PLACEHOLDER`` を焼く（host の綴りを子へ渡さない）。"""
        _write_minutes(tmp_path)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)

        argv = calls[0]["argv"]
        assert confinement.PROJECT_PLACEHOLDER in argv
        assert str(tmp_path) not in argv, "host の絶対パスが argv に漏れている"
        assert calls[0]["project_dir"] == tmp_path.resolve()

    def test_minutes_path_is_project_relative(self, tmp_path, monkeypatch):
        """``--minutes-path`` は project 相対で渡す（enforcement が別綴りで見せても壊れない）。"""
        _write_minutes(tmp_path)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)

        argv = calls[0]["argv"]
        assert argv[argv.index("--minutes-path") + 1] == _MINUTES_REL

    def test_conversation_id_is_stable_across_turns(self, tmp_path, monkeypatch):
        """会話 ID は **1 ターン目から全ターンで同じ**（#1662 の核心。AC-6）。

        実装中に ``conversation_id=resume_session_id`` として実測で落ちた（``No conversation
        found with session ID``）。1 ターン目はそれが ``None`` なので state が run ごとの
        session tmp へ書かれて破棄され、2 ターン目が引くディレクトリは空になる —
        **保存する場所と探す場所が一致しない**。ここはその回帰を止める。
        """
        _write_minutes(tmp_path)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)
        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "続けて", "sess-1", minutes_path=_MINUTES_REL, json_output=True)

        first, second = calls[0]["conversation_id"], calls[1]["conversation_id"]
        assert first == second, "ターンをまたいで会話 ID が変わっている（session state を失う）"
        assert first is not None, "1 ターン目にも会話 ID が要る（その state を 2 ターン目が読む）"
        assert "sess-1" not in first, "resume 先を会話 ID にしてはならない（1 ターン目は None になる）"

    def test_conversation_id_distinguishes_minutes_files(self, tmp_path, monkeypatch):
        """議事録が違えば別の会話（desktop は議事録ごとに 1 会話を開く）。"""
        _write_minutes(tmp_path)
        other = tmp_path / "1_Communication" / "Minutes" / "20260101_別件.md"
        other.write_text("# 別件\n", encoding="utf-8")
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)
        with pytest.raises(SystemExit):
            run_correct(
                str(tmp_path),
                "直して",
                None,
                minutes_path="1_Communication/Minutes/20260101_別件.md",
                json_output=True,
            )

        assert calls[0]["conversation_id"] != calls[1]["conversation_id"]

    def test_conversation_id_survives_a_rename(self, tmp_path, monkeypatch):
        """AC-7: ``--conversation-key`` を渡せば、リネームを挟んでも会話 ID が変わらない（#1998）。

        会話 ID を議事録の相対パスから作っていた頃は、リネーム（#1463）で session tmp が
        別ディレクトリになり、desktop が保持している session_id の ``--resume`` が
        ``No conversation found with session ID`` で落ちていた（以降そのの会話の全ターンが失敗）。
        desktop は ``chatKey``（開いた時点の相対パス）という不変値を持っているので、それを受ける。
        """
        _write_minutes(tmp_path)
        renamed = tmp_path / "1_Communication" / "Minutes" / "20260723_1400_テスト会議.md"
        renamed.write_text(_ORIGINAL_BODY, encoding="utf-8")
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(
                str(tmp_path),
                "直して",
                None,
                minutes_path=_MINUTES_REL,
                conversation_key=_MINUTES_REL,
                json_output=True,
            )
        # 2 ターン目は「リネーム後の新パス」が対象。会話 ID は chatKey のままなので変わらない。
        with pytest.raises(SystemExit):
            run_correct(
                str(tmp_path),
                "続けて",
                "sess-1",
                minutes_path="1_Communication/Minutes/20260723_1400_テスト会議.md",
                conversation_key=_MINUTES_REL,
                json_output=True,
            )

        assert calls[0]["conversation_id"] == calls[1]["conversation_id"]
        argv = calls[1]["argv"]
        assert argv[argv.index("--conversation-key") + 1] == _MINUTES_REL
        # 対象そのものは新パスで渡る（gate と前置が見るのはこちら）。
        assert argv[argv.index("--minutes-path") + 1] == "1_Communication/Minutes/20260723_1400_テスト会議.md"

    def test_conversation_key_defaults_to_the_minutes_path(self, tmp_path, monkeypatch):
        """未指定（CLI 直叩き・旧 desktop）は従来どおり相対パスへ倒す。"""
        _write_minutes(tmp_path)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        calls = self._spy(monkeypatch)

        with pytest.raises(SystemExit):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)

        argv = calls[0]["argv"]
        assert argv[argv.index("--conversation-key") + 1] == _MINUTES_REL

    def test_confined_child_runs_in_process(self, tmp_path, monkeypatch):
        """confined の中では再実行せず in-process で走る（無限再帰しない）。"""
        _write_minutes(tmp_path)
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        self._spy(monkeypatch)
        be = _FakeBackend()
        monkeypatch.setattr(edit_turn, "resolve_backend", lambda *a, **k: be)

        out = StringIO()
        with contextlib.redirect_stdout(out):
            run_correct(str(tmp_path), "直して", None, minutes_path=_MINUTES_REL, json_output=True)

        # sentinel が立っていても reexec_confined 自体は呼ばれる（中で None を返す）。
        # ここで見たいのは「in-process のターンが実際に走った」こと。
        assert be.received_prompt is not None, "confined 子の中でターンが走っていない"


class TestMinutesWriteGate:
    """Edit / Write を対象議事録 1 本へ閉じる ``write_gate``（#1998 AC-1・AC-2）。

    stage .md の「対象以外を書かない」は自然言語の行動規則で enforcement が無く、OS ネイティブ
    confinement の粒度はプロジェクト dir 単位（#980）なので、プロジェクト内の他の議事録は
    全部書けた。``rename_minutes`` が閉包で得ている強度（``minutes_tools.py`` の不変則）を
    Edit / Write にも与えるのがこの gate である。
    """

    def _gate(self, tmp_path: Path, *, resume: str | None = None) -> tuple[_CorrectStageContext, MinutesTarget, Path]:
        target = _write_minutes(tmp_path)
        holder = MinutesTarget(target)
        ctx = _CorrectStageContext(cwd=tmp_path, backend_name="claude", resume_session_id=resume, target=holder)
        return ctx, holder, target

    def test_writing_the_target_is_allowed(self, tmp_path: Path):
        ctx, _, target = self._gate(tmp_path)
        assert ctx.write_gate("Edit", {"file_path": str(target)}) is None

    def test_relative_path_to_the_target_is_allowed(self, tmp_path: Path):
        """cwd 相対で来ても対象と同一なら通す（SDK は絶対パスを要求するが縛らない）。"""
        ctx, _, _ = self._gate(tmp_path)
        assert ctx.write_gate("Write", {"file_path": _MINUTES_REL}) is None

    def test_writing_another_minutes_is_denied(self, tmp_path: Path):
        """AC-1: 対象外の議事録への書き込みは機械ラベル付きで拒否される。"""
        ctx, _, _ = self._gate(tmp_path)
        other = tmp_path / "1_Communication" / "Minutes" / "20260101_別件.md"
        other.write_text("# 別件\n", encoding="utf-8")

        denial = ctx.write_gate("Edit", {"file_path": str(other)})

        assert denial is not None
        assert denial.reason == OFFTARGET_WRITE_DENY_REASON
        assert "20260101_別件.md" in denial.detail
        assert _MINUTES_REL in denial.detail
        # 「別のファイルを作って回避しない」を明示する。
        assert "回避してはならない" in denial.detail

    def test_writing_the_charter_is_denied(self, tmp_path: Path):
        """議事録以外（charter・成果物）も対象外なので拒否する。"""
        ctx, _, _ = self._gate(tmp_path)
        denial = ctx.write_gate("Write", {"file_path": "0_KeyContext/charter.md"})
        assert denial is not None and denial.reason == OFFTARGET_WRITE_DENY_REASON

    def test_reads_are_not_gated(self, tmp_path: Path):
        """読み取りは縛らない — 他の議事録を参考に読むのは正当な作業。"""
        ctx, _, _ = self._gate(tmp_path)
        assert ctx.write_gate("Read", {"file_path": "1_Communication/Minutes/20260101_別件.md"}) is None
        assert ctx.write_gate("Grep", {"path": "1_Communication"}) is None

    def test_rename_tool_is_not_gated(self, tmp_path: Path):
        """``rename_minutes`` は対象を引数に取らない（handler が閉包で持つ）ので通す。"""
        ctx, _, _ = self._gate(tmp_path)
        assert ctx.write_gate("rename_minutes", {"new_name": "20260723_1400_テスト会議.md"}) is None

    def test_missing_path_is_denied_not_allowed(self, tmp_path: Path):
        """判定不能を許可に倒さない（fail-closed）。"""
        ctx, _, _ = self._gate(tmp_path)
        denial = ctx.write_gate("Edit", {})
        assert denial is not None and denial.reason == OFFTARGET_WRITE_DENY_REASON

    def test_gate_follows_the_target_across_a_rename(self, tmp_path: Path):
        """AC-2: リネーム後は新パスが許可され、旧パスは拒否される。"""
        ctx, holder, target = self._gate(tmp_path)
        renamed = target.with_name("20260723_1400_テスト会議.md")
        target.rename(renamed)
        holder.path = renamed

        assert ctx.write_gate("Edit", {"file_path": str(renamed)}) is None
        denial = ctx.write_gate("Edit", {"file_path": str(target)})
        assert denial is not None and denial.reason == OFFTARGET_WRITE_DENY_REASON


_Form = Literal["NFC", "NFD"]


class TestMinutesWriteGateUnicodeNormalization:
    """案件フォルダと ``file_path`` で NFC / NFD が食い違っても同じ議事録なら書ける（#3491）。

    OneDrive 配下の案件パスはディスク上 NFD、モデルが渡すパスは NFC になる。ファイルは作らず
    文字列のパスで gate を呼ぶので、ファイルシステムの正規化挙動（Linux CI）に依存しない。
    """

    _ANCESTOR = "OneDrive-SharedLibraries-サンプル組織"
    _OTHER_NAME = "20260101_別件ミーティング.md"

    def _project(self, tmp_path: Path, form: _Form) -> Path:
        return tmp_path / unicodedata.normalize(form, self._ANCESTOR) / "dev_x"

    def _gate(self, tmp_path: Path, form: _Form) -> tuple[_MinutesWriteGate, MinutesTarget]:
        project_dir = self._project(tmp_path, form)
        holder = MinutesTarget(project_dir / _MINUTES_REL)
        return _MinutesWriteGate(holder, project_dir=project_dir), holder

    def test_forms_really_differ(self):
        """前提: NFC と NFD は文字列として別物（でなければ以下のテストは無意味）。"""
        assert unicodedata.normalize("NFC", self._ANCESTOR) != unicodedata.normalize("NFD", self._ANCESTOR)

    @pytest.mark.parametrize(("project_form", "path_form"), [("NFD", "NFC"), ("NFC", "NFD")])
    def test_target_in_the_other_form_is_allowed(self, tmp_path: Path, project_form: _Form, path_form: _Form):
        """AC-1・AC-2: 案件 dir と file_path の形が違っても、対象の絶対パスなら許可する。"""
        gate, _ = self._gate(tmp_path, project_form)
        path = unicodedata.normalize(path_form, str(self._project(tmp_path, path_form) / _MINUTES_REL))
        assert gate.write_gate("Edit", {"file_path": path}) is None

    @pytest.mark.parametrize("tool", ["Edit", "Write"])
    @pytest.mark.parametrize("form", ["NFC", "NFD"])
    def test_other_minutes_is_still_denied(self, tmp_path: Path, tool: str, form: _Form):
        """AC-3: 同じ Minutes/ の別の議事録は、どちらの形でも拒否する。"""
        gate, _ = self._gate(tmp_path, "NFD")
        other = self._project(tmp_path, form) / "1_Communication" / "Minutes" / self._OTHER_NAME
        path = unicodedata.normalize(form, str(other))
        denial = gate.write_gate(tool, {"file_path": path})
        assert denial is not None and denial.reason == OFFTARGET_WRITE_DENY_REASON

    @pytest.mark.parametrize("form", ["NFC", "NFD"])
    def test_gate_follows_rename_in_either_form(self, tmp_path: Path, form: _Form):
        """AC-5: 改名後は旧パスを拒否し、新パスはどちらの形でも許可する。"""
        gate, holder = self._gate(tmp_path, "NFD")
        old = holder.path
        holder.path = old.with_name("20260723_1400_テスト会議.md")

        renamed = unicodedata.normalize(form, str(holder.path))
        assert gate.write_gate("Edit", {"file_path": renamed}) is None
        denial = gate.write_gate("Edit", {"file_path": unicodedata.normalize(form, str(old))})
        assert denial is not None and denial.reason == OFFTARGET_WRITE_DENY_REASON


class TestOfftargetWriteDetection:
    """対象外の議事録が変わったターンを黙らせない（#1998 AC-5）。

    gate が入った以上ここは起きないはずだが、「無いはず」を根拠に観測を省くと破れたときに
    何も残らない（#1382 の教訓）。対象 1 本の指紋しか撮っていなかった頃は、他の議事録を
    壊したターンが「ファイルの変更はありません（未反映）」＝実行不能だったターンと同じ表示に
    なっていた。
    """

    def _other(self, tmp_path: Path, body: str = "# 別件\n") -> Path:
        other = tmp_path / "1_Communication" / "Minutes" / "20260101_別件.md"
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(body, encoding="utf-8")
        return other

    def test_clean_turn_reports_no_offtarget(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        target = _write_minutes(tmp_path)
        self._other(tmp_path)
        backend = _FakeBackend(target=target, writes="# テスト会議\n\n**参加者**: 星野\n")
        events, _ = _run(tmp_path, monkeypatch, backend=backend)
        assert _turn_completed(events)["minutes_offtarget"] == []
        assert [r for r in _runlog_records(tmp_path) if r["event"] == "minutes_offtarget_write"] == []

    def test_offtarget_write_is_recorded_as_error_and_fails_the_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """AC-5: 対象外が書き換わったら error で残り、run は failed になる。"""
        _write_minutes(tmp_path)
        other = self._other(tmp_path)
        # gate を素通りして別の議事録を書いた状況（= gate の穴）を作る。
        backend = _FakeBackend(target=other, writes="# 別件\n\n勝手に追記された\n")
        events, _ = _run(tmp_path, monkeypatch, backend=backend)

        payload = _turn_completed(events)
        assert payload["minutes_offtarget"] == ["1_Communication/Minutes/20260101_別件.md"]
        # 対象そのものは無傷なので、従来の表示だけなら「未反映」に見えてしまう。
        assert payload["minutes_changed"] is False

        records = _runlog_records(tmp_path)
        (offtarget,) = [r for r in records if r["event"] == "minutes_offtarget_write"]
        assert offtarget["level"] == "error"
        assert offtarget["payload"]["measured"] is True
        assert offtarget["payload"]["paths"] == ["1_Communication/Minutes/20260101_別件.md"]
        assert offtarget["payload"]["target"] == _MINUTES_REL
        summary = _runlog_summary(tmp_path)
        assert summary["status"] == "failed", "run が failed になっていない"
        assert [r["reason"] for r in summary["failed_reasons"]] == ["minutes_offtarget_write"]

    def test_new_minutes_created_by_the_turn_counts_as_offtarget(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """「書けないなら新しい議事録を作る」回避も対象外書き込みとして数える。"""
        _write_minutes(tmp_path)
        created = tmp_path / "1_Communication" / "Minutes" / "20260724_0900_勝手に作られた.md"
        backend = _FakeBackend(target=created, writes="# 勝手に作られた\n")
        events, _ = _run(tmp_path, monkeypatch, backend=backend)
        assert _turn_completed(events)["minutes_offtarget"] == [
            "1_Communication/Minutes/20260724_0900_勝手に作られた.md"
        ]

    def test_rename_does_not_count_as_offtarget(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """リネームは対象が動いただけ。旧パスの消滅を対象外書き込みに数えない（#1463 との両立）。"""
        target = _write_minutes(tmp_path)
        self._other(tmp_path)
        backend = _FakeBackend(target=target, renames_to="20260723_1400_テスト会議.md")
        events, _ = _run(tmp_path, monkeypatch, backend=backend)
        payload = _turn_completed(events)
        assert payload["minutes_offtarget"] == []
        assert payload["minutes_path"] == "1_Communication/Minutes/20260723_1400_テスト会議.md"


class TestInflightMarker:
    """実行中ターンのマーカー（#1302 / #1999）。

    **アプリ終了・クラッシュ・PC スリープで SIGKILL されたターンは RunLog に終了イベントを
    書けない。** ディスクに残るマーカーだけが「中断された」の証拠になり、``doctor`` はそれを
    読む。#1999 以前は correct がこれを書いていなかったため、走行中ターンが画面遷移で
    kill されても痕跡がゼロだった。
    """

    def _markers(self, tmp_path: Path) -> list[dict]:
        marker_dir = tmp_path / CORRECTION_INFLIGHT_DIR
        if not marker_dir.is_dir():
            return []
        return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(marker_dir.glob("*.json"))]

    def test_marker_is_cleared_on_success(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        _write_minutes(tmp_path)
        _run(tmp_path, monkeypatch)
        assert self._markers(tmp_path) == [], "正常完了したのにマーカーが残っている（中断と誤読される）"

    def test_marker_is_written_while_the_turn_runs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """ターン中に見えていること（= SIGKILL されれば残ること）を backend の中から観測する。"""
        _write_minutes(tmp_path)
        seen: list[list[dict]] = []

        class _PeekingBackend(_FakeBackend):
            async def turn(self, prompt: str) -> TurnResult:
                seen.append(TestInflightMarker()._markers(tmp_path))
                return await super().turn(prompt)

        _run(tmp_path, monkeypatch, prompt="ネクストラではなくNextraです", backend=_PeekingBackend())

        assert len(seen) == 1
        (marker,) = seen[0]
        assert marker["prompt"] == "ネクストラではなくNextraです"
        assert marker["resume_session_id"] is None
        assert marker["started_at"]
        # 修正中の議事録を名乗る。Doberman は議事録をしまうとき（`patrol`・`bury`）この議事録を動かさない（#3205）。
        assert marker["target"] == _MINUTES_REL
        # 完走したので後片付けされている。
        assert self._markers(tmp_path) == []

    def test_marker_is_kept_when_the_turn_fails_after_the_session_is_known(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """session_id を掴めた後の失敗はマーカーを残す（再開のとっかかりになる）。"""
        _write_minutes(tmp_path)

        class _FailingBackend(_FakeBackend):
            async def turn(self, prompt: str) -> TurnResult:
                runlog = current_runlog()
                assert runlog is not None
                runlog.event_sync("session_id", stage="correct", session_id="sess-mid")
                raise RuntimeError("boom")

        with pytest.raises(SystemExit):
            _run(tmp_path, monkeypatch, backend=_FailingBackend())

        (marker,) = self._markers(tmp_path)
        assert marker["session_id"] == "sess-mid"

    def test_marker_is_cleared_when_the_turn_fails_before_the_session_is_known(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """init 到達前の失敗は再開のとっかかりが無いので消す（husky chat と同方針）。"""
        _write_minutes(tmp_path)

        class _FailingBackend(_FakeBackend):
            async def turn(self, prompt: str) -> TurnResult:
                raise RuntimeError("boom")

        with pytest.raises(SystemExit):
            _run(tmp_path, monkeypatch, backend=_FailingBackend())

        assert self._markers(tmp_path) == []

    def test_resume_turn_clears_the_interrupted_marker_of_the_same_conversation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """再開が始まった時点で、継ぐ会話の古い中断マーカーは「未再開」ではなくなる。"""
        _write_minutes(tmp_path)
        write_marker(
            tmp_path,
            CORRECTION_INFLIGHT_DIR,
            run_id="20260101-000000-correct",
            prompt="中断された依頼",
            resume_session_id=None,
            session_id="sess-1",
        )
        assert len(self._markers(tmp_path)) == 1

        _run(tmp_path, monkeypatch, prompt="続けて", resume="sess-1")

        assert self._markers(tmp_path) == []

    def test_resume_turn_keeps_markers_of_other_conversations(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """別の会話の中断マーカーは掃除しない（他の議事録の依頼を消さない）。"""
        _write_minutes(tmp_path)
        write_marker(
            tmp_path,
            CORRECTION_INFLIGHT_DIR,
            run_id="20260101-000000-correct",
            prompt="別の会話の依頼",
            resume_session_id=None,
            session_id="sess-other",
        )

        _run(tmp_path, monkeypatch, prompt="続けて", resume="sess-1")

        (marker,) = self._markers(tmp_path)
        assert marker["session_id"] == "sess-other"


def test_missing_resume_transcript_stops_with_guidance(tmp_path, monkeypatch):
    """[LOGIC] #2610 AC-8: CLI 側の会話記録が消えた correct も同じ分類で止まる。"""
    from doggies.services.llm.backend import claude as claude_backend

    _write_minutes(tmp_path)
    monkeypatch.setattr(claude_backend, "ClaudeSDKClient", MissingResumeSDKClient)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-dummy")
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(
        edit_turn,
        "resolve_backend",
        lambda spec, *, ctx, backend_name: claude_backend.ClaudeBackend(spec=spec, ctx=ctx),
    )

    out = StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        run_correct(str(tmp_path), "続けて", "sess-gone", minutes_path=_MINUTES_REL, json_output=True)

    events = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    error = next(e for e in events if e["event"] == "error")
    assert "新しい会話を始めてください" in error["payload"]["message"]
    [missing] = [r for r in _runlog_records(tmp_path) if r["event"] == "resume_state_missing"]
    assert missing["payload"]["session_id"] == "sess-gone"
