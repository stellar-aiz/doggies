"""人間向け console を cp932 端末で殺さない入口 seam の契約（#1996）。

ja-JP Windows（ACP=932）でしか踏めない欠陥なので、テストは **encoding を偽装した stream** で
再現する（``tests/commands/test_jsonl_wire.py`` / ``test_doctor_env.py`` と同じ手口）。これで
ubuntu CI でも同じ回帰を捕まえられる。

守るものは 3 つある。

- **seam**: 入口（``doggies.cli.cli``）で ``encoding="utf-8"`` ＋ ``errors="replace"`` を当て、
  (a) CP932 外グリフで ``UnicodeEncodeError`` が上がらず、(b) 出るバイトが UTF-8 になる
  （#2026 の訂正。#1996 初版は ``errors`` しか変えず、desktop の strict UTF-8 decode が
  cp932 バイトで ``invalid utf-8 sequence`` になる穴を残していた）
- **グリフ hygiene**: 人間向け console の出力箇所は、seam に頼らずそのまま cp932 で書ける
  文字だけで構成する（``▶`` U+25B6 が実機で落ちた張本人）
- **マーカー語彙**（#2009）: 退避（``?``）で意味が消える装飾グリフを cp932-safe な
  ``MARK_*`` へ置き換えた。定数自身の健全性と、``src/doggies`` 全体の出力コール内リテラルに
  CP932 外グリフが再侵入しないことを検査する

``harden_console_streams`` は ``sys.stdout`` / ``sys.stderr`` を**両方**触るので、テストでは
必ず ``cp932_console()`` で両方を差し替えてから呼ぶ（pytest 自身の捕捉 stream を書き換えない）。
"""

from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from doggies.commands import console_encoding
from doggies.commands.console_encoding import CONSOLE_MARKERS, harden_console_streams, stream_encoding_state
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.shepherd import lead, post_meeting
from doggies.domain.shepherd import events as ev
from tests.commands.conftest import cp932_console

# 実機（#1996）で落ちた文字。``▶`` は post_meeting の進捗行、``·`` は #1934 の doberman。
_NON_CP932 = "▶ · 🐕"
_JAPANESE = "議事録を作成"

#: ``src/doggies``（本 repo の Python 実行系のルート）。AST sweep が走査する。
#: import 済み module から引くので、worktree / 配布のどちらを読んでいても実際に走るコードを見る。
_SRC_ROOT = Path(console_encoding.__file__).resolve().parents[1]


def _cp932_stream() -> tuple[io.BytesIO, io.TextIOWrapper]:
    """素の ``sys.stdout`` 相当（cp932 / errors=strict）。"""
    raw = io.BytesIO()
    return raw, io.TextIOWrapper(raw, encoding="cp932", errors="strict", newline="")


def _cp932_rich_console() -> tuple[io.BytesIO, Console]:
    """**素の cp932 端末**（``errors="strict"``）に書く Rich Console。

    seam を当てない = CP932 外グリフが1文字でもあれば ``UnicodeEncodeError`` で落ちる。
    「退避されて ``?`` になった」ではなく「そもそも退避が起きない」ことを検査する二重で、
    ``?`` の有無だけを見るより強い（``?`` はメッセージ本文にも出うる）。
    """
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp932", errors="strict", newline="")
    # width を広く取るのは折り返しを混ぜないため。no_color で ANSI を落とし本文だけを見る。
    return raw, Console(file=stream, force_terminal=False, no_color=True, width=400)


