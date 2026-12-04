"""RunLog ``tool_use.input_hint`` の切り詰め（#1998）と、全文を残す欄の上限（#2479）。

先頭 80 文字を残す実装では、``Edit`` の ``file_path``（SDK は絶対パスを要求する）が
ホーム配下の深いプロジェクトを指した時点で上限を使い切り、**ファイル名が丸ごと落ちる**。
「どのファイルを編集したのか events.jsonl から特定できない」状態は #1998 の調査そのものを
塞いだ。ここはその回帰を止める。
"""

from __future__ import annotations

from doggies.services.llm.hints import (
    ELLIPSIS,
    RECORDED_HINT_MAX,
    RECORDED_PAYLOAD_MAX_BYTES,
    capped_fields,
    recorded_hint,
)


class TestRecordedHint:
    def test_short_value_is_untouched(self):
        assert recorded_hint("1_Communication/Minutes/a.md") == "1_Communication/Minutes/a.md"

    def test_value_at_the_limit_is_untouched(self):
        value = "x" * RECORDED_HINT_MAX
        assert recorded_hint(value) == value

    def test_long_value_keeps_the_tail(self):
        value = "y" * 200 + "TAIL"
        out = recorded_hint(value)
        assert len(out) == RECORDED_HINT_MAX
        assert out.startswith(ELLIPSIS)
        assert out.endswith("TAIL")

    def test_long_absolute_minutes_path_keeps_the_filename(self):
        """#1998 の実例: 議事録名は ``YYYYMMDD_HHMM_`` + 日本語の会議名で 60 文字級になる。"""
        name = "20260908_1106_社内打合せ（新規事業_サンプル製品の販路と展開ルート検討・予算状況と体制の共有確認）.md"
        path = (
            "/Users/someone/Library/CloudStorage/OneDrive-SharedLibraries-会社名/"
            f"03_Project/顧客名/1_Communication/Minutes/{name}"
        )
        assert len(path) > RECORDED_HINT_MAX, "この例が上限を超えていないとテストの意味が無い"

        out = recorded_hint(path)

        # 先頭を残す実装ではここが落ちていた（ディレクトリだけで上限を使い切る）。
        assert name in out, "ファイル名が丸ごと残っていない"
        assert path[:RECORDED_HINT_MAX] not in out, "先頭を残す実装のままになっている"


class TestCappedFields:
    """#2479: ``tool_use.input`` / ``assistant_text.text`` を上限付きで全文残す。"""

    @staticmethod
    def _json_bytes(value) -> int:
        import json

        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def test_value_under_the_limit_is_kept_as_is(self):
        value = {"file_path": "/tmp/a.py", "content": "print('hi')\n" * 100}
        assert capped_fields("input", value) == {"input": value}

    def test_long_string_is_cut_and_short_path_is_kept(self):
        """AC-3: 300 KiB の ``old_string`` と 10 バイトの ``file_path``。"""
        old = "a" * (300 * 1024)
        fields = capped_fields("input", {"file_path": "/tmp/a.py", "old_string": old, "new_string": "b"})
        recorded = fields["input"]
        assert self._json_bytes(recorded) <= RECORDED_PAYLOAD_MAX_BYTES
        assert recorded["file_path"] == "/tmp/a.py"
        assert recorded["new_string"] == "b"
        head, _, marker = recorded["old_string"].partition("…[truncated ")
        assert old.startswith(head) and len(head) > 200 * 1024
        assert marker.endswith(" bytes]")
        assert fields["input_truncated"] is True
        assert fields["input_bytes"] == self._json_bytes(
            {"file_path": "/tmp/a.py", "old_string": old, "new_string": "b"}
        )

    def test_longer_fields_lose_more(self):
        fields = capped_fields("input", {"a": "x" * (400 * 1024), "b": "y" * (100 * 1024)})
        a, b = fields["input"]["a"], fields["input"]["b"]
        assert (400 * 1024 - len(a)) > (100 * 1024 - len(b)) > 0

    def test_escaped_and_multibyte_text_still_fits(self):
        """JSON の escape（改行・引用符）と多バイト文字で膨らむ分も測り直して収める。"""
        fields = capped_fields("text", 'あ\n"' * 120_000)
        assert self._json_bytes(fields["text"]) <= RECORDED_PAYLOAD_MAX_BYTES
        assert fields["text"].startswith('あ\n"あ')
        assert fields["text_truncated"] is True

    def test_structure_alone_over_the_limit_keeps_only_field_names(self):
        """AC-4: キーの数だけで上限を超える → 値は残さず、欄の名前と元の大きさだけ。"""
        value = {f"key_{i:06d}": 0 for i in range(40_000)}
        fields = capped_fields("input", value)
        names = fields["input"]
        assert isinstance(names, list) and names and names[0] == "key_000000"
        assert set(names) <= set(value)
        assert self._json_bytes(names) <= RECORDED_PAYLOAD_MAX_BYTES
        assert fields["input_truncated"] is True
        assert fields["input_bytes"] == self._json_bytes(value)

    def test_models_and_enums_become_json(self):
        """AC-5: Codex の ``kind``（pydantic のモデル）や Enum をそのまま渡しても JSON にできる形で残る。"""
        from openai_codex.generated.v2_all import FileUpdateChange, MessagePhase

        change = FileUpdateChange.model_validate({"diff": "@@ -1 +1 @@", "kind": {"type": "add"}, "path": "a.py"})
        fields = capped_fields("input", {"changes": [change], "phase": MessagePhase.final_answer, "seen": {1}})
        assert fields == {
            "input": {
                "changes": [{"diff": "@@ -1 +1 @@", "kind": {"type": "add"}, "path": "a.py"}],
                "phase": "final_answer",
                "seen": [1],
            }
        }

    def test_never_raises(self):
        class _Broken:
            def model_dump(self, **_kwargs):
                raise RuntimeError("boom")

        assert capped_fields("input", {"x": _Broken()}) == {"input": None, "input_truncated": True}
