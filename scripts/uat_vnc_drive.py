#!/usr/bin/env python3
"""mac mini の `uat` セッションを VNC 経由で操作する desktop UAT 用ドライバ（正本）。

これは `~/.claude/skills/uat-mac-mini/scripts/` の個人 skill から呼ばれる実体であり、
doggies の desktop UAT が依存する道具として本リポジトリで版管理する（#1839）。

## なぜ専用ドライバが要るか（2026-08-19 実測・#1839）

`vncdotool` は **RAW エンコーディング固定**（`vncdotool/client.py:153`）で、
1キャプチャ＝1920×1080×4＝**8,294,400 B** を毎回運ぶ。MBA↔mac mini の実効帯域は
0.65〜2.3 MB/s しか出ないことがあり（無線が 2.4GHz に落ちると顕著）、全画面1枚に
3.56〜12.32 秒かかる。`uat_vnc.py precheck` は 2枚=16.6MB を 60 秒の中で、
`uat_seq.py login shot:…` は 3枚=24.9MB を Bash tool の 10 分の中で運ぼうとするため、
リンクが細ると「固まった」ように見えて落ちる。**サーバ側の不具合ではない。**

本ドライバは転送量そのものを落とす。

- **ZRLE を使う** — Apple screensharingd は対応。全画面 8.29MB → 3.03MB、描画は RAW と一致
  （HEXTILE は非対応で RAW にフォールバックするので使わない）
- **状態判定は部分矩形で撮る** — `framebufferUpdateRequest(x, y, w, h, incremental=False)` を
  Apple のサーバも honor する。64×32 のプローブは ZRLE で数 KB。全画面 RAW の 1/800 以下。
  素の `captureRegion` は**転送量を減らさない**（常に全画面を要求して Pillow で切るだけ）
- **`incremental=1` は使わない** — 対象領域が静止しているとサーバは応答を保留する（RFB の仕様）。
  実測で 25 秒・0 バイト。プローブに使うと必ず詰まる
- **タイムアウトを張る** — `vncdotool` は空の FramebufferUpdate（nrects=0 / LastRect のみ）を
  受けると `rfb.py:_doConnection` が `commitUpdate` を呼ばず deferred が永久に解決しない。
  proxy 呼び出しごとの timeout（`UAT_CALL_TIMEOUT`、既定 120 秒）で必ず抜ける

否定済みの旧説を信じないこと: 「1接続で最初の1枚しか撮れない」「1枚目より前にポインタを
動かすと以降返らない」「screensharing 再起動の効果は1接続分」は 2026-08-19 の再実測で
すべて否定された（1接続で全画面 25/25 枚成功・ポインタ先行は無害）。

## 使い方

    export SHARED_PW=$(ssh mac-mini 'cat ~/.vnc_uat_pw')
    export ACCOUNT_PW=$(ssh mac-mini 'cat ~/.vnc_uat_account_pw')
    uvx --with vncdotool --with pillow python3 scripts/uat_vnc_drive.py ./shots \
        login shot:after-unlock

    # 転送量の実測（#1839 AC-2）: RAW 全画面 / ZRLE 全画面 / ZRLE 部分矩形を並べて出す
    uvx --with vncdotool --with pillow python3 scripts/uat_vnc_drive.py measure ./shots

アクション:
    login              ロック画面の状態をピクセルプローブで判定して解除する
    shot:<名前>        全画面キャプチャ（ZRLE・約 3MB）。証跡用。撮りすぎない
    region:<名前>,<x>,<y>,<w>,<h>
                       部分矩形キャプチャ（数 KB〜）。画面の一部だけ見たいときはこちら
    probe:<x>,<y>      1画素の RGB を出す（デバッグ用）
    click:<x>,<y> / dblclick:<x>,<y> / move:<x>,<y> / scroll:<x>,<y>,<n>
    key:<spec>         `return` `esc` `cmd-space` `cmd-shift-g` など
    type:<文字列> / type-env:<環境変数名>（秘密を argv に出さない）
    sleep:<秒>
    watch:<総秒>,<間隔>,<接頭辞>
                       一定間隔で撮り続ける。既定は部分矩形ではなく全画面なので、
                       `UAT_WATCH_REGION=x,y,w,h` を渡して転送量を落とせる

環境変数:
    SHARED_PW          共有VNCパスワード（必須）
    ACCOUNT_PW         uat アカウントのログインパスワード（`login` に必要）
    VNC_HOST           既定 mac-mini.tailff2e19.ts.net（tailnet を移ると変わる）
    UAT_TIMEOUT        シーケンス全体の上限秒（既定 600）
    UAT_CALL_TIMEOUT   VNC 呼び出し1回の上限秒（既定 120）
    UAT_ENCODING       raw / zrle（既定 zrle）。計測・比較用
"""

