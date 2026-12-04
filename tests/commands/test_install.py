"""Tests for install.py — DL 基盤 ``_download_file``（STT モデルの ensure は #2434 で deps ensure へ移った）。"""

from __future__ import annotations

from collections.abc import Sequence
from unittest.mock import patch

import httpx
import pytest


class _FakeStream:
    """``_download_file`` が使う ``httpx.stream()`` の最小限の代替（``raise_for_status``/
    ``iter_bytes`` を持つコンテキストマネージャ）。1 クラスで DL テストに要る失敗モードを
    すべて表現する（#1938 品質パス: ``_FakeErrorStream``/``_RaisingEnterStream`` を統合）:

    - ``enter_exc``: 接続確立自体の失敗（DNS 解決失敗等）。``__enter__`` で直ちに送出
    - ``status_error``: ``raise_for_status()`` が送出する ``httpx.HTTPStatusError``（4xx/5xx 検証用）
    - ``exc``: ストリーム中断（最後のチャンクの後で ``iter_bytes`` から送出）
    - ``status_code``: resume 判定（#1938: サーバが ``Range`` を無視して 200 で全量を返した
      場合のフォールバック）で参照される。既定の 200 は resume しない既存テストには影響しない
      （``resume_from`` が 0 のときは参照自体されない）
    """

    def __init__(
        self,
        chunks: Sequence[bytes] = (),
        exc: Exception | None = None,
        status_code: int = 200,
        enter_exc: Exception | None = None,
        status_error: httpx.HTTPStatusError | None = None,
    ) -> None:
        self._chunks = chunks
        self._exc = exc
        self.status_code = status_code
        self._enter_exc = enter_exc
        self._status_error = status_error

    def __enter__(self):
        if self._enter_exc is not None:
            raise self._enter_exc
        return self

    def __exit__(self, *exc_info):
        return False

    def raise_for_status(self):
        if self._status_error is not None:
            raise self._status_error

    def iter_bytes(self, chunk_size=8192):
        yield from self._chunks
        if self._exc is not None:
            raise self._exc


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    """``raise_for_status()`` 用の ``httpx.HTTPStatusError`` を組み立てる（4xx/5xx 検証用）。"""
    request = httpx.Request("GET", "https://example.test/asset")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(f"status {status_code}", request=request, response=response)


def _sequential_stream(*streams):
    """``httpx.stream()`` の複数回呼び出しを順に返す fake。呼び出しごとの ``headers`` を
    ``calls`` に記録するので、resume 時の ``Range`` ヘッダをテストから検証できる。"""
    calls: list[dict] = []

    def fake_stream(method, url, *, follow_redirects=True, headers=None):
        calls.append(dict(headers or {}))
        return streams[len(calls) - 1]

    return fake_stream, calls