class TestSeam:
    """``harden_console_streams`` が「落ちる」を「退避」に変える。"""

    def test_the_hazard_is_real_without_the_seam(self):
        """素の cp932 stream は ``▶`` 1 文字で落ちる ＝ seam が取り除いている危険そのもの。 # [LOGIC]"""
        _, stream = _cp932_stream()
        with pytest.raises(UnicodeEncodeError):
            stream.write(_NON_CP932)
            stream.flush()

    def test_non_cp932_glyphs_no_longer_need_to_be_replaced(self):
        """seam 適用後は非 CP932 グリフが**退避されずそのまま**出る。 # [LOGIC]

        #1996 の初版はここで ``"?" in ...``（cp932 への退避）を期待していた。UTF-8 統一
        （#2026）で退避そのものが要らなくなったので、期待も「落ちない」から「そのまま読める」
        へ強くなる。
        """
        with cp932_console() as (out_raw, _):
            harden_console_streams()
            sys.stdout.write(_NON_CP932)
            sys.stdout.flush()

        assert out_raw.getvalue().decode("utf-8") == _NON_CP932

    def test_errors_replace_still_covers_unencodable_input(self):
        """``errors="replace"`` は UTF-8 でも要る（lone surrogate は UTF-8 でも encode 不能）。 # [LOGIC]

        Windows のファイル名は ``surrogateescape`` で ``\\udcXX`` を含みうる。encoding だけ
        直して ``errors`` を ``strict`` に戻すと、そこで **mode a（プロセス死）が復活する**。
        """
        with cp932_console() as (out_raw, _):
            harden_console_streams()
            sys.stdout.write("名前\udcff")  # 例外を投げない
            sys.stdout.flush()

        assert out_raw.getvalue().decode("utf-8").startswith("名前")

    def test_cp932_streams_become_utf8(self):
        """#2026 AC-1: cp932 の stream は UTF-8 へ統一され、日本語が UTF-8 バイトで出る。 # [LOGIC]

        #1996 の初版はここで ``encoding == "cp932"`` を固定していた（「cp932 端末で日本語が
        化ける」という推論）。実測で**実コンソールの encoding は元々 utf-8**（Python が
        ``WriteConsoleW`` でコードページを迂回）と分かり、cp932 になるのは機械消費者へ渡る
        パイプだけだったので、無条件 UTF-8 統一へ訂正した（module docstring の実測表）。
        """
        with cp932_console() as (out_raw, _):
            harden_console_streams()
            assert sys.stdout.encoding == "utf-8"
            assert sys.stdout.errors == "replace"
            sys.stdout.write(_JAPANESE)
            sys.stdout.flush()

        # desktop（strict UTF-8 decode）が読める形で出ている。
        assert out_raw.getvalue().decode("utf-8") == _JAPANESE

    def test_stderr_is_unified_too(self):
        """#2026 AC-1: ``--json`` の子は人間向け出力が stderr へ流れる（claim_jsonl_stdout）。 # [LOGIC]

        実機ではこの stderr が cp932 のままで、``regenerate-minutes`` が desktop 側の
        ``invalid utf-8 sequence of 1 bytes from index 0`` で失敗していた（#2026）。
        """
        with cp932_console() as (_, err_raw):
            harden_console_streams()
            assert (sys.stdout.encoding, sys.stderr.encoding) == ("utf-8", "utf-8")
            assert (sys.stdout.errors, sys.stderr.errors) == ("replace", "replace")
            sys.stderr.write(_JAPANESE)
            sys.stderr.flush()

        assert err_raw.getvalue().decode("utf-8") == _JAPANESE

    def test_already_utf8_streams_are_not_broken(self):
        """#2026 AC-2: 既に UTF-8 の stream（実コンソール相当）に当てても壊れない＝冪等。 # [LOGIC]"""
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="utf-8", errors="strict", newline="")
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", newline="")
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = out, err
        try:
            harden_console_streams()
            assert sys.stdout.encoding == "utf-8"
            sys.stdout.write(_JAPANESE)
            sys.stdout.flush()
        finally:
            sys.stdout, sys.stderr = saved
            for wrapper in (out, err):
                wrapper.flush()
                wrapper.detach()  # GC 時の close で BytesIO まで閉じさせない（conftest と同手口）

        assert raw.getvalue().decode("utf-8") == _JAPANESE

    def test_streams_without_reconfigure_are_left_alone(self):
        """``StringIO``（pytest / redirect_stdout の差し替え先）は素通りする。 # [LOGIC]"""
        saved = (sys.stdout, sys.stderr)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            harden_console_streams()  # 例外を投げない
            sys.stdout.write(_NON_CP932)
            written = sys.stdout.getvalue()
        finally:
            sys.stdout, sys.stderr = saved

        assert written == _NON_CP932

    def test_the_wire_still_writes_utf8_bytes(self):
        """seam 適用後も wire の出力バイトは UTF-8 のまま（#1934 と非干渉）。 # [LOGIC]

        ``write_utf8_line`` は ``encoding`` を見て経路を選ぶ（非 UTF-8 なら ``.buffer`` へ
        直書き）。seam が UTF-8 に統一するとテキスト層の fast path を通るが、**出るバイトは
        変わらない** — 分岐が変わっても契約が変わらないことをここで固定する（#2026）。
        """
        with cp932_console() as (out_raw, _):
            harden_console_streams()
            write_utf8_line(sys.stdout, json.dumps({"message": _JAPANESE}, ensure_ascii=False))

        assert json.loads(out_raw.getvalue().decode("utf-8"))["message"] == _JAPANESE

    def test_cli_entrypoint_applies_the_seam(self, monkeypatch, tmp_path):
        """入口（click group callback）で必ず 1 回当たる ＝ 全サブコマンドが守られる。 # [LOGIC]"""
        from doggies import cli as cli_module

        calls: list[int] = []
        monkeypatch.setattr(cli_module, "harden_console_streams", lambda: calls.append(1))

        result = CliRunner().invoke(cli_module.cli, ["list-tree", "--json", "--", str(tmp_path)])

        assert result.exit_code == 0
        assert calls == [1]


