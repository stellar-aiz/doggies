"""confined 子プロセスの stderr を捨てずに親の RunLog へ残す（#2078）。

``run_confined`` の one-shot 経路（seatbelt / bwrap / windows-tool-gate）は ``subprocess.run`` へ
``stdout=`` / ``stderr=`` を渡さない fd 継承で子を起動していたため、子が stderr へ書いた失敗理由は
端末（または desktop のアプリログ）へ流れるだけで ``.doggies/logs/`` には 1 行も残らなかった。
結果、confined 議事録生成が落ちても親の RunLog は ``exit 1`` しか記録せず、doctor がログだけで
原因を特定できなかった（#2078 の実機報告。真因が読めたのは、報告者が手動で非 confined の
``regenerate-minutes`` を叩き直してくれたおかげだった）。

**tee であってキャプチャではない。** 子の stderr を奪って RunLog へ書くだけでは 2 つ壊れる:

1. ``shepherd lead`` の CLI 経路で失敗理由が端末から消える（``commands/shepherd/lead.py`` が
   「confined 子は stdio を継承しており、失敗時に子が stderr へ流すエラー（#1332）が…」と
   spinner を使わない理由として明示している）
2. desktop 経路で #1763 のアプリログが空になる（``desktop/src/lib/doggies.ts``:「confined
   再実行より前に落ちるとプロジェクト内の RunLog は 1 行も書かれないため、『アプリログを開く』
   ボタンで開発者が受け取れる唯一の手掛かりがこれになる」）

そのため受け取った行は必ず親の ``sys.stderr`` へも書き戻す。

**stdout はキャプチャしない。親の fd 1 を明示して渡す。** ``--json`` verb（``husky chat`` /
``shepherd correct`` / ``doberman reframe``）では confined 子の stdout がそのまま desktop への
JSONL wire であり、``commands/jsonl_wire.py`` がこれを壊す案（host 側で fd 1 を claim する）を
「子の fd 1 が stderr になり wire が丸ごと消える」として明示的に却下している。子の stdout は
**親の fd 1 と同じ宛先**でなければならない。

ただし Windows では「``stdout=`` を渡さない」が fd 1 の継承にならない（#2348）。``Popen`` は std を
1 つでも指定すると ``STARTF_USESTDHANDLES`` を立て、未指定の stdout には CRT の fd 1 ではなく
``GetStdHandle(STD_OUTPUT_HANDLE)`` を渡す。``--json`` の host が ``claim_jsonl_stdout()`` で
``os.dup2(2, 1)`` した後もこの値は**付け替え前の閉じたハンドル**のまま残る（frozen の配布ビルドで
実測: dup2 前後で ``GetStdHandle`` は 412 → 412、``get_osfhandle(1)`` は 412 → 424）。子は無効な
stdout を受け取って ``sys.stdout = None`` で起動し、entrypoint で即死していた。そこで
``stdout=1`` を明示する。``Popen`` は fd を ``msvcrt.get_osfhandle`` で実ハンドルへ引き直すので、
付け替え後の実体（listen では親の stderr、one-shot verb では wire）がそのまま渡る。POSIX では
fd 1 の継承と同じ動きになる。親の fd 1 自体が無効なら ``Popen`` が ``OSError`` で落ちる — 未指定へ
戻すと今回の不具合（子が stdout を黙って失う）に戻るので、戻さない。

``proc.stderr`` の直接消費は ``services/subprocess_stderr.py`` に閉じる契約（#552 /
``tests/test_subprocess_stderr_contract.py`` が AST で強制）があるので、読み出しループは
``pump_stderr_lines`` に持たせ、本モジュールは Popen・スレッド・sink だけを持つ
（``llm/backend/windows_transport.py`` の ``_pump_stderr`` と同型）。

**なぜ ``subprocess_stderr.py`` 本体へ足さないか**（循環 import が理由ではない。本モジュールは
``services.runlog`` と ``services.subprocess_stderr`` しか import せず、逆向きの参照も無い＝
移しても循環しない）: あちらは「音声キャプチャ subprocess の stderr を捨てない seam」として
スコープされており、``StderrTap.record`` は ``stage="listen"`` 固定・``AudioSourceUnavailable``
依存の音声語彙に結び付いている。そこへ confined 固有の語彙（``confined_stderr`` /
``confined-stderr.log``）を持ち込むと既存モジュールの単一責務が薄まる。両者を統合する一般化は
``launch``（persistent worker）経路を直すときに初めて必要になるので、それまで先取りしない（YAGNI）。
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from doggies.services.runlog import current_runlog
from doggies.services.subprocess_stderr import STDERR_TAIL_LINES, pump_stderr_lines

#: drain スレッドの回収待ち上限。呼ぶ時点で子は既に終了しているので EOF は即座に来るのが正常で、
#: ここで待つのは「最後の数行が tail とファイルへ入り切る」ためだけ。
_DRAIN_JOIN_TIMEOUT_S = 2.0

#: stderr が 1 行も来なかったときに残す文字列。``unknown`` に丸めず「空だった」という**事実**として
#: 残す（AGENTS.md 観測性の原則: 判断と分岐・正常時の状態も残す）。
EMPTY_STDERR = "(stderr は空でした)"

#: 失敗時に親の RunLog へ立てるイベント名。doctor が 1 語でこの経路を拾えるようにする。
CONFINED_STDERR_EVENT = "confined_stderr"


@dataclass
class ChildSlot:
    """同期で子を待っている thread の外から、その子を止めるための受け口（#2892）。

    ``run_confined`` は子の終了まで呼び出し thread を塞ぐ（``asyncio.to_thread`` 越しでも cancel
    できない）。応答しない子を見切る側は別 thread なので、起動した側がここへ止め方を置く。
    enforcement 固有の語彙は持たない。起動した enforcement が停止操作を ``attach`` する。

    受け口は contextvar で渡す。``asyncio.to_thread`` は呼び出し時点の context を写すので、
    ``with child_slot()`` の中で ``to_thread(run_confined, ...)`` すれば子の起動側に届く。
    """

    pid: int | None = None
    _terminate: Callable[[], None] | None = field(default=None, repr=False)
    _kill: Callable[[], None] | None = field(default=None, repr=False)
    _alive: Callable[[], bool] | None = field(default=None, repr=False)

    def attach(
        self, *, pid: int, terminate: Callable[[], None], kill: Callable[[], None], alive: Callable[[], bool]
    ) -> None:
        self.pid, self._terminate, self._kill, self._alive = pid, terminate, kill, alive

    @property
    def attached(self) -> bool:
        return self._kill is not None

    def alive(self) -> bool:
        return self._alive is not None and self._alive()

    def stop(self, *, grace_s: float, poll_s: float = 0.1) -> str:
        """terminate して ``grace_s`` 待ち、残っていれば kill する。結果を ``not_attached`` /
        ``already_exited`` / ``terminated`` / ``killed`` で返す（呼び出し側が RunLog に残す）。"""
        import time

        if not self.attached:
            return "not_attached"
        if not self.alive():
            return "already_exited"
        with contextlib.suppress(OSError):
            assert self._terminate is not None
            self._terminate()
        deadline = time.monotonic() + grace_s
        while time.monotonic() < deadline:
            if not self.alive():
                return "terminated"
            time.sleep(poll_s)
        with contextlib.suppress(OSError):
            assert self._kill is not None
            self._kill()
        return "killed"


_current_slot: ContextVar[ChildSlot | None] = ContextVar("confined_child_slot", default=None)


@contextlib.contextmanager
def child_slot() -> Iterator[ChildSlot]:
    """この中で起動された confined 子（one-shot）の止め方を受け取る ``ChildSlot`` を用意する。"""
    slot = ChildSlot()
    token = _current_slot.set(slot)
    try:
        yield slot
    finally:
        _current_slot.reset(token)


def current_child_slot() -> ChildSlot | None:
    """呼び出し context の受け口（無ければ None）。enforcement が子を起動した直後に attach する。"""
    return _current_slot.get()


def _echo(line: str) -> None:
    """親の ``sys.stderr`` へ 1 行書き戻す（tee のうち「素通り」側）。

    cp932 端末で ``UnicodeEncodeError`` を踏む心配はここでは要らない。CLI の唯一の入口
    （``cli.py`` の group callback）が ``harden_console_streams()`` で ``sys.stderr`` を
    **無条件に** UTF-8 + ``errors="replace"`` へ reconfigure 済みで、UTF-8 は任意の
    コードポイントを encode できるためである（``commands/console_encoding.py``）。

    ここで独自に「元の encoding のまま ``errors="replace"`` で書き直す」保険を持つのは**有害**で、
    それは #2026 が「誤った推論」として訂正した考え方そのもの（cp932 バイトが 1 つでも出ると
    desktop 側の strict UTF-8 decode が操作ごと失敗する）。保険は入口 1 箇所に寄せる。

    握るのは stream が閉じている場合（``OSError`` / ``ValueError``）だけ。tee の「素通り」が
    失敗しても記録側（ログファイル）は続ける。
    """
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.write(line + "\n")
        sys.stderr.flush()


def run_with_stderr_tee(cmd: list[str], *, cwd: str | Path, env: dict[str, str]) -> int:
    """confined 子を同期実行し exit code を返す。stderr は tee し、stdout は親の fd 1 へ素通し。

    ``subprocess.run`` の素の置き換えとして 3 つの enforcement（seatbelt / bwrap /
    windows-tool-gate）が共通で呼ぶ。**enforcement 固有の語彙を持たない**（cmd / cwd / env だけ）
    ので、seam の中立性（``run_confined`` の契約）を崩さない。

    非 0 終了のときだけ親の RunLog へ ``confined_stderr`` イベントを 1 本立てる。正常終了時の
    stderr（警告等）はファイルには残るがイベントにはしない — 失敗の run を読むときのノイズを
    増やさないため。
    """
    runlog = current_runlog()
    sink_path: Path | None = None
    if runlog is not None:
        runlog.ensure_dir()
        sink_path = runlog.confined_stderr_path
    # **この呼び出しで**出た行だけを保つ。``confined-stderr.log`` は append なので、同じ run で
    # confined 子を 2 回回すと 1 回目の行も混ざる（それは run 全体の記録として正しい）。イベントの
    # ``stderr_tail`` は「今落ちた子が何を言ったか」なので、ファイルからではなくここから取る。
    tail: deque[str] = deque(maxlen=STDERR_TAIL_LINES)

    def on_line(line: str) -> None:
        tail.append(line)
        _echo(line)
        if sink is None:
            return
        try:
            sink.write(line + "\n")
        except (OSError, ValueError):
            # 1 行の書き込み失敗で run を落とさない（RunLog の設計原則と同じ）。tail には残る。
            pass

    # ハンドルは子の生存期間だけ開いたままにする。1 行ごとに open/close すると verbose な子
    # （LLM CLI 等）で実測 200 倍の差が出るうえ、drain が遅れると stderr の pipe buffer が詰まり
    # **子が stderr の write でブロックする**。
    sink = sink_path.open("a", encoding="utf-8") if sink_path is not None else None
    try:
        # stdout はキャプチャせず親の fd 1 を明示する（モジュール docstring、#2348）。stderr だけ PIPE。
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=1, stderr=subprocess.PIPE)
        # ``stderr=subprocess.PIPE`` を渡した以上 None にはならない（型ナローイングのための表明）。
        assert proc.stderr is not None
        slot = current_child_slot()
        if slot is not None:
            slot.attach(pid=proc.pid, terminate=proc.terminate, kill=proc.kill, alive=lambda: proc.poll() is None)
        pump = threading.Thread(
            target=pump_stderr_lines,
            args=(proc.stderr, on_line),
            name="confined-stderr",
            daemon=True,
        )
        pump.start()
        rc = proc.wait()
        pump.join(timeout=_DRAIN_JOIN_TIMEOUT_S)
    finally:
        if sink is not None:
            sink.close()
    if rc != 0 and runlog is not None:
        runlog.event_sync(
            CONFINED_STDERR_EVENT,
            level="error",
            returncode=rc,
            stderr_tail="\n".join(tail) or EMPTY_STDERR,
            log=str(sink_path) if sink_path is not None else None,
        )
    return rc


def stderr_tail(*, lines: int = STDERR_TAIL_LINES) -> str:
    """走っている RunLog の ``confined-stderr.log`` 末尾（読めなければ ``EMPTY_STDERR``）。

    ``run_confined`` の戻り値は exit code だけ（seam の API を広げない）なので、失敗メッセージを
    組み立てる呼び出し側（``shepherd`` の ``confined_failure_message``）は真因をこのファイルから
    読み戻す。RunLog が無い経路（host 側に ``with RunLog`` を持たない ``shepherd lead`` 等）では
    ``EMPTY_STDERR`` を返す — そこでは tee だけが成立していて、失敗理由は端末に出ている。
    """
    runlog = current_runlog()
    if runlog is None:
        return EMPTY_STDERR
    try:
        text = runlog.confined_stderr_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return EMPTY_STDERR
    # 空行は ``pump_stderr_lines`` が既に落としているのでここでは弾かない。append なので run 中に
    # confined 子を複数回回していれば、これは**その run 全体の**末尾になる。
    return "\n".join(text.splitlines()[-lines:]) or EMPTY_STDERR
