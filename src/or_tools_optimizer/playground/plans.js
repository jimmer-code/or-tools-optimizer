export const clock = minutes => [Math.floor(minutes / 60), Math.floor(minutes % 60)]
  .map(n => String(n).padStart(2, "0")).join(":");

function csvCell(value) {
  if (typeof value === "number") return String(value);
  // Keep spreadsheet applications from evaluating user-provided identifiers.
  const text = /^\s*[=+@-]|^[\t\r\n]/.test(value) ? "'" + value : value;
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

function supplierRows(supplier) {
  const flags = new Map();
  for (const parcel of supplier.parcels) {
    for (const { sku } of parcel.items) {
      const flag = parcel.exceeds_cap ? "Over cap" : "Within cap";
      flags.set(sku, flags.has(sku) && flags.get(sku) !== flag ? "Mixed" : flag);
    }
  }
  // Freight and duty are supplier totals. Record each once so the columns sum correctly.
  const freight = Number((supplier.fixed_shipping_cost + supplier.parcel_shipping_cost).toFixed(4));
  return supplier.items.map((item, i) => [
    supplier.supplier_id, item.sku, item.quantity, item.line_subtotal,
    i === 0 ? freight : "", i === 0 ? supplier.duty_cost : "", flags.get(item.sku) ?? "N/A",
  ]);
}

const sheets = {
  bin_packing_3d: {
    name: "packing-plan.csv",
    headers: ["Container", "Load order", "SKU", "x", "y", "z", "dx", "dy", "dz", "Weight"],
    rows: data => data.selected_containers.flatMap(box => box.placements.map((item, i) => [
      `${box.container_id} #${box.instance_index + 1}`, i + 1, item.sku,
      item.x, item.y, item.z, item.dx, item.dy, item.dz, item.weight,
    ])),
  },
  po_split: {
    name: "po-split.csv",
    headers: ["Supplier", "SKU", "Quantity", "Goods", "Supplier freight", "Supplier duty", "Customs status"],
    rows: data => data.allocations.flatMap(supplierRows),
  },
  shift_roster: {
    name: "shift-roster.csv",
    headers: ["Employee", "Day", "Shift", "Role", "Hours"],
    rows: data => data.schedule_by_shift.flatMap(shift => shift.assignments.map(person => [
      person.employee_id, shift.day, shift.shift_id, person.skill, shift.duration_hours,
    ])),
  },
  vrp: {
    name: "vrp-routes.csv",
    headers: ["Vehicle", "Sequence", "Stop", "Arrival", "Time window", "Demand"],
    rows(data, input) {
      const windows = new Map(input.stops.map(stop => [stop.id, stop.time_window]));
      return data.routes.flatMap(route => route.stops.filter(stop => !stop.is_depot).map((stop, i) => {
        const window = windows.get(stop.node_id);
        return [route.vehicle_id, i + 1, stop.node_id, clock(stop.arrival_minutes),
          window ? `${clock(Math.ceil(window[0]))} - ${clock(window[1])}` : "Open", stop.demand];
      }));
    },
  },
};

export function planCSV(solver, data, input) {
  const { name, headers, rows } = sheets[solver];
  const lines = [headers, ...rows(data, input)].map(row => row.map(csvCell).join(","));
  return { name, text: "\ufeff" + lines.join("\r\n") + "\r\n" };
}

const cost = { field: "total_cost", label: "Cost", cash: true };
const metrics = {
  bin_packing_3d: [
    cost,
    { field: "overall_volume_utilization_pct", label: "Volume fill", unit: " pp", higherBetter: true },
  ],
  po_split: [cost, { field: "total_duty_cost", label: "Duty", cash: true }],
  shift_roster: [{ ...cost, label: "Wages" }, { field: "fairness_spread", label: "Shift spread" }],
  vrp: [
    { field: "total_fleet_distance_km", label: "Distance", unit: " km" },
    { field: "total_stops_visited", label: "Visited", higherBetter: true },
  ],
};
const time = { field: "solve_time_ms", label: "Solve time", unit: " ms" };

export function snapshot(solver, data) {
  const values = {};
  for (const { field } of [...metrics[solver], time]) {
    if (field === "total_cost" && data.cost_complete === false) continue;
    if (Number.isFinite(data[field])) values[field] = data[field];
  }
  return { solver, values };
}

export function differences(baseline, current) {
  if (baseline.solver !== current.solver) return [];
  return [...metrics[current.solver], time].flatMap(({ field, label, cash, unit = "", higherBetter }) => {
    if (!(field in baseline.values && field in current.values)) return [];
    const delta = Number((current.values[field] - baseline.values[field]).toFixed(6));
    const sign = delta > 0 ? "+" : delta < 0 ? "-" : "";
    const amount = Math.abs(delta).toLocaleString("en-US", {
      minimumFractionDigits: cash ? 2 : 0, maximumFractionDigits: 6,
    });
    const text = sign + (cash ? "$" : "") + amount + unit;
    const improvement = higherBetter ? delta : -delta;
    return [{ label, text, improvement }];
  });
}