#: ``--json`` の子が本番で辿る配線を、そのままの順で再現する driver（AC-4）。
#: ``harden_console_streams`` → ``claim_jsonl_stdout``（fd 1 を fd 2 へ付け替え）の順は
#: ``cli.py`` の group callback と各 verb の実際の呼び出し順そのもの。
_CLAIM_DRIVER = """
import sys
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.shepherd.event_handlers import claim_jsonl_stdout

if {hardened}:
    from doggies.commands.console_encoding import harden_console_streams
    harden_console_streams()
wire = claim_jsonl_stdout()
write_utf8_line(wire, '{{"message": "議事録"}}')
print("議事録を作成")
sys.stdout.flush()
"""


def _run_cp932_child(source: str) -> subprocess.CompletedProcess[bytes]:
    """``PYTHONIOENCODING=cp932`` の子で ``source`` を回し、**生バイト**を返す。

    実機（ja-JP Windows のパイプ経路）と同じ「``sys.std*.encoding`` が cp932」を、ubuntu CI を
    含むどの OS でも作れる（cp932 codec は stdlib 同梱）。desktop の ``tauri-plugin-shell`` は
    stdout / stderr を **strict UTF-8 で decode** するので、検証も生バイトに対して行う。
    """
    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"}
    return subprocess.run([sys.executable, "-c", source], capture_output=True, env=env, check=False)


class TestDesktopTransport:
    """#2026: desktop（strict UTF-8 decode）が読めるバイトで出ているか。"""

    def test_human_output_after_claim_is_utf8(self):
        """AC-4: ``claim_jsonl_stdout`` 後の人間向け出力が実 stderr へ UTF-8 で出る。 # [LOGIC]

        claim は fd 1 を fd 2 へ付け替えるので、``print`` / Rich は**親の stderr パイプ**へ
        落ちる。テキスト層（``sys.stdout`` オブジェクト）は付け替え後も同じなので、seam が
        encoding を直していなければ cp932 バイトがそのまま stderr へ出る。
        """
        proc = _run_cp932_child(_CLAIM_DRIVER.format(hardened=True))

        assert proc.returncode == 0, proc.stderr
        assert proc.stderr.decode("utf-8").strip() == "議事録を作成"  # strict decode で通る
        assert json.loads(proc.stdout.decode("utf-8"))["message"] == "議事録"  # wire も従来どおり

    def test_without_the_seam_the_desktop_decode_fails(self):
        """#2026 の再現: seam を外すと stderr が cp932 バイトになり strict decode で落ちる。 # [LOGIC]

        これが実機で ``invalid utf-8 sequence of 1 bytes from index 0`` として出ていたもの。
        上のテストが「直った」ことを示すだけでは、経路の作り込み誤りで常に PASS しうる。
        """
        proc = _run_cp932_child(_CLAIM_DRIVER.format(hardened=False))

        assert proc.returncode == 0, proc.stderr
        assert proc.stderr.decode("cp932").strip() == "議事録を作成"
        with pytest.raises(UnicodeDecodeError):
            proc.stderr.decode("utf-8")

    def test_shepherd_lead_console_writes_utf8(self):
        """AC-5: ``shepherd lead`` の日本語行が UTF-8 バイトで出る（``--json`` を持たない犬）。 # [LOGIC]

        lead は module-level ``Console()``（file 未指定 ＝ 書き込み時に ``sys.stdout`` を引く）で
        全出力を出し、desktop は ``shepherd.ts`` からこれを直接 spawn する。wire を経由しないので
        #1934 の保護が効かず、seam だけが transport を守っている。
        """
        with cp932_console() as (out_raw, _):
            harden_console_streams()
            lead.console.print(f"[dim]{lead.DASH} 議事録を作成中...[/]")
            sys.stdout.flush()

        assert "議事録を作成中" in out_raw.getvalue().decode("utf-8")


