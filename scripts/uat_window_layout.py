"""Measure production window/pane/scroll boundaries with no LLM (#2834).

Use env-provision's desktop_dev endpoint and pane_layout manifest. --cdp connects
to a separately launched, isolated native WebView; browser emulation is not native DPI UAT.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

METRICS = """() => ({
  viewport: {width:innerWidth,height:innerHeight,dpr:devicePixelRatio},
  root: {x:scrollX,y:scrollY,left:document.scrollingElement.scrollLeft,
    top:document.scrollingElement.scrollTop,width:document.scrollingElement.scrollWidth,
    height:document.scrollingElement.scrollHeight},
  frames: [...document.querySelectorAll('[data-window-frame],.app-titlebar,[data-pane]')]
    .filter(e=>e.clientHeight>0).map(e=>({name:e.dataset.pane||e.className,
      ...e.getBoundingClientRect().toJSON()}))
})"""


def stable(before: dict, after: dict) -> None:
    assert all(after["root"][key] == 0 for key in ("x", "y", "left", "top")), after
    assert after["root"]["height"] <= after["viewport"]["height"] + 1, after
    assert after["root"]["width"] <= after["viewport"]["width"] + 1, after
    for a, b in zip(before["frames"], after["frames"], strict=True):
        assert all(abs(a[key] - b[key]) <= 1 for key in ("x", "y", "width", "height")), (a, b)


def verify(page, output: Path, label: str) -> dict:
    page.wait_for_selector('[data-testid="body-scroll"]')
    page.wait_for_timeout(300)
    before = page.evaluate(METRICS)
    stable(before, before)
    regions = page.locator("[data-scroll-viewport]")
    checked = 0
    for region in regions.all():
        if not region.is_visible():
            continue
        if not region.evaluate("e=>e.scrollHeight>e.clientHeight+1 && e.clientHeight>0"):
            continue
        for end, delta in ((False, -800), (True, 800)):
            region.evaluate("(e,end)=>{e.scrollTop=end?e.scrollHeight:0}", end)
            box = region.bounding_box()
            if box and box["x"] < before["viewport"]["width"] and box["x"] + box["width"] > 0:
                x = max(1, min(before["viewport"]["width"] - 2, box["x"] + box["width"] / 2))
                page.mouse.move(x, box["y"] + min(30, box["height"] / 2))
                page.mouse.wheel(0, delta)
                page.wait_for_timeout(80)
            stable(before, page.evaluate(METRICS))
        assert region.evaluate("e=>Math.abs(e.scrollHeight-e.clientHeight-e.scrollTop)<=1"), "scroll end unreachable"
        checked += 1
    assert checked >= 1
    page.screenshot(path=str(output / f"{label}-PASS-scroll-boundaries.png"))
    group = page.locator('[data-slot="sidebar-wrapper"]')
    horizontal = group.evaluate("e=>e.scrollWidth>e.clientWidth+1")
    if horizontal:
        group.evaluate("e=>{e.scrollLeft=e.scrollWidth}")
        after = page.evaluate(METRICS)
        assert after["root"]["left"] == 0
        assert abs(before["frames"][0]["x"] - after["frames"][0]["x"]) <= 1
        group.evaluate("e=>{e.scrollLeft=0}")
    if before["viewport"]["width"] < 768:
        page.get_by_role("button", name="左の開閉", exact=True).click()
        page.get_by_role("dialog").wait_for()
        mobile = page.locator('[data-mobile="true"] [data-pane-viewport]')
        mobile.evaluate("e=>{e.scrollTop=e.scrollHeight}")
        page.keyboard.press("Escape")
        page.wait_for_timeout(250)
        stable(before, page.evaluate(METRICS))
    page.get_by_role("button", name="長いエラー", exact=True).click()
    error_metrics = page.evaluate(METRICS)
    stable(error_metrics, error_metrics)
    page.get_by_role("button", name="長いエラー", exact=True).click()
    page.get_by_role("button", name="設定表示", exact=True).click()
    settings = page.get_by_test_id("settings-scroll")
    settings.evaluate("e=>{e.scrollTop=e.scrollHeight}")
    stable(page.evaluate(METRICS), page.evaluate(METRICS))
    page.get_by_role("button", name="設定表示", exact=True).click()
    page.get_by_role("button", name="会話", exact=True).click()
    draft = page.get_by_role("textbox", name="未送信入力")
    draft.fill("入力を保持")
    page.get_by_role("button", name="新しいターン", exact=True).click()
    page.wait_for_timeout(150)
    chat = page.get_by_test_id("chat-scroll")
    anchor = page.get_by_text("最新ターン 2", exact=True)
    # Existing chat layout may keep its inner padding at the landing point (native WebView2).
    padding = chat.evaluate("e=>parseFloat(getComputedStyle(e).paddingTop)||0")
    offset = anchor.bounding_box()["y"] - chat.bounding_box()["y"]
    assert -1 <= offset <= padding + 1, "turn anchor not at viewport start"
    page.get_by_role("button", name="返答を追加", exact=True).click()
    page.wait_for_timeout(150)
    stable(before, page.evaluate(METRICS))
    page.get_by_role("button", name="本文", exact=True).click()
    page.get_by_role("button", name="会話", exact=True).click()
    assert draft.input_value() == "入力を保持"
    page.get_by_role("button", name="本文", exact=True).click()
    page.get_by_role("button", name="長文モーダル", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.evaluate("e=>{e.scrollTop=e.scrollHeight}")
    page.keyboard.press("Escape")
    page.wait_for_timeout(250)
    page.get_by_role("dialog").wait_for(state="detached", timeout=3000)
    stable(before, page.evaluate(METRICS))
    page.get_by_role("button", name="長文確認", exact=True).click()
    alert = page.get_by_role("alertdialog")
    alert.evaluate("e=>{e.scrollTop=e.scrollHeight}")
    box = alert.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= before["viewport"]["height"] + 1
    page.get_by_role("button", name="確認して閉じる", exact=True).click()
    alert.wait_for(state="detached", timeout=3000)
    stable(before, page.evaluate(METRICS))
    if before["viewport"]["width"] >= 1200:
        handle = page.get_by_role("separator", name="プロジェクト一覧", exact=True)
        width_before = int(handle.get_attribute("aria-valuenow"))
        box = handle.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 30)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 30, box["y"] + 30, steps=5)
        page.mouse.up()
        assert int(handle.get_attribute("aria-valuenow")) > width_before
        preferred = page.evaluate(
            "JSON.parse(localStorage.getItem('doggies.pane-layout.v1')).widths['project-navigation']"
        )
        page.get_by_role("button", name="左の開閉", exact=True).click()
        page.get_by_role("button", name="左の開閉", exact=True).click()
        assert int(handle.get_attribute("aria-valuenow")) == preferred
        handle.focus()
        page.keyboard.press("Enter")
    return {"label": label, "regions_checked": checked, "horizontal_overflow": horizontal, "metrics": before}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cdp")
    parser.add_argument("--channel", help="Installed Chromium channel, e.g. msedge on Windows")
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = (
            playwright.chromium.connect_over_cdp(args.cdp)
            if args.cdp
            else playwright.chromium.launch(channel=args.channel)
        )
        page = browser.contexts[0].pages[0] if args.cdp else browser.new_page()
        results = []
        sizes = [None] if args.cdp else [(1280, 800), (960, 640), (800, 640), (700, 512)]
        for size in sizes:
            if size:
                page.set_viewport_size({"width": size[0], "height": size[1]})
            page.goto(urljoin(args.endpoint, fixture["browser_path"]))
            label = f"browser-{size[0]}x{size[1]}" if size else "native-current-size"
            try:
                results.append(verify(page, args.output, label))
            except Exception:
                page.screenshot(path=str(args.output / f"{label}-FAIL-error.png"))
                raise
        (args.output / "layout-results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(results, ensure_ascii=True))
        if not args.cdp:
            browser.close()


if __name__ == "__main__":
    main()