from __future__ import annotations

import os
import signal
import sys
import time

TIMEOUT = int(os.environ.get("UAT_TIMEOUT", "600"))
CALL_TIMEOUT = float(os.environ.get("UAT_CALL_TIMEOUT", "120"))


def _timeout_handler(signum, frame):
    print("TIMEOUT", flush=True)
    os._exit(1)


signal.signal(signal.SIGALRM, _timeout_handler)
signal.alarm(TIMEOUT)

from PIL import Image, ImageChops  # noqa: E402
from twisted.internet.defer import Deferred  # noqa: E402
from twisted.python.failure import Failure  # noqa: E402
from vncdotool import api, rfb  # noqa: E402
from vncdotool.client import VNCDoToolClient, VNCDoToolFactory  # noqa: E402

# 共有VNCパスワード(type 2)を強制する。type 30 (Apple DH) は uat に対して不安定。
rfb.RFBClient.SUPPORTED_AUTHS = {rfb.AuthTypes.NONE, rfb.AuthTypes.VNC_AUTHENTICATION}

HOST = os.environ.get("VNC_HOST", "mac-mini.tailff2e19.ts.net")

# ロック画面の判定点（1920x1080）。SKILL.md の表と同じ実測値。
# メニューバーは半透明なので、ロック中(50,127,182) と解除後(73,120,178) が離れない。
# ここでロック判定をしてはいけない（旧実装の誤り）。判定は FIELD_RECT の見た目で行う。
LOGIN_FIELD_XY = (957, 981)  # 欄あり=(192,219,200) 明るい / 欄なし=(108,138,119)
USERROW_XY = (1000, 825)  # 一覧=(176,194,191) 明るい / 単独=(86,136,125)
AVATAR_XY = (960, 890)
LIST_UAT_XY = (890, 891)
FIELD_RECT = (860, 962, 200, 40)  # パスワード欄の箱だけ（下のヒント文言は含めない）

MODS = {"cmd": "super", "super": "super", "shift": "shift", "ctrl": "ctrl", "alt": "alt", "opt": "alt"}


