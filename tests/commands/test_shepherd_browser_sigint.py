"""端末のCtrl+Cを再現し、ブラウザ内の末尾を明示closeより先に回収する。"""

import os
import signal
import subprocess
import sys

import pytest


@pytest.mark.skipif(os.name != "posix", reason="POSIXの端末プロセスグループへのSIGINTを検証")
def test_sigint_keeps_browser_alive_until_flush(tmp_path):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

    with sync_playwright() as pw:
        if not os.path.isfile(pw.chromium.executable_path):
            pytest.skip("Playwright Chromiumが未インストール")
    script = r'''
import asyncio
import signal
from doggies.commands.shepherd.browser import _browser_context, _flush_webrtc_audio

async def main():
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop.set)
    async with _browser_context(avatar_png=None) as (_, page):
        await page.evaluate("""() => {
            window.tail = [1, 2, 3];
            window.__shepherdAudioFlush = async () => {
                window.saved = window.tail.splice(0);
                return {error: null};
            };
        }""")
        print("READY", flush=True)
        await stop.wait()
        assert await _flush_webrtc_audio(page)
        assert await page.evaluate("window.saved") == [1, 2, 3]
        print("FLUSHED", flush=True)
asyncio.run(main())
'''
    # 子とPlaywright driverに同時にSIGINTが届く点が、task.cancelだけの試験との違い。
    output = tmp_path / "stdout"
    with output.open("w+") as stdout:
        proc = subprocess.Popen(
            [sys.executable, "-c", script], stdout=stdout, stderr=subprocess.PIPE, start_new_session=True
        )
        try:
            import time

            deadline = time.monotonic() + 20
            while "READY" not in output.read_text() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert "READY" in output.read_text(), "ブラウザが起動しなかった"
            os.killpg(proc.pid, signal.SIGINT)
            _, stderr = proc.communicate(timeout=20)
            assert proc.returncode == 0, stderr.decode()
            assert "FLUSHED" in output.read_text()
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=5)
