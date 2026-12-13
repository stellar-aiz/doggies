"""セッションタイトル（``commands/chat_title.py`` / ``chat_stages.py``、#1963）の unit test。

犬非依存の機構そのものを検証する: stage 宣言の不変則（ツール無し・小モデル・codex にも
モデルがある）、生成の best-effort 契約（timeout / 例外 / 空応答は None）、構造化応答の検証、
永続化（1 run 1 ファイル）と読み側の join（最新が勝つ・壊れたファイルを飛ばす）。
verb からの配線（wire の順序・観測点の非混線）は各犬のテストが持つ。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from doggies.commands import chat_stages, chat_title
from doggies.commands.chat_title import (
    announce,
    attach_titles,
    declared_model,
    generate,
    load_titles,
    write_title,
    write_title_best_effort,
)
from doggies.domain.common.ports import TurnResult
from doggies.services.llm.factory import IncompatibleBackendError

_RELDIR = Path(".doggies/chat/husky/titles")


class _FakeBackend:
    def __init__(self, text: str = "", *, structured_output: object = None, delay: float = 0.0) -> None:
        self._text = text
        self._structured_output = structured_output
        self._delay = delay
        self.received_prompt: str | None = None
        self.closed = False

    async def __aenter__(self) -> "_FakeBackend":
        return self

    async def __aexit__(self, *args: object) -> bool:
        self.closed = True
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.received_prompt = prompt
        if self._delay:
            await asyncio.sleep(self._delay)
        return TurnResult(text=self._text, session_id="sess-title", structured_output=self._structured_output)


class TestStageSpec:
    def test_stage_has_no_tools_and_no_bash(self):
        spec = chat_stages.CHAT_TITLE
        assert spec.allowed_tools == ()
        assert "Bash" not in spec.allowed_tools

    def test_stage_uses_small_models_on_both_backends(self):
        """codex に null を置くと ``factory.resolve`` が例外になり、codex ターンで生成が壊れる（AC-8）。"""
        assert declared_model("claude") == "haiku"
        assert declared_model("codex") is not None

    def test_stage_requires_nothing(self):
        spec = chat_stages.CHAT_TITLE
        assert not spec.requires_skill_discovery
        assert not spec.requires_file_write
        assert not spec.requires_custom_tools


class TestUserTurn:
    def test_prompt_never_starts_with_a_slash(self):
        turn = chat_title.user_turn("/consulting-slides 売上分析の提言資料を作って")
        assert not turn.startswith("/")
        assert turn.endswith("/consulting-slides 売上分析の提言資料を作って")


class TestGenerate:
    def _patch(self, monkeypatch: pytest.MonkeyPatch, backend: object) -> list[str]:
        warnings: list[str] = []
        monkeypatch.setattr(chat_title, "resolve_backend", lambda spec, *, ctx, backend_name: backend)
        return warnings

    @pytest.mark.parametrize("backend_name", ["claude", "codex"])
    def test_uses_only_structured_title(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend_name):
        be = _FakeBackend("Haiku 5.5 がいる会話ですね。\n説明です", structured_output={"title": "資料のレビュー"})
        warnings: list[str] = []
        schemas = []

        def resolve(spec, *, ctx, backend_name):
            schemas.append(ctx.output_schema())
            return be

        monkeypatch.setattr(chat_title, "resolve_backend", resolve)
        title = asyncio.run(generate("資料を見て", cwd=tmp_path, backend_name=backend_name, warn=warnings.append))
        assert schemas[0]["required"] == ["title"]
        assert schemas[0]["additionalProperties"] is False
        assert "pattern" not in schemas[0]["properties"]["title"]
        assert title == "資料のレビュー"
        # 依頼文は見出しの下に置く（``/name`` 始まりを CLI がスキル起動と解釈しないため）
        assert be.received_prompt == "# 依頼文\n資料を見て"
        assert be.closed
        assert warnings == []

    def test_timeout_returns_none_and_closes_the_backend(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        be = _FakeBackend(delay=5)
        warnings = self._patch(monkeypatch, be)
        title = asyncio.run(
            generate("資料を見て", cwd=tmp_path, backend_name="claude", warn=warnings.append, timeout=0.05)
        )
        assert title is None
        assert be.closed
        assert len(warnings) == 1 and "timed out" in warnings[0]

    def test_backend_failure_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        def boom(spec, *, ctx, backend_name):
            raise IncompatibleBackendError(stage="chat-title", backend=backend_name, reason="no model")

        warnings: list[str] = []
        monkeypatch.setattr(chat_title, "resolve_backend", boom)
        title = asyncio.run(generate("資料を見て", cwd=tmp_path, backend_name="codex", warn=warnings.append))
        assert title is None
        assert len(warnings) == 1

    @pytest.mark.parametrize(
        ("raw", "keyword"),
        [
            (None, "type"),
            ("title", "type"),
            ({}, "required"),
            ({"title": 1}, "type"),
            ({"title": ""}, "minLength"),
            ({"title": " 　\t"}, "pattern"),
            *[
                ({"title": f"見積{separator}確認"}, "pattern")
                for separator in ("\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
            ],
            ({"title": "見積確認\n"}, "pattern"),
            ({"title": "見積確認\r\n"}, "pattern"),
            ({"title": "あ" * 31}, "maxLength"),
            ({"title": "見積確認", "extra": "秘密"}, "additionalProperties"),
        ],
    )
    def test_invalid_output_is_rejected_and_logged(self, tmp_path, monkeypatch, raw, keyword):
        from doggies.services.runlog import RunLog
        from doggies.commands.husky.doctor import inspect_run

        warnings = self._patch(monkeypatch, _FakeBackend("無関係な前置き\n\n見積確認", structured_output=raw))
        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
            assert (
                asyncio.run(generate("見積を確認して", cwd=tmp_path, backend_name="claude", warn=warnings.append))
                is None
            )
        assert warnings == [f"chat title skipped: invalid structured output ({keyword})"]
        report = inspect_run(tmp_path, log.dir)
        assert report["chat_title"] == [{"reason": "invalid_output", "validation_keyword": keyword}]
        assert "無関係" not in json.dumps(report, ensure_ascii=False)
        assert "秘密" not in json.dumps(report, ensure_ascii=False)

    @pytest.mark.parametrize("title", ["あ" * 30, "Haikuの比較"])
    def test_valid_title_is_not_truncated_or_blacklisted(self, tmp_path, monkeypatch, title):
        warnings = self._patch(monkeypatch, _FakeBackend(structured_output={"title": title}))
        assert (
            asyncio.run(generate("Haikuを比較して", cwd=tmp_path, backend_name="claude", warn=warnings.append)) == title
        )
        assert warnings == []


class TestAnnounce:
    def _emitted(self, **kwargs) -> list[tuple[str, dict]]:
        emitted: list[tuple[str, dict]] = []
        asyncio.run(announce(lambda e, p: emitted.append((e, p)), **kwargs))
        return emitted

    def test_deterministic_title_is_emitted_without_generation(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(chat_title, "generate", None)  # 呼ばれたら TypeError で落ちる
        emitted = self._emitted(
            run_id="r1",
            prompt="p",
            title="議事録メンテ: a.md",
            resume_session_id=None,
            cwd=tmp_path,
            backend_name="claude",
            warn=lambda m: None,
        )
        assert emitted == [("session_titled", {"run_id": "r1", "title": "議事録メンテ: a.md"})]

    def test_resume_turn_emits_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(chat_title, "generate", None)
        emitted = self._emitted(
            run_id="r2",
            prompt="p",
            title=None,
            resume_session_id="sess-in",
            cwd=tmp_path,
            backend_name="claude",
            warn=lambda m: None,
        )
        assert emitted == []

    def test_failed_generation_emits_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        async def none(*a, **k):
            return None

        monkeypatch.setattr(chat_title, "generate", none)
        emitted = self._emitted(
            run_id="r3",
            prompt="p",
            title=None,
            resume_session_id=None,
            cwd=tmp_path,
            backend_name="claude",
            warn=lambda m: None,
        )
        assert emitted == []


class TestPersistence:
    def test_write_title_is_one_file_per_run(self, tmp_path: Path):
        path = write_title(tmp_path, _RELDIR, run_id="a", title="資料のレビュー", model="haiku")
        assert path == tmp_path / _RELDIR / "a.json"
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "run_id": "a",
            "title": "資料のレビュー",
            "at": json.loads(path.read_text(encoding="utf-8"))["at"],
            "model": "haiku",
        }

    def test_best_effort_write_swallows_failure(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(chat_title, "write_title", boom)
        warnings: list[str] = []
        write_title_best_effort(tmp_path, _RELDIR, warn=warnings.append, run_id="a", title="t", model=None)
        assert len(warnings) == 1

    def test_load_titles_skips_broken_files(self, tmp_path: Path):
        write_title(tmp_path, _RELDIR, run_id="a", title="A", model="haiku")
        (tmp_path / _RELDIR / "broken.json").write_text("{not json", encoding="utf-8")
        (tmp_path / _RELDIR / "shape.json").write_text(json.dumps({"run_id": "x"}), encoding="utf-8")
        assert [t["run_id"] for t in load_titles(tmp_path, _RELDIR)] == ["a"]

    def test_load_titles_without_dir_is_empty(self, tmp_path: Path):
        assert load_titles(tmp_path, _RELDIR) == []


class TestAttachTitles:
    def test_latest_record_wins(self):
        chats = [{"session_id": "B", "turns": [{"run_id": "a"}, {"run_id": "b"}]}]
        titles = [
            {"run_id": "a", "title": "古い", "at": "2026-09-04T10:00:00"},
            {"run_id": "a", "title": "新しい", "at": "2026-09-05T10:00:00"},
        ]
        (out,) = attach_titles(chats, titles)
        assert out["title"] == "新しい"

    def test_chat_without_title_is_null(self):
        (out,) = attach_titles([{"session_id": "A", "turns": [{"run_id": "z"}]}], [])
        assert out["title"] is None

    def test_does_not_mutate_input(self):
        chat = {"session_id": "A", "turns": [{"run_id": "a"}]}
        attach_titles([chat], [{"run_id": "a", "title": "t", "at": ""}])
        assert "title" not in chat


@pytest.mark.parametrize(
    ("prompt", "title"),
    [
        ("  最初の\n依頼  ", "最初の\n依頼"),
        ("あ" * 121, "あ" * 120 + "…"),
        ("あ" * 120, "あ" * 120),
        ("依頼\n\n対象パス:\n- 2_Data/a.md", "依頼"),
        # desktop の splitAttachmentPrompt と同じく、形の違う添付欄は依頼文として扱う。
        ("依頼\n\n対象パス:\n- a.md\n", "依頼\n\n対象パス:\n- a.md"),
    ],
)
def test_fallback_title_is_the_display_text_head(prompt, title):
    """#180 AC-4: 代替題名は依頼の表示文の先頭 120 文字。添付用の内部指示は含めない。"""
    assert chat_title.fallback_title(prompt) == title


