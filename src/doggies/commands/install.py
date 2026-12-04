"""DL 基盤（`_download_file`）。

対話ウィザード（`doggies install`）は #1233 で、STT モデルを揃える旧トップレベルコマンドは #2434 で廃止された
（STT モデルの取得は `doggies deps ensure --stt-models` = `shepherd setup` のアセット宣言へ一本化）。
本モジュールに残るのは `commands/shepherd/setup.py` が import・再利用する
`_download_file` のみ。
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from rich.console import Console

console = Console(highlight=False)

# 一過性 DL エラーのリトライ上限（初回 + この回数 = 最大試行回数）と試行間の固定待機秒
# （#1938）。async turn 向けの環境変数化された耐障害設定（別の犬の ``ResilienceConfig``）は
# 対象が非同期 LLM turn でドメインが異なるため流用しない。単発の同期 DL には固定値で十分（YAGNI、grill 決定 #1）。
_DOWNLOAD_MAX_RETRIES = 3
_DOWNLOAD_RETRY_BACKOFF_SECONDS = 2.0

# リトライ対象にする HTTP ステータス（429 と 5xx。4xx はリトライしても直らない、grill 決定 #2）。
_DOWNLOAD_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def _is_retryable_download_error(exc: Exception) -> bool:
    """一過性の DL エラーか（真＝リトライ対象）。

    接続断・DNS 解決失敗・タイムアウト（``httpx.TransportError`` 系）と、429/5xx の
    HTTP エラーのみを対象にする。SHA256 不一致や 4xx（429 除く）は再試行しても直らないため
    対象外（grill 決定 #2）。実測（#1938）の "The read operation timed out" /
    "[Errno 11001] getaddrinfo failed" はいずれも ``httpx.TransportError`` のサブクラスとして
    観測される。
    """
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _DOWNLOAD_RETRYABLE_STATUS_CODES
    return False


def _resume_state(tmp_dest: Path, sha256: str | None) -> tuple[int, str, "hashlib._Hash | None"]:
    """既存 ``.part`` から resume 開始点（バイト数）・書き込みモード・先読み済み digest を求める。

    ``.part`` が無い/空なら resume せず新規 DL 相当（``resume_from=0``, ``mode="wb"``）を返す。
    SHA256 検証があり resume する場合は、既存バイトを読み直してダイジェストへ先に投入しておく
    （#1938。resume 後も最終検証が正しく通るようにするため）。
    """
    try:
        resume_from = tmp_dest.stat().st_size
    except FileNotFoundError:
        resume_from = 0
    if not resume_from:
        return 0, "wb", (hashlib.sha256() if sha256 is not None else None)
    digest = hashlib.sha256() if sha256 is not None else None
    if digest is not None:
        with open(tmp_dest, "rb") as existing:
            for chunk in iter(lambda: existing.read(1024 * 1024), b""):
                digest.update(chunk)
    return resume_from, "ab", digest


def _stream_to_file(
    url: str,
    tmp_dest: Path,
    resume_from: int,
    mode: str,
    digest: "hashlib._Hash | None",
) -> tuple[int, "hashlib._Hash | None"]:
    """DL 1 試行分。``.part`` へ書き込み、書き終えたバイト数と digest を返す。

    ``resume_from`` が非 0 でもサーバが ``Range`` を無視して 200 で全量を返した場合は、
    先頭から書き直す（安全側フォールバック。#1938）。
    """
    headers = {"Range": f"bytes={resume_from}-"} if resume_from else {}
    with httpx.stream("GET", url, follow_redirects=True, headers=headers) as resp:
        if resume_from and resp.status_code == 200:
            resume_from, mode = 0, "wb"
            digest = hashlib.sha256() if digest is not None else None
        resp.raise_for_status()
        with open(tmp_dest, mode) as f:
            total = resume_from
            for chunk in resp.iter_bytes(chunk_size=8192):
                f.write(chunk)
                if digest is not None:
                    digest.update(chunk)
                total += len(chunk)
    return total, digest


def _download_file(
    url: str,
    dest: Path,
    sha256: str | None = None,
    *,
    max_retries: int = _DOWNLOAD_MAX_RETRIES,
    retry_backoff: float = _DOWNLOAD_RETRY_BACKOFF_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """ファイルを一時パスへ DL し、成功時のみ ``dest`` へ rename する（#948）。

    中断（Ctrl-C・プロセス kill・ネットワーク断）で ``dest`` に不完全なファイルが
    残ると、冪等性チェック（ファイル存在のみで判定）がそれを「完了」と誤判定して
    しまう。一時パス（``.part`` サフィックス）へ書き、``os.replace`` は完全に
    書き切れた場合にのみ実行することで、``dest`` の存在＝常に完全なファイルを保証する
    （この不変則は resume 導入後も変わらない。``.part`` の中間状態がどうであれ ``dest``
    は最後の一括 ``os.replace`` でしか現れない）。

    ``sha256`` を渡すと、rename の前にダイジェストを検証する（#1478）。不一致なら一時
    ファイルを捨てて送出するので、検証に落ちた中身が ``dest`` に置かれることはない。
    pin した実行ファイル配布物（whisper.cpp のリリース zip）と、``Model.sha256`` を宣言した文字起こしの
    モデル（取得元の commit を固定した Qwen3-ASR。#3172）で使う。取得元を固定していない whisper.cpp 用の
    ggml モデルでは省略する。

    一過性エラー（``_is_retryable_download_error``）は ``max_retries`` 回まで再試行する
    （``_resume_state`` / ``_stream_to_file`` 参照）。再試行・および ``.part`` が残った状態での
    再呼び出し（1 asset 失敗を畳んで次回 ``shepherd setup`` を再実行するケース）のいずれでも、
    既存 ``.part`` を **削除せず** ``Range`` ヘッダで続きから resume する（#1938。「dest 存在＝
    常に完全」の不変則に反しない ``.part`` 側だけの最適化）。非一過性エラー（SHA256 不一致・
    4xx 等）は従来どおり即座に送出する。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix(dest.suffix + ".part")

    attempt = 0
    while True:
        attempt += 1
        # ``.part`` サイズ・digest はディスクから毎試行読み直す（intra-call retry で
        # メモリ上の digest を使い回す最適化も検討したが、「サーバが Range を無視して
        # 200 で全量を返す」フォールバック直後に例外が起きると、その reset を呼び出し元へ
        # 伝え損ねて digest が dest の実バイトとズレる恐れがある。SHA256 検証対象は
        # whisper.cpp zip（数十MB）と、sha256 を宣言したモデル（Qwen3-ASR、約 645 MB。#3172）で、
        # 再読み込みは再試行のときだけ（数秒）なので（grill 決定 #4）、正しさを優先してディスク起点のまま単純に保つ。
        resume_from, mode, digest = _resume_state(tmp_dest, sha256)
        try:
            total, digest = _stream_to_file(url, tmp_dest, resume_from, mode, digest)
        except Exception as exc:  # noqa: BLE001  一過性エラーだけを下で選別してリトライする
            if _is_retryable_download_error(exc) and attempt <= max_retries:
                console.print(
                    f"  [yellow][!][/] ダウンロードが一時的に失敗しました"
                    f"（{attempt}/{max_retries} 回目の再試行を待機中）: {exc}"
                )
                sleep(retry_backoff)
                continue
            raise
        break

    if digest is not None and digest.hexdigest() != sha256:
        tmp_dest.unlink(missing_ok=True)
        raise ValueError(f"SHA256 が一致しません: {url}\n  expected: {sha256}\n  actual:   {digest.hexdigest()}")
    os.replace(tmp_dest, dest)
    console.print(f"  ダウンロード完了 ({total // 1024 // 1024} MB)")
