"""Verify shared pane boundaries and hit regions with Playwright (#2839).

Use env-provision's endpoint and pane_layout fixture. --cdp checks an isolated
native WebView; browser screenshots alone do not complete native acceptance.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright


GEOMETRY = """e => {
  const pane = document.getElementById(e.getAttribute('aria-controls'));
  const p = pane.getBoundingClientRect(), h = e.getBoundingClientRect();
  const right = e.dataset.side === 'right';
  const neighbour = right ? e.previousElementSibling
    : e.nextElementSibling || e.parentElement.nextElementSibling;
  const n = neighbour.getBoundingClientRect();
  const boundary = right ? p.left : p.right;
  const line = getComputedStyle(e, '::after');
  return {id:e.dataset.paneHandle, gap:right?p.left-n.right:n.left-p.right,
    hitWidth:h.width, centerError:(h.left+h.right)/2-boundary,
    lineWidth:parseFloat(line.width), lineColor:line.backgroundColor,
    cursor:getComputedStyle(e).cursor, viewport:innerWidth, dpr:devicePixelRatio};
}"""


def geometry(handle) -> dict:
    result = handle.evaluate(GEOMETRY)
    assert abs(result["gap"]) < 0.01, result
    assert abs(result["centerError"]) < 0.01, result
    assert result["hitWidth"] >= 6, result
    assert result["lineWidth"] <= 1, result
    assert result["cursor"] == "col-resize", result
    return result


def verify(page, output: Path, label: str) -> list[dict]:
    page.wait_for_selector('[data-pane-handle="minutes-list"], [data-pane-handle="session-list"]')
    page.wait_for_timeout(150)
    results = []
    for handle in page.locator("[data-pane-handle]").all():
        initial = int(handle.get_attribute("aria-valuenow"))
        result = geometry(handle)
        pane_id = result["id"]
        sign = -1 if pane_id == "project-tree" else 1
        box = handle.bounding_box()
        y = box["y"] + box["height"] / 2
        # Both ends of the transparent hit region must receive pointer input.
        for offset in (0.1, box["width"] - 0.1):
            x = box["x"] + offset
            assert handle.evaluate("(e,p)=>document.elementFromPoint(p.x,p.y)===e", {"x": x, "y": y})
        handle.hover()
        assert handle.evaluate("e=>getComputedStyle(e,'::after').backgroundColor") != "rgba(0, 0, 0, 0)"
        page.screenshot(path=str(output / f"02-PASS-{label}-{pane_id}-hover.png"))
        x = box["x"] + box["width"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 100 * sign, y, steps=10)
        page.mouse.up()
        assert int(handle.get_attribute("aria-valuenow")) == initial + 100
        geometry(handle)
        page.mouse.move(5, 5)
        handle.focus()
        assert handle.evaluate("e=>e.matches(':focus-visible')")
        page.keyboard.press("Enter")
        assert int(handle.get_attribute("aria-valuenow")) == initial
        for key, expected in (("ArrowRight", initial + 10 * sign), ("Shift+ArrowLeft", initial - 30 * sign)):
            page.keyboard.press(key)
            assert int(handle.get_attribute("aria-valuenow")) == expected
        page.keyboard.press("Home")
        assert handle.get_attribute("aria-valuenow") == handle.get_attribute("aria-valuemin")
        page.keyboard.press("End")
        assert handle.get_attribute("aria-valuenow") == handle.get_attribute("aria-valuemax")
        page.keyboard.press("Enter")
        box = handle.bounding_box()
        x = box["x"] + box["width"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 20 * sign, y, steps=3)
        page.keyboard.press("Escape")
        page.mouse.up()
        assert int(handle.get_attribute("aria-valuenow")) == initial
        handle.dblclick()
        assert int(handle.get_attribute("aria-valuenow")) == initial
        page.screenshot(path=str(output / f"03-PASS-{label}-{pane_id}-focus.png"))
        results.append(result)
    page.mouse.move(5, 5)
    page.evaluate("document.activeElement.blur()")
    page.screenshot(path=str(output / f"01-PASS-{label}-boundaries.png"))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cdp")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = (
            playwright.chromium.connect_over_cdp(args.cdp) if args.cdp else playwright.chromium.launch(channel="msedge")
        )
        page = browser.contexts[0].pages[0] if args.cdp else browser.new_page(viewport={"width": 1440, "height": 900})
        results = []
        try:
            for rail in ("minutes-list", "session-list"):
                page.goto(urljoin(args.endpoint, fixture["browser_path"]) + f"?rail={rail}")
                page.evaluate("localStorage.removeItem('doggies.pane-layout.v1')")
                page.reload()
                for theme in ("light", "dark"):
                    page.evaluate("theme=>document.documentElement.classList.toggle('dark',theme==='dark')", theme)
                    results.extend(verify(page, args.output, f"{rail}-{theme}"))
                if not args.cdp:
                    page.set_viewport_size({"width": 960, "height": 640})
                    page.wait_for_timeout(100)
                    for handle in page.locator("[data-pane-handle]").all():
                        geometry(handle)
                    body_width = page.locator(f'[data-pane="{rail}"]').evaluate(
                        "e=>e.nextElementSibling.nextElementSibling.getBoundingClientRect().width"
                    )
                    assert body_width >= 360, body_width
                    page.screenshot(path=str(args.output / f"04-PASS-{rail}-960px.png"))
                    page.set_viewport_size({"width": 1440, "height": 900})
                    page.wait_for_timeout(100)
                    for handle in page.locator("[data-pane-handle]").all():
                        geometry(handle)
                    page.screenshot(path=str(args.output / f"04-PASS-{rail}-restored.png"))
            (args.output / "boundary-results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            print(json.dumps({"checked_boundaries": len(results), "output": str(args.output)}))
        except Exception:
            page.screenshot(path=str(args.output / "FAIL-boundaries-error.png"))
            raise
        finally:
            if not args.cdp:
                browser.close()


if __name__ == "__main__":
    main()