class TestDownloadFileAtomicity:
    """#948 AC-3: 中断で残った不完全ファイルを完了と誤判定しない（rename-on-success）。"""

    def test_successful_download_renames_tmp_to_dest(self, tmp_path):
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=_FakeStream([b"complete-content"])),
        ):
            _download_file("https://example.test/model.bin", dest)

        assert dest.read_bytes() == b"complete-content"
        assert not dest.with_suffix(dest.suffix + ".part").exists()

    def test_interrupted_download_does_not_leave_dest_file(self, tmp_path):
        """DL 中に例外が起きた場合、``dest`` には何も作られない（不完全ファイルの
        存在チェックによる誤判定を構造的に防ぐ）。一時ファイルだけが残りうる。"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        broken = _FakeStream([b"partial-"], exc=ConnectionError("network dropped mid-download"))

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=broken),
            pytest.raises(ConnectionError),
        ):
            _download_file("https://example.test/model.bin", dest)

        # dest（最終パス）には決して現れない。既存の「存在すれば完了」という
        # 冪等性チェックが、不完全ファイルを完了と誤判定するリスクを構造的に防ぐ。
        assert not dest.exists()


class TestDownloadFileRetryAndResume:
    """#1938: 一過性エラーの有限回リトライと、.part を使った Range resume。"""

    def test_transient_error_then_success_completes_the_download(self, tmp_path):
        """接続断（DNS 解決失敗相当）の後、再試行で成功すれば dest が完成する。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        sleeps: list[float] = []
        fake_stream, calls = _sequential_stream(
            _FakeStream(enter_exc=httpx.ConnectError("[Errno 11001] getaddrinfo failed")),
            _FakeStream([b"complete-content"]),
        )

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=1, sleep=sleeps.append)

        assert dest.read_bytes() == b"complete-content"
        assert not dest.with_suffix(dest.suffix + ".part").exists()
        assert sleeps == [2.0]  # 既定 backoff で 1 回だけ待機
        assert calls == [{}, {}]  # 1 バイトも書けていないので Range 無し（0 から）

    def test_retries_exhausted_raises_last_error_and_keeps_part_for_future_resume(self, tmp_path):
        """既定回数リトライしても失敗すれば最後の例外を送出し、``.part`` は削除しない（#1938）。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        sleeps: list[float] = []
        always_fail = _FakeStream([b"partial"], exc=httpx.ReadTimeout("The read operation timed out"), status_code=206)

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=always_fail),
            pytest.raises(httpx.ReadTimeout),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=2, sleep=sleeps.append)

        assert not dest.exists()  # 不変則（dest 存在＝常に完全）は維持
        part = dest.with_suffix(dest.suffix + ".part")
        assert part.exists()  # 削除しない。次回の resume 起点として残す
        assert part.stat().st_size > 0
        assert len(sleeps) == 2  # max_retries 回だけ待機（初回 + 2 リトライ = 計3試行）

    def test_partial_progress_is_resumed_via_range_header(self, tmp_path):
        """中断で書けた分は次の試行で ``Range`` resume され、ゼロから取り直さない（#1938）。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        fake_stream, calls = _sequential_stream(
            _FakeStream([b"first-half-"], exc=httpx.ReadTimeout("timed out")),
            _FakeStream([b"second-half"], status_code=206),
        )

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=1, sleep=lambda s: None)

        assert dest.read_bytes() == b"first-half-second-half"
        assert calls[0] == {}
        assert calls[1] == {"Range": "bytes=11-"}  # len(b"first-half-") == 11

    def test_server_ignoring_range_falls_back_to_full_restart(self, tmp_path):
        """サーバが Range を無視し 200 で全量を返した場合は先頭から書き直す（安全側）。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        # サーバは Range を無視し、常に既定の status_code=200 で全量を返す。
        fake_stream, calls = _sequential_stream(
            _FakeStream([b"first-chunk-"], exc=httpx.ReadTimeout("timed out")),
            _FakeStream([b"full-content-from-scratch"], status_code=200),
        )

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=1, sleep=lambda s: None)

        assert dest.read_bytes() == b"full-content-from-scratch"
        assert calls[1] == {"Range": "bytes=12-"}  # 送ったヘッダは 12 バイト目以降だが

    def test_resume_with_sha256_verifies_digest_across_resumed_bytes(self, tmp_path):
        """SHA256 検証ありでも resume 後に正しいダイジェストで検証される（#1938）。 # [LOGIC]"""
        import hashlib

        from doggies.commands.install import _download_file

        dest = tmp_path / "whisper-bin-x64.zip"
        content = b"whisper-cpp-release-zip"
        expected_digest = hashlib.sha256(content).hexdigest()
        first_part, second_part = content[:10], content[10:]
        fake_stream, calls = _sequential_stream(
            _FakeStream([first_part], exc=httpx.ConnectError("dropped")),
            _FakeStream([second_part], status_code=206),
        )

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
        ):
            _download_file(
                "https://example.test/w.zip", dest, sha256=expected_digest, max_retries=1, sleep=lambda s: None
            )

        assert dest.read_bytes() == content
        assert calls[1] == {"Range": f"bytes={len(first_part)}-"}

    def test_sha256_mismatch_is_not_retried(self, tmp_path):
        """SHA256 不一致は一過性エラーではないので即座に送出する（回帰なし）。 # [LOGIC]"""
        import hashlib

        from doggies.commands.install import _download_file

        dest = tmp_path / "whisper-bin-x64.zip"
        fake_stream, calls = _sequential_stream(_FakeStream([b"tampered"]))

        def no_sleep(_seconds):
            raise AssertionError("SHA256 不一致はリトライしないので sleep は呼ばれない")

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
            pytest.raises(ValueError, match="SHA256"),
        ):
            _download_file(
                "https://example.test/w.zip",
                dest,
                sha256=hashlib.sha256(b"real-content").hexdigest(),
                max_retries=3,
                sleep=no_sleep,
            )
        assert len(calls) == 1
        assert not dest.with_suffix(dest.suffix + ".part").exists()

    def test_http_404_is_not_retried(self, tmp_path):
        """恒久的な HTTP エラー（4xx）は再試行せず即座に送出する。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        fake_stream, _calls = _sequential_stream(_FakeStream(status_error=_http_status_error(404)))

        def no_sleep(_seconds):
            raise AssertionError("404 はリトライしないので sleep は呼ばれない")

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
            pytest.raises(httpx.HTTPStatusError),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=3, sleep=no_sleep)

    def test_http_503_is_retried_then_succeeds(self, tmp_path):
        """一過性の 5xx はリトライ対象（AC: 429/5xx はリトライ）で、回復すれば完了する。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        fake_stream, calls = _sequential_stream(
            _FakeStream(status_error=_http_status_error(503)),
            _FakeStream([b"ok-content"]),
        )

        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", side_effect=fake_stream),
        ):
            _download_file("https://example.test/model.bin", dest, max_retries=1, sleep=lambda s: None)

        assert dest.read_bytes() == b"ok-content"
        assert len(calls) == 2


class TestDownloadFileChecksum:
    """#1478-AC9: pin した配布物は SHA256 を検証し、不一致なら置かない。"""

    _CONTENT = b"whisper-cpp-release-zip"

    def _digest(self) -> str:
        import hashlib

        return hashlib.sha256(self._CONTENT).hexdigest()

    def test_matching_digest_places_the_file(self, tmp_path):
        """検証を通れば従来どおり dest に置かれる。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "whisper-bin-x64.zip"
        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=_FakeStream([self._CONTENT])),
        ):
            _download_file("https://example.test/w.zip", dest, sha256=self._digest())
        assert dest.read_bytes() == self._CONTENT

    def test_mismatching_digest_raises_and_places_nothing(self, tmp_path):
        """改竄・差し替えされた配布物は dest にも .part にも残さない。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "whisper-bin-x64.zip"
        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=_FakeStream([b"tampered"])),
            pytest.raises(ValueError, match="SHA256"),
        ):
            _download_file("https://example.test/w.zip", dest, sha256=self._digest())
        assert not dest.exists()
        assert not dest.with_suffix(dest.suffix + ".part").exists()

    def test_omitted_digest_skips_verification(self, tmp_path):
        """ggml モデル（ハッシュ非公開）は従来どおり検証なしで通る（回帰ガード）。 # [LOGIC]"""
        from doggies.commands.install import _download_file

        dest = tmp_path / "model.bin"
        with (
            patch("doggies.commands.install.console"),
            patch("httpx.stream", return_value=_FakeStream([b"anything"])),
        ):
            _download_file("https://example.test/model.bin", dest)
        assert dest.read_bytes() == b"anything"
