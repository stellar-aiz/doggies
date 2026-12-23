"""Windows desktop-dev の犬タブ反復試験。使い方は desktop_tab_perf.md。"""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

import psutil
from desktop_tab_perf_report import BLOCK, BLOCKS, CYCLE, WARMUP, read_tabs, summarize, validate
from playwright.sync_api import sync_playwright

PROJECTS = "[data-sidebar=menu-button] span.truncate"


def verify(page, home):
    # ProjectRowMenu の props にあるパスを、行の表示名と対にして照合する。
    try:
        registry = json.loads((home / ".doggies/config/projects.json").read_text("utf-8"))
        expected = [(p["name"], Path(p["path"]).resolve(strict=True)) for p in registry["projects"]]
        displayed = page.locator(PROJECTS).evaluate_all("""els => els.map(el => {
            let f = el[Object.keys(el).find(k => k.startsWith('__reactFiber'))]
            while (f && !f.memoizedProps?.project?.path) f = f.return
            return [el.innerText, f?.memoizedProps?.project?.path]
        })""")
        actual = [(name, Path(path).resolve(strict=True)) for name, path in displayed]
        if expected and sorted(actual) == sorted(expected) and all(home in p.parents for _, p in expected):
            return
    except Exception:
        pass
    raise SystemExit("BLOCKED[ENV] fixture registry mismatch")


def renderer(app):
    processes = [
        p
        for p in app.children(recursive=True)
        if p.name().lower() == "msedgewebview2.exe" and "--type=renderer" in p.cmdline()
    ]
    if len(processes) != 1:
        raise RuntimeError(f"expected one renderer, found {len(processes)}")
    return processes[0]


def sample(page, session, process):
    session.send("HeapProfiler.collectGarbage")
    counters = session.send("Memory.getDOMCounters")
    return {
        "heap_bytes": session.send("Runtime.getHeapUsage")["usedSize"],
        "nodes": counters["nodes"],
        "listeners": counters["jsEventListeners"],
        "measures": page.evaluate("performance.getEntriesByType('measure').length"),
        "private_bytes": process.memory_info().private,
    }


def measure(page, home, app, folder, screenshot):
    page.bring_to_front()
    page.locator(PROJECTS).first.wait_for()
    page.wait_for_timeout(1000)
    verify(page, home)
    later = page.get_by_role("button", name="あとで", exact=True)
    if later.count():
        later.click()
    page.get_by_text("chat-scroll-0", exact=True).first.click()
    tabs = page.get_by_role("tab")
    tabs.nth(1).click()
    page.get_by_role("button", name="Scroll conversation 1", exact=True).first.click()
    page.get_by_text("Scroll conversation 1 / turn 3 / line 35").first.wait_for()
    page.wait_for_timeout(500)
    process = renderer(app)
    session = page.context.new_cdp_session(page)
    start = len(read_tabs(folder, app.pid))
    samples = []
    for block in range(BLOCKS + 1):
        for i in range(WARMUP if block == 0 else BLOCK):
            target = tabs.nth(("meeting", "work", "plan").index(CYCLE[i % 6 + 1]))
            target.click()
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
            page.wait_for_timeout(100)
            if target.get_attribute("aria-selected") != "true":
                raise ValueError("tab selection failed")
        samples.append(sample(page, session, process))
        rows = read_tabs(folder, app.pid)[start:]
        validate(rows, WARMUP + block * BLOCK)
        print(f"block {block}: {len(rows)} records", flush=True)
    verify(page, home)
    page.screenshot(path=screenshot)
    rows = read_tabs(folder, app.pid)[start:]
    validate(rows, WARMUP + BLOCK * BLOCKS)
    rows = rows[WARMUP:]
    for i, row in enumerate(rows):
        row.update(operation=i + 1, block=i // BLOCK + 1)
    return dict(pid=app.pid, renderer=process.pid, samples=samples, rows=rows, summary=summarize(rows, samples))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("env", type=Path)
    parser.add_argument("version")
    parser.add_argument("order", type=int, choices=range(1, 5))
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--identifier", required=True)
    args = parser.parse_args()
    config = json.loads(args.env.read_text("utf-8"))
    home = Path(config["fixtures"]["desktop_home"]["path"]).resolve(strict=True)
    url = config["endpoints"]["desktop_dev"]
    folder = Path(os.environ["LOCALAPPDATA"]) / args.identifier / "logs"
    profile = tempfile.mkdtemp(prefix=config["id"] + "-")
    env = dict(
        os.environ,
        WEBVIEW2_USER_DATA_FOLDER=profile,
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={args.port}",
    )
    exe = Path("desktop/src-tauri/target/debug/doggies-desktop.exe").resolve(strict=True)
    args.output.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen([exe], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        try:
            with sync_playwright() as pw:
                for attempt in range(60):
                    try:
                        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{args.port}", timeout=2000)
                        break
                    except Exception:
                        if child.poll() is not None or attempt == 59:
                            raise
                        import time

                        time.sleep(0.5)
                page = browser.contexts[0].pages[0]
                page.wait_for_url(url + "/**")
                result = measure(page, home, psutil.Process(child.pid), folder, args.output / f"{args.order}.png")
        finally:
            if child.poll() is None:
                child.terminate()
    result.update(version=args.version, order=args.order)
    print(args.order, args.version, result["summary"])
    (args.output / f"{args.order}.json").write_text(json.dumps(result, indent=2), "utf-8")


if __name__ == "__main__":
    main()