class TestEncodingState:
    """``doctor env`` が使う判定語彙（human 表 / --json / RunLog で同一）。"""

    @pytest.mark.parametrize(
        ("encoding", "errors", "verdict"),
        [
            ("utf-8", "strict", "ok"),
            ("cp932", "replace", "degraded"),
            ("cp932", "strict", "crash_risk"),
        ],
    )
    def test_verdicts(self, encoding, errors, verdict):
        """CP932 外グリフを実際に encode して 3 値のどれかに落とす。 # [LOGIC]"""
        stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors=errors)
        assert stream_encoding_state(stream)["verdict"] == verdict

    def test_stream_without_encoding_is_ok(self):
        """encoding を持たない stream は encode を挟まないので ``ok``。 # [LOGIC]"""
        assert stream_encoding_state(io.StringIO())["verdict"] == "ok"


class TestPostMeetingConsole:
    """G-A: 実機で議事録化を殺した ``post_meeting`` の進捗行（#1996 mode a）。"""

    def test_step_line_survives_a_raw_cp932_console(self):
        """AC-1: seam **なし**の素の cp932 端末でも進捗行が落ちない（グリフ hygiene）。 # [LOGIC]

        seam に頼り切ると ``?`` に化けた行が出るだけになるので、本 Issue が所有するこの経路は
        最初から cp932 で書ける文字だけにしてある。ここが ``▶`` に戻ったら落ちる。
        """
        with cp932_console() as (out_raw, _):
            post_meeting._POST_MEETING_RENDERERS[ev.PostMeetingStepStarted](ev.PostMeetingStepStarted(step="minutes"))
            sys.stdout.flush()

        rendered = out_raw.getvalue().decode("cp932")
        assert "議事録を作成" in rendered
        assert "?" not in rendered  # 退避されず、そのまま読める

    def test_failure_line_survives_a_raw_cp932_console(self):
        """#2009: 失敗行（旧 ``⚠️``）も seam 無しで書ける。 # [LOGIC]

        #1996 の時点では ``⚠️`` が残っていて seam の退避（``?``）に頼っていた。#2009 で
        ``MARK_WARN`` へ置き換えたので、この行も素の cp932 端末でそのまま読める。
        """
        with cp932_console() as (_, err_raw):
            post_meeting._POST_MEETING_RENDERERS[ev.PostMeetingFailed](ev.PostMeetingFailed(error="boom"))
            sys.stderr.flush()

        rendered = err_raw.getvalue().decode("cp932")
        assert "会議後処理でエラー" in rendered
        assert console_encoding.MARK_WARN in rendered


