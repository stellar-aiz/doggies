"""会議 Bot のアバター映像を ffmpeg なしで作り、作れないときは理由を残す（#2171）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageOps

from doggies.commands.shepherd import browser
from doggies.commands.shepherd.browser import _DEFAULT_AVATAR, _avatar_video, _chromium_args

W, H = 640, 480
FAKE_VIDEO_FLAG = "--use-file-for-fake-video-capture="


@pytest.fixture
def events(monkeypatch):
    recorded: list[tuple[str, dict]] = []

    class _FakeRunLog:
        def event_sync(self, event: str, **payload) -> None:
            recorded.append((event, payload))

    monkeypatch.setattr(browser, "current_runlog", lambda: _FakeRunLog())
    return recorded


def _open(png: Path | None):
    """``_avatar_video`` に入り、作った映像のパスと中身（あれば）を返して抜ける。"""

    async def run():
        async with _avatar_video(png) as video:
            return video, (video.read_bytes() if video is not None else None)

    return asyncio.run(run())


def _luma(data: bytes) -> np.ndarray:
    """1 フレームだけの y4m から輝度（Y）面を取り出す。白は 235、赤は 81（BT.601 limited）。"""
    header, marker, frame = data.split(b"\n", 2)
    assert header.split()[1:3] == [b"W640", b"H480"]
    assert marker == b"FRAME"
    assert len(frame) == W * H * 3 // 2  # 1 フレームだけ
    return np.frombuffer(frame[: W * H], dtype=np.uint8).reshape(H, W)


def test_ffmpeg_missing_still_makes_avatar_video(monkeypatch, events):
    """AC-1: ffmpeg が PATH に無くても既定アバターの映像が作られ、起動引数に乗る。"""
    monkeypatch.setenv("PATH", "")

    video, data = _open(_DEFAULT_AVATAR)

    assert video is not None and data is not None
    assert f"{FAKE_VIDEO_FLAG}{video}" in _chromium_args(video)
    assert not video.exists(), "ブラウザ終了後に一時ファイルを消す"
    assert [e for e, _ in events] == ["avatar_video_ready"]
    assert events[0][1]["level"] == "info"


def test_avatar_is_centered_on_white_keeping_aspect(tmp_path):
    """AC-2: 640x480 の白地に縦横比を保って中央へ置き、透過は白にする。"""
    src = Image.new("RGBA", (200, 100), (0, 0, 0, 0))  # 透過の地に赤い正方形
    src.paste((255, 0, 0, 255), (75, 25, 125, 75))
    png = tmp_path / "avatar.png"
    src.save(png)

    _, data = _open(png)
    assert data is not None
    y = _luma(data)

    # 200x100 → 640x320。上下 80px は余白、赤は x 240..400 / y 160..320
    assert y[240, 320] == pytest.approx(81, abs=3)
    for x, yy in [(5, 5), (320, 40), (320, 440), (100, 240), (600, 240)]:
        assert y[yy, x] == pytest.approx(235, abs=3), (x, yy)


def test_missing_avatar_falls_back_with_reason(tmp_path, events):
    """AC-3: 画像が無ければ avatar_missing を残し、フェイク映像の指定を付けない。"""
    video, _ = _open(tmp_path / "missing.png")

    assert video is None
    assert not any(a.startswith(FAKE_VIDEO_FLAG) for a in _chromium_args(video))
    assert events == [
        (
            "avatar_fallback",
            {"stage": "listen", "level": "warn", "reason": "avatar_missing", "avatar": str(tmp_path / "missing.png")},
        )
    ]


def _broken_png(tmp_path, _monkeypatch) -> Path:
    png = tmp_path / "broken.png"
    png.write_bytes(b"not a png")
    return png


def _unwritable_temp(_tmp_path, monkeypatch) -> Path:
    def deny(*_a, **_k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", deny)
    return _DEFAULT_AVATAR


@pytest.mark.parametrize(
    ("arrange", "step", "error_type"),
    [(_broken_png, "read", "UnidentifiedImageError"), (_unwritable_temp, "write", "PermissionError")],
)
def test_convert_failure_falls_back_with_error(tmp_path, monkeypatch, events, arrange, step, error_type):
    """AC-3: 画像を読めない・一時領域に書けないときは convert_failed と失敗した操作・例外を残す。"""
    video, _ = _open(arrange(tmp_path, monkeypatch))

    assert video is None
    ((event, payload),) = events
    assert (event, payload["level"], payload["reason"], payload["step"], payload["error_type"]) == (
        "avatar_fallback",
        "warn",
        "convert_failed",
        step,
        error_type,
    )
    assert payload["error"]


def test_no_avatar_requested_is_not_a_fallback(events):
    """明示的に avatar_png=None のときは失敗として数えない。"""
    video, _ = _open(None)

    assert video is None
    assert events == []


def test_chromium_shows_avatar_instead_of_default_fake_video(events):
    """AC-4: 実際の Chromium の getUserMedia 映像が、既定のフェイク映像ではなくアバターになる。"""
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        if not os.path.isfile(pw.chromium.executable_path):
            pytest.skip("Playwright Chromium が未インストール")

    probe = """async () => {
        const s = await navigator.mediaDevices.getUserMedia({video: true});
        const v = document.createElement('video'); v.srcObject = s; v.muted = true; await v.play();
        for (let i = 0; i < 3; i++) await new Promise(r => v.requestVideoFrameCallback(r));
        const c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight;
        const x = c.getContext('2d'); x.drawImage(v, 0, 0);
        return {w: c.width, h: c.height, data: Array.from(x.getImageData(0, 0, c.width, c.height).data)};
    }"""

    async def run():
        async with browser._browser_context(avatar_png=_DEFAULT_AVATAR) as (_, page):
            await page.route(
                "https://probe.test/**", lambda r: r.fulfill(body="<html></html>", content_type="text/html")
            )
            await page.goto("https://probe.test/")
            return await page.evaluate(probe)

    shot = asyncio.run(run())

    assert (shot["w"], shot["h"]) == (W, H)
    got = np.array(shot["data"], dtype=np.uint8).reshape(H, W, 4)[..., :3].astype(int)
    fg = ImageOps.contain(Image.open(_DEFAULT_AVATAR).convert("RGBA"), (W, H), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    canvas.alpha_composite(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
    want = np.asarray(canvas.convert("RGB")).astype(int)
    assert np.abs(got - want).mean() < 6, "Chromium の映像がアバター画像と一致しない"
    assert [e for e, _ in events] == ["avatar_video_ready"]