_ATTACHED = (
    f"{chat_title.ATTACHMENT_ONLY_PROMPT}\n\n対象パス:\n- 2_Data/ChatAttachments/x/a.pdf\n\n"
    "添付ファイルを読んでから回答してください。読めない場合は理由を示してください。"
)


@pytest.mark.parametrize(
    ("generated", "prompt", "expected", "calls"),
    [
        ("要約した題名", "長い依頼\n\n対象パス:\n- a.md", ("要約した題名", "generated"), ["長い依頼"]),
        (None, "長い依頼\n\n対象パス:\n- a.md", ("長い依頼", "fallback"), ["長い依頼"]),
        ("呼ばれない", _ATTACHED, (chat_title.ATTACHMENT_ONLY_PROMPT, "attachment_only"), []),
    ],
)
def test_generate_or_fallback_calls_the_model_at_most_once(monkeypatch, generated, prompt, expected, calls):
    """#180 AC-4: 要約は表示文から 1 回だけ。失敗なら冒頭を代替題名にし、添付だけなら呼ばない。"""
    seen = []

    async def fake(text, **kwargs):
        seen.append(text)
        return generated

    monkeypatch.setattr(chat_title, "generate", fake)
    result = asyncio.run(chat_title.generate_or_fallback(prompt, cwd=Path("."), backend_name="claude", warn=print))
    assert result == expected and seen == calls


def test_generate_in_background_hands_over_the_decided_title_once(monkeypatch):
    """#182: 裏のタスクで決めた題名と決め方を 1 回だけ渡す。"""

    async def summarize(prompt, **_kwargs):
        return "要点"

    monkeypatch.setattr(chat_title, "generate", summarize)
    decided: list[tuple[str, str]] = []

    async def main():
        await chat_title.generate_in_background(
            "長い前置きと依頼", cwd=Path("."), backend_name="claude", on_decided=lambda *a: decided.append(a)
        )

    asyncio.run(main())
    assert decided == [("要点", "generated")]


def test_generate_in_background_saves_the_fallback_when_cancelled(monkeypatch):
    """#182: 要約の途中で中断されたら、表示文の冒頭を ``cancelled`` で渡してから中断を伝え直す。"""
    started = asyncio.Event()

    async def slow(prompt, **_kwargs):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(chat_title, "generate", slow)
    decided: list[tuple[str, str]] = []

    async def main():
        task = chat_title.generate_in_background(
            "閉じる前の依頼", cwd=Path("."), backend_name="claude", on_decided=lambda *a: decided.append(a)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert decided == [("閉じる前の依頼", "cancelled")]
