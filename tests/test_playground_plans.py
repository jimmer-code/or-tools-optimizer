"""Run the browser's pure plan functions with Node, without a JS package install."""

import csv
import io
import json
import subprocess
from pathlib import Path

import pytest

PLANS = Path(__file__).parents[1] / "src/or_tools_optimizer/playground/plans.js"


def evaluate(expression, **values):
    script = f"{PLANS.read_text()}\nconst args = {json.dumps(values)};\nconsole.log(JSON.stringify({expression}));"
    output = subprocess.check_output(["node", "--input-type=module"], input=script, text=True)
    return json.loads(output)


def sheet(solver, data, payload=None):
    result = evaluate("planCSV(args.solver, args.data, args.input)", solver=solver, data=data, input=payload)
    text = result["text"]
    assert text.startswith("\ufeff") and text.endswith("\r\n")
    return list(csv.reader(io.StringIO(text[1:], newline=""), strict=True))


def test_packing_order_escaping_and_spreadsheet_formulas():
    item = dict(sku='零件, "A"\r\nB', x=0, y=2, z=3, dx=4, dy=5, dz=6, weight=0.75)
    boxes = [dict(container_id="L", instance_index=i, placements=[item, dict(item, sku="  =1+2")])
             for i in range(2)]
    rows = sheet("bin_packing_3d", dict(selected_containers=boxes))
    assert rows[1] == ["L #1", "1", item["sku"], "0", "2", "3", "4", "5", "6", "0.75"]
    assert rows[2][1:3] == ["2", "'  =1+2"]
    assert rows[3][:2] == ["L #2", "1"]


def test_supplier_totals_and_mixed_customs_flags():
    items = [dict(sku=sku, quantity=2, line_subtotal=6) for sku in ("A", "B")]
    supplier = dict(supplier_id="S", items=items, fixed_shipping_cost=0.1, parcel_shipping_cost=0.2,
                    duty_cost=2, parcels=[dict(exceeds_cap=True, items=[items[0]]),
                                          dict(exceeds_cap=False, items=items)])
    rows = sheet("po_split", dict(allocations=[supplier]))
    assert rows[1:] == [["S", "A", "2", "6", "0.3", "2", "Mixed"],
                        ["S", "B", "2", "6", "", "", "Within cap"]]
    supplier["parcels"] = []
    assert sheet("po_split", dict(allocations=[supplier]))[1][-1] == "N/A"


def test_roster_overnight_duration_and_date():
    shift = dict(day="2026-12-30", shift_id="Night", duration_hours=7.5,
                 assignments=[dict(employee_id="王, 一", skill="Picker")])
    assert sheet("shift_roster", dict(schedule_by_shift=[shift]))[1] == [
        "王, 一", "2026-12-30", "Night", "Picker", "7.5",
    ]


def test_routes_exclude_depots_and_use_effective_windows():
    depot = dict(is_depot=True)
    visits = [dict(node_id=name, is_depot=False, arrival_minutes=545, demand=1) for name in "AB"]
    route = dict(vehicle_id="V", stops=[depot, *visits, depot])
    payload = dict(stops=[dict(id="A", time_window=[480.5, 600.5]), dict(id="B")])
    assert sheet("vrp", dict(routes=[route]), payload)[1:] == [
        ["V", "1", "A", "09:05", "08:01 - 10:00", "1"],
        ["V", "2", "B", "09:05", "Open", "1"],
    ]


def test_baselines_are_independent_of_response_mutations_and_other_solvers():
    changes = evaluate("""(() => {
        const data = {total_cost: 4.8, solve_time_ms: 10};
        const pinned = snapshot('bin_packing_3d', data);
        data.total_cost = 4.05;
        return [differences(pinned, snapshot('bin_packing_3d', data)),
                differences(pinned, snapshot('po_split', data))];
    })()""")
    assert [item["text"] for item in changes[0]] == ["-$0.75", "0 ms"]
    assert changes[1] == []


@pytest.mark.parametrize("solver,baseline,current,expected", [
    ("bin_packing_3d", dict(total_cost=20, overall_volume_utilization_pct=70.2),
     dict(total_cost=7.6, overall_volume_utilization_pct=75), ["-$12.40", "+4.8 pp"]),
    ("vrp", dict(total_fleet_distance_km=23.2, total_stops_visited=8),
     dict(total_fleet_distance_km=20, total_stops_visited=9), ["-3.2 km", "+1"]),
    ("po_split", dict(total_cost=1, total_duty_cost=0),
     dict(total_cost=1.0001, total_duty_cost=0), ["+$0.0001", "$0.00"]),
    ("shift_roster", dict(cost_complete=False, fairness_spread=0),
     dict(cost_complete=True, total_cost=20, fairness_spread=1), ["+1"]),
])
def test_comparison_units_signs_and_missing_wages(solver, baseline, current, expected):
    changes = evaluate("differences(snapshot(args.solver, args.a), snapshot(args.solver, args.b))",
                       solver=solver, a=dict(baseline, solve_time_ms=8.2), b=dict(current, solve_time_ms=7.9))
    assert [item["text"] for item in changes] == [*expected, "-0.3 ms"]
    assert changes[-1]["improvement"] > 0
