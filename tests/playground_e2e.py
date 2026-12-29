"""Run with Playwright and Chromium installed against a local uvicorn instance."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/playground"
SHOTS = Path(__file__).resolve().parents[1] / "docs/screenshots/playground-v1"


def check_layout(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.locator("#error").is_visible(), page.locator("#error").text_content()


def solve(page: Page, solver: str, action) -> dict:
    with page.expect_response("**/v1/solve/" + solver.replace("_", "-")) as event:
        action()
    response = event.value
    assert response.ok, response.text()
    data = response.json()
    assert data["verification"]["passed"] and data["status"] in {"OPTIMAL", "FEASIBLE"}
    page.locator(".certificate h3 .success").wait_for()
    status = page.locator(".status").inner_text()
    assert data["status"] in status and float(status.split()[-2]) == data["solve_time_ms"]
    assert response.request.post_data_json == json.loads(page.locator("#request").input_value())
    check_layout(page)
    print(page.viewport_size, solver, status.splitlines())
    return data


def check_workspace(page: Page, mobile: bool) -> None:
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.set_default_timeout(10000)
    data = solve(page, "bin_packing_3d", lambda: page.goto(URL))
    assert data["verification"]["checks"]["support"]
    canvas = page.locator("canvas")
    original = canvas.screenshot()
    page.screenshot(path=SHOTS / ("mobile.png" if mobile else "packing-light.png"))
    box = canvas.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if mobile:
        page.touchscreen.tap(x, y)
    else:
        page.mouse.move(x, y)
    info = page.locator("#inspect")
    assert info.is_visible()
    assert any(p["sku"] in info.inner_text() and f'({p["x"]:g}, {p["y"]:g}, {p["z"]:g})' in info.inner_text()
               for p in data["selected_containers"][0]["placements"])
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 80, y + 25, steps=8)
    page.mouse.up()
    assert page.locator("#angle").input_value() == "Custom"
    rotated = canvas.screenshot()
    assert original != rotated
    page.locator("#zoom-in").click()
    assert rotated != canvas.screenshot()
    page.locator("#fit").click()
    page.locator("#step").press("Home")
    assert page.locator("output").inner_text().startswith("0 /")
    assert original != canvas.screenshot()
    page.locator("#next").click()
    assert page.locator("output").inner_text().startswith("1 /")
    page.locator("#play").click()
    page.wait_for_function("document.querySelector('#step').valueAsNumber > 1")
    page.locator("#play").click()
    page.locator("#step").press("End")
    if mobile:
        page.locator("#edit").tap()
    request = page.locator("#request")
    payload = json.loads(request.input_value())
    payload["containers"][0]["cost"] = 7.25
    request.fill(json.dumps(payload))
    page.locator("#format").click()
    check_layout(page)
    updated = solve(page, "bin_packing_3d", page.locator("#solve").click)
    assert updated["total_cost"] == 7.25
    assert "7.25" in page.locator("#details").inner_text()
    page.locator("#examples").click()
    for kind in ["cURL", "MCP Tool"]:
        page.get_by_text(kind, exact=True).click()
        page.locator("#copy").click()
        text = page.evaluate("navigator.clipboard.readText()")
        if kind == "MCP Tool":
            assert json.loads(text)["params"]["arguments"] == payload
        else:
            assert "/v1/solve/bin-packing-3d" in text and "7.25" in text
        check_layout(page)
    page.locator("#close").click()
    for solver in ["po_split", "shift_roster", "vrp"]:
        if solver == "vrp":
            page.locator("#theme").click()
            assert page.locator("html.dark").count()
        data = solve(page, solver, page.locator(f'[data-solver="{solver}"]').click)
        page.mouse.move(0, 0)
        if solver == "po_split":
            assert page.locator(".column").count() == 4
            assert page.locator("tbody tr").count() == len(data["allocations"])
        elif solver == "shift_roster":
            assert page.locator("tbody tr").count() == len(data["schedule_by_employee"]) + 1
            assert "11 h rest" in page.locator(".checks").inner_text()
            if mobile:
                page.locator("#day").select_option(index=2)
                assert "D2 Night" in page.locator("thead").inner_text()
                assert "D1 Night" not in page.locator("thead").inner_text()
        else:
            assert page.locator(".window").count() == data["total_stops_visited"]
            assert page.locator(".track").count() == len(data["routes"])
            assert canvas.evaluate("c => c.getContext('2d').getImageData(0,0,c.width,c.height).data.some(v=>v)")
        page.evaluate("window.scrollTo(0,0)")
        if not mobile:
            page.screenshot(path=SHOTS / (solver + ("-dark.png" if solver == "vrp" else ".png")))
        check_layout(page)
    page.locator("#theme").click()
    assert not page.locator("html.dark").count()
    assert not errors, errors
    print("No console errors, page errors or horizontal overflow.")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in [(1440, 900), (390, 844)]:
            mobile = width == 390
            context = browser.new_context(viewport={"width": width, "height": height},
                                          is_mobile=mobile, has_touch=mobile, device_scale_factor=1,
                                          permissions=["clipboard-read", "clipboard-write"])
            check_workspace(context.new_page(), mobile)
            context.close()
        browser.close()
