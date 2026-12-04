"""``--json`` の wire を locale 非依存で UTF-8 に固定する共有 seam の契約（#1934）。

ja-JP Windows（ACP=932）でしか踏めない欠陥なので、テストは **encoding を偽装した stream** で
再現する（``tests/commands/test_doctor_env.py`` の ``TestWireEncoding`` と同じ手口）。これにより
ubuntu CI でも同じ回帰を捕まえられる。
"""

from __future__ import annotations

import io
import json
from typing import TextIO, cast

import pytest

from doggies.commands.jsonl_wire import write_utf8_line

# ``·``（U+00B7）は CP932 に無い。``doberman reframe --json`` が実機でこの 1 文字で
# ``UnicodeEncodeError`` を出してプロセスごと死んだ（#1934 の再現文字）。
_NON_CP932 = "· 🐕"
_JAPANESE = "山田"


def _cp932_stream() -> tuple[io.BytesIO, io.TextIOWrapper]:
    """cp932 でしか encode できない ``TextIO``（実機の素の ``sys.stdout`` 相当）。"""
    raw = io.BytesIO()
    return raw, io.TextIOWrapper(raw, encoding="cp932", newline="")


class _SpyStream:
    """encoding とバイト層を任意に持てる stream の二重（どちらの層が使われたかを記録する）。"""

    def __init__(self, encoding: str | None, *, with_buffer: bool = True) -> None:
        self.encoding = encoding
        self.text: list[str] = []
        self.flushes = 0
        if with_buffer:
            self.buffer = _SpyBuffer()

    def write(self, s: str) -> int:
        self.text.append(s)
        return len(s)

    def flush(self) -> None:
        self.flushes += 1


class _SpyBuffer:
    def __init__(self) -> None:
        self.data = bytearray()
        self.flushes = 0

    def write(self, b: bytes) -> int:
        self.data += b
        return len(b)

    def flush(self) -> None:
        self.flushes += 1


class TestNonUtf8Stream:
    """cp932 しか持たない書き先でも wire は UTF-8 バイトで出る。"""

    def test_the_hazard_is_real_without_the_helper(self):
        """素の ``write`` は ``·`` 1 文字で落ちる ＝ helper が取り除いている危険そのもの。 # [LOGIC]

        実機の traceback（#1934）は ``UnicodeEncodeError: 'cp932' codec can't encode
        character '\\xb7'``。この前提が崩れたら下のテスト群は何も守らなくなるので、
        危険側も固定しておく。
        """
        _, stream = _cp932_stream()
        with pytest.raises(UnicodeEncodeError):
            stream.write(_NON_CP932)
            stream.flush()

    def test_non_cp932_characters_do_not_raise(self):
        """``·`` / 絵文字を含む行が例外なく書ける（実機のクラッシュそのもの）。 # [LOGIC]"""
        raw, stream = _cp932_stream()
        write_utf8_line(stream, json.dumps({"message": f"{_JAPANESE} {_NON_CP932}"}, ensure_ascii=False))
        assert json.loads(raw.getvalue().decode("utf-8"))["message"] == f"{_JAPANESE} {_NON_CP932}"

    def test_japanese_is_written_as_utf8_not_cp932(self):
        """日本語は cp932 でも encode **できてしまう**ので、バイト列で UTF-8 を固定する。 # [LOGIC]"""
        raw, stream = _cp932_stream()
        write_utf8_line(stream, json.dumps({"message": _JAPANESE}, ensure_ascii=False))
        assert raw.getvalue() == json.dumps({"message": _JAPANESE}, ensure_ascii=False).encode("utf-8") + b"\n"
        assert raw.getvalue() != json.dumps({"message": _JAPANESE}, ensure_ascii=False).encode("cp932") + b"\n"

    def test_lines_keep_their_order_across_layers(self):
        """テキスト層に未 flush の先行出力があってもバイト層の書き込みが追い越さない。 # [LOGIC]

        バイト層へ書く前にテキスト層を flush しないと、後から書いた wire の行が先に並ぶ。
        """
        raw, stream = _cp932_stream()
        stream.write("PRE\n")  # テキスト層のバッファに溜めたまま wire を書く
        write_utf8_line(stream, json.dumps({"n": 1}))
        write_utf8_line(stream, json.dumps({"n": 2}))
        lines = raw.getvalue().decode("utf-8").splitlines()
        assert lines[0] == "PRE"
        assert [json.loads(line)["n"] for line in lines[1:]] == [1, 2]

    def test_stream_without_a_byte_layer_still_writes(self):
        """バイト層を持たない非 UTF-8 stream は従来どおりテキスト層へ書く（劣化しない）。 # [LOGIC]"""
        spy = _SpyStream("cp932", with_buffer=False)
        write_utf8_line(cast(TextIO, spy), '{"n": 1}')
        assert spy.text == ['{"n": 1}\n']
        assert spy.flushes == 1

    def test_unknown_encoding_falls_back_to_the_byte_layer(self):
        """名前を解決できない encoding は安全側（バイト層）へ倒す。 # [LOGIC]"""
        spy = _SpyStream("not-a-real-codec")
        write_utf8_line(cast(TextIO, spy), '{"n": 1}')
        assert spy.text == []
        assert bytes(spy.buffer.data) == b'{"n": 1}\n'


class TestUtf8Stream:
    """UTF-8 の書き先（``claim_jsonl_stdout`` の wire を含む）は従来経路のまま。"""

    @pytest.mark.parametrize("encoding", ["utf-8", "UTF-8", "utf8", "cp65001"])
    def test_utf8_stream_uses_the_text_layer(self, encoding):
        """AC-3: listen が使う claim 済み wire（encoding="utf-8"）はバイト層に触れない。 # [LOGIC]"""
        spy = _SpyStream(encoding)
        write_utf8_line(cast(TextIO, spy), '{"n": 1}')
        assert spy.text == ['{"n": 1}\n']
        assert spy.flushes == 1
        assert bytes(spy.buffer.data) == b""  # バイト層は一切使われない

    def test_stream_without_encoding_uses_the_text_layer(self):
        """``StringIO`` 等の encoding を持たない stream も従来どおり。 # [LOGIC]"""
        out = io.StringIO()
        write_utf8_line(out, json.dumps({"message": _NON_CP932}, ensure_ascii=False))
        assert json.loads(out.getvalue())["message"] == _NON_CP932