class DriveClient(VNCDoToolClient):
    """ZRLE ＋ 部分矩形要求ができる VNCDoToolClient。

    素の `VNCDoToolClient` は encoding が RAW 固定で、部分取得の API も
    「全画面を要求して Pillow で切る」実装しか持たない。ここで足しているのは
    (1) encoding の差し替え (2) 実際に部分矩形だけを要求する `probeRegion`
    (3) 受信バイト数の計測、の3点だけ。
    """

    encoding = rfb.Encoding.ZRLE
    # クラス属性として宣言しておくこと。api の proxy は `getattr(factory.protocol, name)`
    # ＝**クラス**を先に引くので、インスタンスにしか無い属性はメインスレッドから読めない。
    rx_bytes = 0
    _grab = False
    # 呼び出しの戻り値は proxy がそのまま接続 deferred の次の入力にするので、
    # メソッドは必ず self を返し、値はインスタンス属性で受け渡す（int を返すと
    # 以降の呼び出しが `self` に int を渡されて壊れる）。
    last_probe = None
    last_bytes = 0

    def connectionMade(self) -> None:
        super().connectionMade()
        self.rx_bytes = 0
        self._grab = False
        self._grabbed: list[tuple[int, int, Image.Image]] = []

    def dataReceived(self, data: bytes) -> None:
        self.rx_bytes += len(data)
        super().dataReceived(data)

    def updateRectangle(self, x: int, y: int, width: int, height: int, data: bytes) -> None:
        if not data:
            return
        if self._grab:
            # ZRLE は 64x64 タイル単位で updateRectangle を呼ぶので、全タイルを拾う。
            self._grabbed.append((x, y, Image.frombytes("RGB", (width, height), data, "raw", self.image_mode)))
        if self.screen is None and (x or y):
            # 部分矩形が接続後の最初の更新だと、素の実装は原点を捨ててそのタイルを
            # screen そのものにしてしまう（以降の captureScreen が壊れる）。先に実寸の
            # 黒画布を置いておく。
            self.screen = Image.new("RGB", (self.width, self.height), "black")
        super().updateRectangle(x, y, width, height, data)

    def refreshRegion(self, x: int, y: int, w: int, h: int) -> Deferred:
        """指定矩形だけを非増分で要求する（`refreshScreen` の部分版）。"""
        d = self.deferred = Deferred()
        self.framebufferUpdateRequest(x, y, w, h, incremental=False)
        return d

    def probeRegion(self, x: int, y: int, w: int, h: int) -> Deferred:
        """指定矩形を撮り、(タイル一覧, 受信バイト数) を返す。screen には残さない。"""
        x = max(0, min(int(x), self.width - 1))
        y = max(0, min(int(y), self.height - 1))
        w = max(1, min(int(w), self.width - x))
        h = max(1, min(int(h), self.height - y))
        before = self.rx_bytes
        self._grabbed = []
        self._grab = True
        d = self.refreshRegion(x, y, w, h)

        def done(res):
            self._grab = False
            if isinstance(res, Failure):
                return res
            self.last_probe = (self._grabbed, self.rx_bytes - before)
            self.last_bytes = self.rx_bytes - before
            return self

        d.addBoth(done)
        return d

    def captureScreenMeasured(self, fp) -> Deferred:
        """全画面キャプチャ。戻り値に受信バイト数を添える。"""
        before = self.rx_bytes
        d = self.refreshScreen(False)

        def save(_):
            assert self.screen is not None
            self.screen.save(fp)
            self.last_bytes = self.rx_bytes - before
            return self

        d.addCallback(save)
        return d


class DriveFactory(VNCDoToolFactory):
    protocol = DriveClient


# ---------------------------------------------------------------- helpers


def connect(encoding: str | None = None):
    enc = (encoding or os.environ.get("UAT_ENCODING", "zrle")).lower()
    DriveClient.encoding = rfb.Encoding.RAW if enc == "raw" else rfb.Encoding.ZRLE
    return api.connect(
        HOST,
        password=os.environ["SHARED_PW"],
        factory_class=DriveFactory,
        timeout=CALL_TIMEOUT,
    )