class TestConsoleMarkers:
    """#2009: cp932-safe なマーカー語彙そのものの健全性。"""

    @pytest.mark.parametrize("marker", CONSOLE_MARKERS)
    def test_marker_encodes_to_cp932(self, marker):
        """AC-1: 語彙が cp932 で書ける ＝ 退避（``?``）が起きない。 # [LOGIC]"""
        assert marker.encode("cp932").decode("cp932") == marker

    @pytest.mark.parametrize("marker", CONSOLE_MARKERS)
    def test_marker_survives_rich_markup(self, marker):
        """AC-3: Rich のマークアップ解釈に食われずそのまま出る。 # [LOGIC]

        ``console.print`` の実引数はほぼ全て ``[yellow]…[/]`` のようなスタイル付きなので、
        マーカーは必ずマークアップ本文として通る。ここが通らない語彙（下記 ``[skip]``）を
        採用すると、**例外も出ず表示だけが消える**。
        """
        console = Console(file=io.StringIO(), force_terminal=False, no_color=True, width=400)
        with console.capture() as cap:
            console.print(f"[yellow]{marker} 本文[/]")

        assert marker in cap.get()

    def test_lowercase_bracket_marker_would_be_silently_swallowed(self):
        """なぜ全マーカーを大文字にしたか（Issue の例示 ``[skip]`` を採らなかった理由）。 # [LOGIC]

        ``rich.markup.RE_TAGS`` は ``[a-z#/@]`` で始まる角括弧をタグとして食う。この事実を
        散文ではなくテストで固定しておかないと、次の担当者が ``[skip]`` / ``[ok]`` を足して
        「なぜか表示が消える」を再発させる（原因が見えないので調査が長引く）。
        """
        console = Console(file=io.StringIO(), force_terminal=False, no_color=True, width=400)
        with console.capture() as cap:
            console.print("[dim][skip] 本文[/]")

        assert "[skip]" not in cap.get()  # 黙って消える
        assert "本文" in cap.get()


class TestConsoleGlyphSweep:
    """#2009 AC-1: 出力コール内リテラルへの CP932 外グリフ再侵入を repo 全体で禁じる。"""

    #: 人間向け console へ書く呼び出し。``write_utf8_line`` / ``wire_emit`` / ``emit*``（JSONL
    #: wire）と gate 成果物のビルダは**対象外**。あちらは UTF-8 で desktop が描画するので、
    #: グリフを置換すると desktop の UI 文言が変わる（#2009 の意思決定）。
    _HUMAN_CONSOLE_ATTRS = frozenset(
        {
            "print",
            "secho",
            "print_error",
            "print_warning",
            "print_info",
            "print_success",
            "print_transcript",
        }
    )

    @staticmethod
    def _is_human_console_call(node: ast.Call) -> bool:
        func = node.func
        if isinstance(func, ast.Name):
            return func.id in TestConsoleGlyphSweep._HUMAN_CONSOLE_ATTRS
        if isinstance(func, ast.Attribute):
            if func.attr not in TestConsoleGlyphSweep._HUMAN_CONSOLE_ATTRS:
                return False
            base = func.value
            name = base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""
            # ``console.print`` / ``_console.print`` / ``self.console.print`` / ``click.secho``。
            return "console" in name.lower() or func.attr == "secho" or func.attr.startswith("print_")
        return False

    @staticmethod
    def _unencodable(text: str) -> list[str]:
        bad = []
        for ch in text:
            try:
                ch.encode("cp932")
            except UnicodeEncodeError:
                bad.append(f"U+{ord(ch):04X} {ch!r}")
        return bad

    def test_no_cp932_unencodable_glyph_in_console_output_literals(self):
        """AC-1: 全出力コールが cp932 で書ける。 # [LOGIC]

        検査対象は「人間向け console 呼び出しに**字句的に含まれる**文字列リテラル」。docstring・
        コメント・wire payload・gate 成果物のビルダは構造的に外れるので誤検知しない。逆に
        モジュール定数や Rich Table セル経由の間接経路は静的に追えないため、そこは
        レビューで担保する（本 sweep の守備範囲の限界。代表経路だった ``project check slack`` は #2495 で削除）。

        違反はファイル:行:codepoint まで挙げて落とす（``unknown`` に丸めない。観測性の原則）。
        """
        violations: list[str] = []
        for py in sorted(_SRC_ROOT.rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and self._is_human_console_call(node)):
                    continue
                for sub in ast.walk(node):
                    if not (isinstance(sub, ast.Constant) and isinstance(sub.value, str)):
                        continue
                    for bad in self._unencodable(sub.value):
                        rel = py.relative_to(_SRC_ROOT.parent)
                        violations.append(f"{rel}:{sub.lineno}: {bad}")

        assert violations == [], "cp932 で書けない装飾グリフが人間向け出力に混ざっています:\n" + "\n".join(violations)
