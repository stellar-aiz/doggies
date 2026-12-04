#!/usr/bin/env python3
"""WebRTC 音声キャプチャ診断スクリプト。

使い方:
    uv run python scripts/test_webrtc_capture.py <teams-url> [--duration 30] [--headed]

何を確認するか:
    1. headless Chromium が Teams 会議に参加できるか
    2. WebRTC ontrack イベントが発火するか
    3. AudioWorklet → expose_function 経由で Python に音声が届くか
    4. 届いた音声を WAV / MP3 として保存できるか
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import logging
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

# ログを stderr に出す
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("test_webrtc_capture")

STEALTH_SCRIPT = """
(() => {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    Object.defineProperty(navigator, 'languages', { get: () => ['ja-JP', 'ja', 'en-US', 'en'] });
    window.chrome = window.chrome || { runtime: {} };

    const blocked = ['msteams:', 'ms-teams:', 'zoommtg:', 'zoomus:'];
    const srcDesc = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'src');
    if (srcDesc?.set) {
        Object.defineProperty(HTMLIFrameElement.prototype, 'src', {
            configurable: true,
            get() { return srcDesc.get.call(this); },
            set(v) {
                if (typeof v === 'string' && blocked.some(s => v.startsWith(s)))
                    return srcDesc.set.call(this, 'about:blank');
                return srcDesc.set.call(this, v);
            },
        });
    }
    const origSetAttr = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function(name, value) {
        if (name === 'src' && typeof value === 'string' && blocked.some(s => value.startsWith(s)))
            return origSetAttr.call(this, name, 'about:blank');
        return origSetAttr.call(this, name, value);
    };
    const fixIframes = () => {
        document.querySelectorAll('iframe').forEach(f => {
            const s = f.getAttribute('src') || '';
            if (blocked.some(p => s.startsWith(p))) f.setAttribute('src', 'about:blank');
        });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fixIframes);
    else fixIframes();
    new MutationObserver(fixIframes).observe(document.documentElement || document,
        { childList: true, subtree: true, attributes: true, attributeFilter: ['src'] });
    const locProto = Object.getPrototypeOf(window.location);
    const hrefDesc = Object.getOwnPropertyDescriptor(locProto, 'href');
    if (hrefDesc?.set) {
        Object.defineProperty(window.location, 'href', {
            configurable: true,
            get() { return hrefDesc.get.call(this); },
            set(v) {
                if (typeof v === 'string' && blocked.some(s => v.startsWith(s))) return;
                return hrefDesc.set.call(this, v);
            },
        });
    }
    console.log('[shepherd-test] stealth script installed');
})();
"""

WEBRTC_HOOK_JS = """
(() => {
    if (window.__shepherdTestHook) return;
    window.__shepherdTestHook = true;
    console.log('[shepherd-test] WebRTC hook installing on', window.location.href);

    const OrigRTC = window.RTCPeerConnection;
    if (!OrigRTC) {
        console.warn('[shepherd-test] RTCPeerConnection not found on window!');
        return;
    }

    // 同時に1つだけ AudioProcessor を保持する。新しいトラックが来たら古いものを切断する。
    let activeProcessor = null;
    let activeCtx = null;

    window.RTCPeerConnection = function(...args) {
        console.log('[shepherd-test] new RTCPeerConnection() called');
        const pc = new OrigRTC(...args);
        pc.addEventListener('track', e => {
            console.log('[shepherd-test] ontrack:', e.track.kind, e.track.id);
            // TODO(#538): applicationsharingVideo トラック（e.track.id が "applicationsharingVideo-*"）を
            //   MediaRecorder で録画し、音声と合成することで投影資料も記録できる。
            if (e.track.kind !== 'audio') return;
            console.log('[shepherd-test] switching to new audio track:', e.track.id);

            // 前の Processor を切断（複数ストリームの混在を防ぐ）
            if (activeProcessor) {
                activeProcessor.disconnect();
                activeProcessor.onaudioprocess = null;
                activeProcessor = null;
                console.log('[shepherd-test] disconnected previous processor');
            }
            if (activeCtx) {
                activeCtx.close().catch(() => {});
                activeCtx = null;
            }

            try {
                const ctx = new AudioContext({ sampleRate: 48000 });
                activeCtx = ctx;
                const src = ctx.createMediaStreamSource(new MediaStream([e.track]));

                const BUFFER_SIZE = 4096;
                const TARGET_SAMPLES = 4800; // 100ms @ 48kHz
                const processor = ctx.createScriptProcessor(BUFFER_SIZE, 1, 1);
                activeProcessor = processor;
                let accum = new Float32Array(0);

                // JS 内バッファ: 10 チャンク（1秒分）溜めてから CDP を 1 回呼ぶ
                const FLUSH_EVERY = 10;
                let pendingChunks = [];

                processor.onaudioprocess = (ev) => {
                    const input = ev.inputBuffer.getChannelData(0);
                    const merged = new Float32Array(accum.length + input.length);
                    merged.set(accum);
                    merged.set(input, accum.length);

                    let offset = 0;
                    while (offset + TARGET_SAMPLES <= merged.length) {
                        const chunk = merged.slice(offset, offset + TARGET_SAMPLES);
                        offset += TARGET_SAMPLES;
                        const bytes = new Uint8Array(chunk.buffer);
                        let b = '';
                        for (let j = 0; j < bytes.length; j++) b += String.fromCharCode(bytes[j]);
                        pendingChunks.push(btoa(b));
                    }
                    accum = merged.slice(offset);

                    if (pendingChunks.length >= FLUSH_EVERY) {
                        if (typeof window.__shepherdAudioChunk === 'function') {
                            window.__shepherdAudioChunk(pendingChunks.join('|'));
                        }
                        pendingChunks = [];
                    }
                };

                const silentSink = ctx.createGain();
                silentSink.gain.value = 0.0;
                silentSink.connect(ctx.destination);
                src.connect(processor);
                processor.connect(silentSink);
                console.log('[shepherd-test] ScriptProcessor ready for track:', e.track.id);
            } catch(err) {
                console.error('[shepherd-test] audio setup failed:', err);
            }
        });
        return pc;
    };
    Object.assign(window.RTCPeerConnection, OrigRTC);
    window.RTCPeerConnection.prototype = OrigRTC.prototype;
    console.log('[shepherd-test] RTCPeerConnection hooked');
})();
"""


async def join_teams(page, url: str, display_name: str = "Shepherd Test") -> None:
    import contextlib
    from playwright.async_api import TimeoutError as PWTimeout

    log.info("navigating to %s", url)
    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)

    with contextlib.suppress(PWTimeout):
        btn = page.locator(
            'button:has-text("このブラウザーで続ける"), button:has-text("Continue on this browser")'
        ).first
        await btn.wait_for(state="visible", timeout=10_000)
        await btn.click()
        log.info("clicked Continue in browser")

    name_input = page.locator(
        '[data-tid="prejoin-display-name-input"], input[placeholder*="名前"], input[placeholder*="Name"]'
    ).first
    await name_input.wait_for(state="visible", timeout=30_000)
    await name_input.fill(display_name)
    log.info("filled display name: %s", display_name)

    join_btn = page.locator(
        '[data-tid="prejoin-join-button"], button:has-text("今すぐ参加"), button:has-text("Join now")'
    ).first
    await join_btn.wait_for(state="visible", timeout=10_000)
    await join_btn.click()
    log.info("clicked Join now")

    with contextlib.suppress(PWTimeout):
        radio = page.locator(
            'input[type="radio"][aria-label="コンピューターの音声"], '
            'input[type="radio"][aria-label*="Computer audio" i]'
        ).first
        await radio.wait_for(state="attached", timeout=5_000)
        await page.evaluate("el => el.click()", await radio.element_handle())
        join_btn2 = page.locator('button:has-text("今すぐ参加"), button:has-text("Join now")').first
        await join_btn2.wait_for(state="visible", timeout=5_000)
        await join_btn2.click()

    # toolbar を待つ（なくてもOK）
    with contextlib.suppress(PWTimeout):
        toolbar = page.locator(
            '[data-tid="calling-unified-bar"], #calling-toolbar, [data-tid="callingButtons-containerV2"]'
        ).first
        await toolbar.wait_for(state="visible", timeout=15_000)
        log.info("meeting toolbar visible - joined!")


def save_wav(chunks: list[bytes], path: Path) -> None:
    all_bytes = b"".join(chunks)
    float_count = len(all_bytes) // 4
    floats = struct.unpack(f"{float_count}f", all_bytes)
    int16s = [max(-32768, min(32767, int(s * 32767))) for s in floats]
    with wave.open(str(path), "w") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(48000)
        f.writeframes(struct.pack(f"{len(int16s)}h", *int16s))
    log.info("saved WAV: %s (%.1f sec)", path, len(int16s) / 48000)


def convert_to_mp3(wav_path: Path) -> Path | None:
    if not shutil.which("ffmpeg"):
        log.warning("ffmpeg not found, skipping MP3 conversion")
        return None
    mp3_path = wav_path.with_suffix(".mp3")
    result = subprocess.run(
        ["ffmpeg", "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-q:a", "2", str(mp3_path)],
        capture_output=True,
    )
    if result.returncode == 0:
        log.info("saved MP3: %s", mp3_path)
        return mp3_path
    else:
        log.error("ffmpeg failed: %s", result.stderr.decode())
        return None


def convert_to_mp4(wav_path: Path) -> Path | None:
    if not shutil.which("ffmpeg"):
        return None
    mp4_path = wav_path.with_suffix(".mp4")
    result = subprocess.run(
        ["ffmpeg", "-y", "-i", str(wav_path), "-c:a", "aac", "-vn", str(mp4_path)],
        capture_output=True,
    )
    if result.returncode == 0:
        log.info("saved MP4: %s", mp4_path)
        return mp4_path
    return None


async def run(url: str, duration: int, headless: bool, output_dir: Path) -> None:
    from playwright.async_api import async_playwright

    output_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[bytes] = []
    first_chunk_time: float | None = None
    chunk_count = 0

    async def on_audio_chunk(b64_combined: str) -> None:
        """複数チャンクを '|' 区切りで受け取る。"""
        nonlocal first_chunk_time, chunk_count
        for b64 in b64_combined.split("|"):
            if not b64:
                continue
            audio_bytes = base64.b64decode(b64)
            chunks.append(audio_bytes)
            chunk_count += 1
        if first_chunk_time is None and chunk_count > 0:
            import time

            first_chunk_time = time.time()
            log.info("*** FIRST AUDIO CHUNK RECEIVED! WebRTC hook is working! ***")
        if chunk_count % 50 == 0:
            log.info("received %d audio chunks (%.1f sec)", chunk_count, chunk_count * 0.1)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
                "--use-null-audio-device",  # システム Audio interface を一切使わない
            ],
            # --mute-audio はデフォルトで有効（Playwright のデフォルト引数）のまま残す。
        )
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 800},
            permissions=["microphone", "camera"],
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
        )

        # expose_function: CDP 経由（PNA/CSP を回避）
        await context.expose_function("__shepherdAudioChunk", on_audio_chunk)
        await context.add_init_script(STEALTH_SCRIPT)
        await context.add_init_script(WEBRTC_HOOK_JS)

        page = await context.new_page()

        # コンソールログを全部 stderr に流す（診断用）
        def on_console(msg) -> None:
            log.debug("[browser %s] %s", msg.type, msg.text)

        page.on("console", on_console)

        log.info("joining meeting... (headless=%s)", headless)
        await join_teams(page, url)

        log.info("waiting %d seconds for audio...", duration)
        await asyncio.sleep(duration)

        await context.close()
        await browser.close()

    # 結果サマリ
    log.info("=== RESULT ===")
    log.info("total audio chunks: %d (%.1f sec)", chunk_count, chunk_count * 0.1)

    if not chunks:
        log.error("NO AUDIO CAPTURED. WebRTC hook did not deliver audio to Python.")
        log.error("Check browser console logs above for '[shepherd-test]' messages.")
        sys.exit(1)

    wav_path = output_dir / "capture.wav"
    save_wav(chunks, wav_path)
    mp3_path = convert_to_mp3(wav_path)
    mp4_path = convert_to_mp4(wav_path)

    print("\n=== 音声ファイル保存先 ===")
    print(f"  WAV: {wav_path}")
    if mp3_path:
        print(f"  MP3: {mp3_path}")
    if mp4_path:
        print(f"  MP4: {mp4_path}")
    print(f"  合計: {chunk_count * 0.1:.1f} 秒分の音声")


def main() -> None:
    parser = argparse.ArgumentParser(description="WebRTC 音声キャプチャ診断")
    parser.add_argument("url", help="Teams / Zoom 会議 URL")
    parser.add_argument("--duration", type=int, default=30, help="録音秒数 (default: 30)")
    parser.add_argument("--headed", action="store_true", help="ブラウザ UI を表示")
    parser.add_argument("--output", type=Path, default=Path("/tmp/shepherd-audio-test"), help="保存先ディレクトリ")
    args = parser.parse_args()

    asyncio.run(run(args.url, args.duration, args.headed, args.output))


if __name__ == "__main__":
    main()