def probe_pixel(client, x: int, y: int, w: int = 64, h: int = 32):
    """1画素の RGB を部分矩形要求で取る。戻り値は ((r,g,b), 受信バイト数)。"""
    client.probeRegion(x - w // 2, y - h // 2, w, h)
    tiles, nbytes = client.last_probe
    for tx, ty, img in tiles:
        if tx <= x < tx + img.width and ty <= y < ty + img.height:
            return img.getpixel((x - tx, y - ty)), nbytes
    rects = [(tx, ty, im.width, im.height) for tx, ty, im in tiles]
    raise RuntimeError(f"probe({x},{y}) が返り矩形に含まれない: {rects}")


def _bright(px, floor: int = 160) -> bool:
    return min(px) > floor


def grab_region(client, x: int, y: int, w: int, h: int):
    """部分矩形を1枚の Image にして返す。戻り値は (Image, 左上座標, 受信バイト数)。"""
    client.probeRegion(x, y, w, h)
    tiles, nbytes = client.last_probe
    if not tiles:
        raise RuntimeError(
            "矩形が返らなかった。incremental=True で要求していないか確認する（静止領域だとサーバは応答を保留する）"
        )
    x0 = min(t[0] for t in tiles)
    y0 = min(t[1] for t in tiles)
    x1 = max(t[0] + t[2].width for t in tiles)
    y1 = max(t[1] + t[2].height for t in tiles)
    canvas = Image.new("RGB", (x1 - x0, y1 - y0), "black")
    for tx, ty, img in tiles:
        canvas.paste(img, (tx - x0, ty - y0))
    return canvas, (x0, y0), nbytes


def _diff_ratio(a: Image.Image, b: Image.Image) -> float:
    """2枚の差分画素の割合。同サイズ前提。"""
    if a.size != b.size:
        return 1.0
    diff = ImageChops.difference(a, b).convert("L")
    changed = sum(diff.histogram()[9:])
    return changed / (a.width * a.height)


def do_login(client) -> bool:
    """ロック画面を解除する。成功したら True。

    実測（2026-08-19）で分かっていること:

    - **ロックは「無操作」ではなく「VNC 切断」で起こる**ので、新しい接続はほぼ必ず
      ロック画面から始まる。login と本番操作は同じシーケンスに入れること
    - ロック画面は3状態あり当たり判定の x が違う。(b) でアバターを押すと一覧に戻るので
      「全部押す」戦略は取れない
    - **メニューバーの色でロック判定してはいけない**。メニューバーは半透明で、
      ロック画面の壁紙（青）と解除後の色が (50,127,182) と (73,120,178) までしか
      離れない。旧実装のこの判定は誤検知する
    - **クリック直後に打鍵しても、欄にフォーカスが入っていないと全部捨てられる**
      （実測: 15文字打った後に Enter で「ログインするにはパスワードが必要です」＝欄は空）。
      待ち時間を伸ばす代わりに、捨て駒を1文字打って欄が変化したかを部分矩形で確かめる
    """
    field, origin, n = grab_region(client, *FIELD_RECT)
    empty_field = field
    # サーバは要求より外側に丸めた矩形を返すので、原点は返り値のものを使う。
    fpx = field.getpixel((LOGIN_FIELD_XY[0] - origin[0], LOGIN_FIELD_XY[1] - origin[1]))
    print(f"   field{LOGIN_FIELD_XY}={fpx} ({n}B)", flush=True)

    if not _bright(fpx):
        rpx, n = probe_pixel(client, *USERROW_XY)
        print(f"   row{USERROW_XY}={rpx} ({n}B)", flush=True)
        if not _bright(rpx):
            # (a) アバターのみ、あるいはそもそもロック画面ではない。ここで当てずっぽうに
            # クリック／打鍵すると、解除済みセッションのアプリにパスワードを打ち込む。
            print(
                "   ロック画面と判定できない。パスワードは打たない。`region:` で画面を撮って状態を確かめること",
                flush=True,
            )
            return False
        print(f"   lock state (c) 一覧 -> click {LIST_UAT_XY}", flush=True)
        client.mouseMove(*LIST_UAT_XY)
        client.mousePress(1)
        time.sleep(3.0)
        empty_field, _, _ = grab_region(client, *FIELD_RECT)

    # 欄にフォーカスが入ったことを、捨て駒1文字が映るかどうかで確かめる。
    focused = False
    for attempt in (1, 2):
        client.mouseMove(*LOGIN_FIELD_XY)
        client.mousePress(1)
        time.sleep(0.8 * attempt)
        client.keyPress("x")
        time.sleep(0.5)
        probe, _, _ = grab_region(client, *FIELD_RECT)
        if _diff_ratio(probe, empty_field) > 0.002:
            focused = True
            break
        print(f"   フォーカスが入っていない（試行 {attempt}）", flush=True)
    if not focused:
        print("   パスワード欄にフォーカスが入らない。中止する", flush=True)
        return False

    do_key(client, "cmd-a")
    client.keyPress("bsp")
    time.sleep(0.3)
    do_type(client, os.environ["ACCOUNT_PW"])
    time.sleep(0.5)
    client.keyPress("return")
    time.sleep(8)

    after, _, n = grab_region(client, *FIELD_RECT)
    if _diff_ratio(after, empty_field) < 0.02:
        # 失敗すると欄は空に戻るので、打つ前の空欄と一致する。
        print(f"   まだロック画面。ログイン失敗 ({n}B)", flush=True)
        return False
    print(f"   unlocked ({n}B)", flush=True)
    return True


def do_key(client, spec: str) -> None:
    *mods, base = spec.split("-")
    mods = [MODS[m] for m in mods]
    for m in mods:
        client.keyDown(m)
    client.keyPress(base)
    for m in reversed(mods):
        client.keyUp(m)
    time.sleep(0.4)


def do_type(client, text: str) -> None:
    for ch in text:
        if ch == "/":
            client.keyPress("fslash")  # 生の '/' は IME 経由で全角「／」等に化ける
        elif ch == " ":
            client.keyPress("space")
        else:
            client.keyPress(ch)
        time.sleep(0.02)


def save_region(client, path: str, x: int, y: int, w: int, h: int) -> int:
    canvas, _, nbytes = grab_region(client, x, y, w, h)
    canvas.save(path)
    return nbytes


# ---------------------------------------------------------------- measure


def measure(outdir: str) -> int:
    """RAW 全画面 / ZRLE 全画面 / ZRLE 部分矩形の転送量と所要時間を並べて出す（#1839 AC-2）。

    「サーバは応答している（矩形ヘッダも画素も届く）／payload が流れ切らないだけ」を
    数字で示すための計測。旧本文の『2枚目のキャプチャが TimeoutError になる』は再現しない。
    """
    os.makedirs(outdir, exist_ok=True)
    rows = []

    try:
        # encoding は接続時のハンドシェイクで決まるので、比較には接続をやり直す。
        # reactor は一度 stop すると再起動できないので api.shutdown() は最後に1回だけ。
        for label, enc in (("RAW", "raw"), ("ZRLE", "zrle")):
            client = connect(enc)
            try:
                t0 = time.time()
                client.captureScreenMeasured(os.path.join(outdir, f"_measure-full-{enc}.png"))
                n, dt = client.last_bytes, time.time() - t0
                rows.append((f"{label} 全画面 1920x1080", n, dt))

                t0 = time.time()
                n = save_region(client, os.path.join(outdir, f"_measure-region-{enc}.png"), 0, 0, 200, 120)
                dt = time.time() - t0
                rows.append((f"{label} 部分矩形 200x120", n, dt))
            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass
                time.sleep(1)
    finally:
        try:
            api.shutdown()
        except Exception:
            pass

    print()
    print(f"{'measurement':32} {'received':>12} {'seconds':>9} {'MB/s':>7}")
    for label, n, dt in rows:
        print(f"{label:32} {n:12,} {dt:9.2f} {n / dt / 1e6:7.2f}")
    print()
    print("全画面 RAW を基準にした比:")
    base = rows[0][1]
    for label, n, _dt in rows:
        print(f"  {label:32} {base / n:8.1f}x 少ない")
    return 0


# ---------------------------------------------------------------- main


def _capture_action(client, outdir: str, cmd: str, arg: str) -> bool:
    """撮る系のアクション。処理したら True。"""
    if cmd == "shot":
        time.sleep(0.6)
        client.captureScreenMeasured(os.path.join(outdir, f"{arg}.png"))
        print(f"   {arg}.png {client.last_bytes:,}B", flush=True)
    elif cmd == "region":
        name, x, y, w, h = arg.split(",")
        n = save_region(client, os.path.join(outdir, f"{name}.png"), int(x), int(y), int(w), int(h))
        print(f"   {name}.png {n:,}B", flush=True)
    elif cmd == "probe":
        x, y = (int(v) for v in arg.split(","))
        px, n = probe_pixel(client, x, y)
        print(f"   ({x},{y}) = {px} ({n}B)", flush=True)
    elif cmd == "watch":
        # uat セッションは VNC 切断でロックされる。接続を保ったまま一定間隔で撮る。
        total, interval, prefix = arg.split(",")
        total, interval = float(total), float(interval)
        region = os.environ.get("UAT_WATCH_REGION")
        n_shot, elapsed = 0, 0.0
        while elapsed < total:
            client.keyPress("shift")  # 文字入力にならない無害キーで idle を潰す
            time.sleep(interval)
            elapsed += interval
            n_shot += 1
            path = os.path.join(outdir, f"{prefix}{n_shot:02d}.png")
            if region:
                rx, ry, rw, rh = (int(v) for v in region.split(","))
                nb = save_region(client, path, rx, ry, rw, rh)
            else:
                client.captureScreenMeasured(path)
                nb = client.last_bytes
            print(f"   watch {prefix}{n_shot:02d} t+{int(elapsed)}s {nb:,}B", flush=True)
    else:
        return False
    return True


def _input_action(client, cmd: str, arg: str) -> bool:
    """入れる系のアクション。処理したら True。"""
    if cmd in ("click", "dblclick", "move"):
        x, y = (int(v) for v in arg.split(","))
        client.mouseMove(x, y)
        if cmd == "click":
            client.mousePress(1)
            time.sleep(0.8)
        elif cmd == "dblclick":
            client.mousePress(1)
            time.sleep(0.15)
            client.mousePress(1)
            time.sleep(0.8)
    elif cmd == "scroll":
        x, y, n = (int(v) for v in arg.split(","))
        client.mouseMove(x, y)
        time.sleep(0.3)
        button = 5 if n > 0 else 4  # ホイールは button 4(up)/5(down)
        for _ in range(abs(n)):
            client.mousePress(button)
            time.sleep(0.12)
        time.sleep(0.6)
    elif cmd == "key":
        do_key(client, arg)
    elif cmd == "type":
        do_type(client, arg)
    elif cmd == "type-env":
        do_type(client, os.environ[arg])
    elif cmd == "sleep":
        time.sleep(float(arg))
    else:
        return False
    return True


def run(client, outdir: str, actions: list[str]) -> int:
    t0 = time.time()
    for act in actions:
        cmd, _, arg = act.partition(":")
        shown = "<hidden>" if cmd == "type-env" else arg
        t_act = time.time()
        print(f"-> {cmd}:{shown}", flush=True)

        if cmd == "login":
            if not do_login(client):
                return 1
        elif not _capture_action(client, outdir, cmd, arg) and not _input_action(client, cmd, arg):
            print(f"unknown action: {act}")
            return 1

        # 遅いときは必ず回線。どのアクションで待たされたかを残す（#1839）。
        dt = time.time() - t_act
        if dt > 5:
            print(f"   ({dt:.1f}s)", flush=True)

    print(f"DONE ({client.rx_bytes:,}B received, {time.time() - t0:.1f}s)", flush=True)
    return 0


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    if sys.argv[1] == "measure":
        return measure(sys.argv[2])

    outdir = sys.argv[1]
    actions = sys.argv[2:]
    os.makedirs(outdir, exist_ok=True)

    client = connect()
    print(f"connected {HOST} encoding={DriveClient.encoding!r}", flush=True)
    try:
        return run(client, outdir, actions)
    finally:
        # 明示的に落とさないと twisted の reactor スレッドが残ってプロセスが終了せず、
        # 次回起動分と接続を奪い合って framebuffer が更新されなくなる。
        try:
            client.disconnect()
        except Exception:
            pass
        try:
            api.shutdown()
        except Exception:
            pass
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main())
