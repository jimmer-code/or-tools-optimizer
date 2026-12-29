"""Run with Playwright, Chromium and Pillow against a local Playground."""

import csv
import json
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

from playground_e2e import URL, check_layout, solve

SHOTS = Path(__file__).resolve().parents[1] / "docs/screenshots/playground-r2"
SHEETS = {
    "bin_packing_3d": ("packing-plan", "Container,Load order,SKU,x,y,z,dx,dy,dz,Weight"),
    "po_split": ("po-split", "Supplier,SKU,Quantity,Goods,Supplier freight,Supplier duty,Customs status"),
    "shift_roster": ("shift-roster", "Employee,Day,Shift,Role,Hours"),
    "vrp": ("vrp-routes", "Vehicle,Sequence,Stop,Arrival,Time window,Demand"),
}


def download(page, kind, name):
    with page.expect_download() as event:
        page.locator("#" + kind).click()
    file = event.value
    assert file.suggested_filename == f"{name}.{kind}"
    assert not file.failure() and file.path().stat().st_size > 0
    return file


def check_exports(page, solver, count, desktop):
    name, headers = SHEETS[solver]
    page.context.set_offline(True)
    try:
        table = download(page, "csv", name)
        with table.path().open(encoding="utf-8-sig", newline="") as stream:
            header, *rows = csv.reader(stream, strict=True)
        assert header == headers.split(",") and len(rows) == count > 0
        assert all(len(row) == len(header) for row in rows)
        print(name, len(rows), "rows")
        if solver in {"bin_packing_3d", "vrp"}:
            png = download(page, "png", name)
            with Image.open(png.path()) as image:
                assert image.format == "PNG" and image.width == 1920
                image.load()
                assert image.convert("RGBA").getchannel("A").getextrema() == (255, 255)
                for region in [(0, 0, 1300, 184), (1300, 0, 1920, 100), (0, 184, 1920, image.height - 120)]:
                    assert len(image.crop(region).getcolors(1_000_000)) > 50
                print(name, image.size)
            if desktop and solver == "bin_packing_3d":
                png.save_as(SHOTS / "packing-plan.png")
        else:
            assert not page.locator("#png").count()
    finally:
        page.context.set_offline(False)
    check_layout(page)


def signed(value, suffix):
    return f"{round(value, 6):+g}{suffix}" if value else "0" + suffix


def compare(page: Page, solver, baseline, mobile):
    page.get_by_role("button", name="Pin baseline").click()
    if mobile:
        page.locator("#edit").tap()
    editor = page.locator("#request")
    payload = json.loads(editor.input_value())
    if solver == "bin_packing_3d":
        payload["containers"][0].update(height=34, cost=4.05)
    else:
        payload["vehicles"] = [dict(v, capacity=20) for v in payload["vehicles"][:2]]
    editor.fill(json.dumps(payload, indent=2))
    editor.evaluate("element => element.scrollTo(0, 0)")
    assert page.locator("#csv").is_disabled() and not page.locator("#png").count()
    check_layout(page)
    data = solve(page, solver, page.locator("#solve").click)
    if solver == "bin_packing_3d":
        volume = data["overall_volume_utilization_pct"] - baseline["overall_volume_utilization_pct"]
        assert volume > 0 and round(data["total_cost"] - baseline["total_cost"], 2) == -0.75
        expected = ["-$0.75", signed(volume, " pp")]
        count = data["total_items_packed"]
    else:
        distance = data["total_fleet_distance_km"] - baseline["total_fleet_distance_km"]
        assert distance and len(data["routes"]) == 2
        expected = [signed(distance, " km"), signed(data["total_stops_visited"] - baseline["total_stops_visited"], "")]
        count = data["total_stops_visited"]
    expected.append(signed(data["solve_time_ms"] - baseline["solve_time_ms"], " ms"))
    actual = page.locator("#changes strong").all_text_contents()
    assert actual == expected, (actual, expected)
    print("Baseline deltas", actual)
    page.mouse.move(0, 0)
    if not mobile and solver == "bin_packing_3d":
        page.screenshot(path=SHOTS / "packing-comparison.png")
    check_exports(page, solver, count, not mobile)
    page.get_by_role("button", name="Clear baseline").click()
    assert not page.locator("#changes strong").count()
    check_layout(page)


def check_page(page, mobile):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.set_default_timeout(15000)
    data = solve(page, "bin_packing_3d", lambda: page.goto(URL))
    compare(page, "bin_packing_3d", data, mobile)
    for solver in ("po_split", "shift_roster", "vrp"):
        data = solve(page, solver, page.locator(f'[data-solver="{solver}"]').click)
        if solver == "vrp":
            page.locator("#theme").click()
            compare(page, solver, data, mobile)
        elif solver == "po_split":
            check_exports(page, solver, sum(len(a["items"]) for a in data["allocations"]), not mobile)
        else:
            check_exports(page, solver, sum(e["shift_count"] for e in data["schedule_by_employee"]), not mobile)
    assert not errors, errors
    print("No console errors, page errors or horizontal overflow.")


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in [(1440, 900), (390, 844)]:
            mobile = width == 390
            page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
            check_page(page, mobile)
            page.close()
        browser.close()
