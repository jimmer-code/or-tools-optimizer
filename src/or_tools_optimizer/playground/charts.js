import { $, colors, escape, icon, meter, metric, observeCanvas, table } from "./ui.js";
import { clock } from "./plans.js";

const money = value => "$" + value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const sum = (list, key) => list.reduce((total, item) => total + item[key], 0);
const swatch = index => `<span class="swatch" style="background:${colors[index % colors.length]}"></span>`;

export function orderView(root, summary, input, data) {
  const allocations = data.allocations;
  const parcels = allocations.flatMap(a => a.parcels);
  const over = parcels.filter(parcel => parcel.exceeds_cap);
  const cap = input.customs_parcel_cap_usd;
  const total = data.total_cost;
  const costs = [data.total_goods_cost, data.total_shipping_cost, data.total_duty_cost, total];
  const names = ["Goods", "Shipping", "Duty", "Landed cost"];
  const columns = costs.map((cost, i) => {
    const base = i === 3 ? 0 : costs.slice(0, i).reduce((a, b) => a + b, 0);
    const bottom = 100 * base / (total || 1);
    const height = 100 * cost / (total || 1);
    return `<div class="column">
      <div class="amount" style="bottom:${bottom}%;height:${height}%;background:${colors[i]}">
        <strong>${money(cost)}</strong>
      </div><span>${names[i]}</span></div>`;
  });
  const rows = allocations.map((a, i) => `<tr>
    <th scope="row">${swatch(i)}${escape(a.supplier_id)}</th>
    <td>${sum(a.items, "quantity")}</td><td>${money(a.goods_subtotal)}</td>
    <td>${money(a.fixed_shipping_cost + a.parcel_shipping_cost)}</td><td>${money(a.duty_cost)}</td>
    <td><strong>${money(a.total_supplier_cost)}</strong></td></tr>`).join("");
  root.innerHTML = `<div class="bar"><h2>${icon("chart")}Landed cost</h2><strong>${money(total)}</strong></div>
    <div class="chart-body">
      <div class="waterfall">${columns.join("")}</div>
      <h3>Supplier allocation</h3>
      ${table("Supplier allocation", ["Supplier", "Units", "Goods", "Freight", "Duty", "Total"], rows)}
      ${cap ? `<h3>Customs declarations <span>${money(cap)} threshold</span></h3>
        <div class="parcels">${allocations.map(a => `<div><span>${escape(a.supplier_id)}</span><div>
          ${a.parcels.map(p => `<span class="${p.exceeds_cap ? "taxable" : "exempt"}">${money(p.goods_value)}
          ${p.exceeds_cap ? ` · +${money(p.duty_cost)} duty` : " · within cap"}</span>`).join("")}</div></div>`).join("")}</div>` : ""}
    </div>`;
  summary.insertAdjacentHTML("beforeend", `<section>
    ${metric("Landed cost", money(total))}${metric("Suppliers", allocations.length)}
    ${metric("Units", sum(input.demands, "quantity"))}
    ${cap ? metric("Within cap", `${parcels.length - over.length} / ${parcels.length} parcels`) : ""}
    ${metric("Duty", money(data.total_duty_cost))}</section>
    <section><h3>Units by supplier</h3>${allocations.map((a, i) => {
      const units = sum(a.items, "quantity");
      return meter(a.supplier_id, units, units / sum(input.demands, "quantity") * 100, colors[i % colors.length]) +
        `<p class="hint">${a.items.map(item => `${escape(item.sku)} × ${item.quantity}`).join(" · ")}</p>`;
    }).join("")}</section>`);
}

export function rosterView(root, summary, input, data) {
  const shifts = data.schedule_by_shift, staff = data.schedule_by_employee;
  const skills = [...new Set(data.coverage_details.map(item => item.skill))];
  const coverage = data.coverage_details;
  const roles = skills.map((skill, i) => `<span>${swatch(i)}${escape(skill)}</span>`);
  const rows = staff.map(emp => {
    const assignments = new Map(emp.shifts.map(s => [s.shift_id, s.skill]));
    const cells = shifts.map(shift => {
      const skill = assignments.get(shift.shift_id);
      const index = skills.indexOf(skill);
      return `<td>${skill ? `<span style="--role:${colors[index % colors.length]}">${escape(skill)}</span>` : "–"}</td>`;
    });
    return `<tr><th scope="row">${escape(emp.employee_id)}</th>${cells.join("")}<td>${emp.total_hours} h</td></tr>`;
  });
  const totals = shifts.map(s => {
    const details = coverage.filter(d => d.shift_id === s.shift_id);
    return `<td class="${details.every(d => d.met) ? "success" : "fail"}">${sum(details, "assigned")}/${sum(details, "required")}</td>`;
  });
  rows.push(`<tr><th scope="row">Coverage</th>${totals.join("")}<td>${sum(staff, "total_hours")} h</td></tr>`);
  const headers = shifts.map(s => `${escape(s.shift_id)}<small>${clock(s.start_hour * 60)}</small>`);
  root.innerHTML = `<div class="bar"><h2>${icon("calendar")}Shift coverage</h2>
    <select id="day" aria-label="Show shifts for day"></select></div>
    <div class="chart-body roster"><div class="legend">${roles.join("")}</div>
    ${table("Employee assignments by shift and start time", ["Staff", ...headers, "Total"], rows.join(""))}</div>`;
  const days = [...new Set(shifts.map(shift => shift.day))];
  const day = $("#day");
  day.add(new Option(`All ${shifts.length} shifts`));
  days.forEach(value => day.add(new Option(typeof value === "number" ? `Day ${value + 1}` : value)));
  day.onchange = () => {
    const selected = days[day.selectedIndex - 1];
    for (const row of root.querySelectorAll("tr")) {
      shifts.forEach((shift, i) => {
        row.cells[i + 1].hidden = selected !== undefined && shift.day !== selected;
      });
      row.cells[row.cells.length - 1].hidden = selected !== undefined;
    }
  };
  if (window.matchMedia("(max-width: 600px)").matches) {
    day.selectedIndex = 1;
    day.onchange();
  }
  summary.insertAdjacentHTML("beforeend", `<section>${metric("Employees", staff.length)}
    ${metric("Assignments", sum(staff, "shift_count"))}${metric("Shift spread", data.fairness_spread)}
    ${data.cost_complete ? metric("Wages", money(data.total_cost)) : ""}
    ${metric("Minimum rest", `${input.min_rest_hours ?? 11} h`)}</section>
    <section><h3>Skill coverage</h3>${skills.map((skill, i) => {
      const details = coverage.filter(item => item.skill === skill);
      const count = sum(details, "assigned"), required = sum(details, "required");
      return meter(skill, `${count} / ${required}`, count / required * 100, colors[i % colors.length]);
    }).join("")}${metric("Missing roles", coverage.filter(d => !d.met).length)}</section>`);
}

function drawMap(ctx, width, height, style, nodes, routes, dropped) {
  const points = [...nodes.values()];
  const lats = points.map(p => p.lat), lons = points.map(p => p.lon);
  const west = Math.min(...lons), east = Math.max(...lons);
  const south = Math.min(...lats), north = Math.max(...lats);
  const factor = Math.cos((south + north) * Math.PI / 360);
  const scale = Math.min((width - 90) / ((east - west) * factor || 0.00001), (height - 80) / (north - south || 0.00001));
  function coords(node) {
    const point = nodes.get(node);
    return [width / 2 + (point.lon - (west + east) / 2) * factor * scale,
      height / 2 - (point.lat - (south + north) / 2) * scale];
  }
  ctx.font = "11px ui-monospace, monospace";
  ctx.fillStyle = style.getPropertyValue("--muted");
  ctx.fillText(`${north.toFixed(4)}°`, 14, 22);
  ctx.fillText(`${south.toFixed(4)}°`, 14, height - 14);
  ctx.textAlign = "right";
  ctx.fillText(`${east.toFixed(4)}°`, width - 14, height - 14);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  routes.forEach((route, i) => {
    const color = colors[i % colors.length];
    ctx.beginPath();
    for (const stop of route.stops) ctx.lineTo(...coords(stop.node_id));
    ctx.strokeStyle = color;
    ctx.globalAlpha = 0.085;
    ctx.fillStyle = color;
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.lineWidth = 3;
    ctx.stroke();
  });
  const positions = [];
  function marker(id, color, label) {
    const [x, y] = coords(id);
    ctx.beginPath();
    ctx.arc(x, y, 11, 0, 2 * Math.PI);
    ctx.fillStyle = style.getPropertyValue("--paper");
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.stroke();
    ctx.font = "bold 11px system-ui";
    ctx.fillStyle = style.getPropertyValue("--ink");
    ctx.fillText(label, x, y);
    if (width < 500 && label !== "D") return;
    ctx.font = "12px system-ui";
    const size = ctx.measureText(id).width / 2;
    for (const [dx, dy] of [[0, -22], [0, 22], [size + 18, 0], [-size - 18, 0]]) {
      const px = x + dx, py = y + dy;
      if (px - size < 5 || px + size > width - 5 || py < 10 || py > height - 10) continue;
      if (positions.some(([a, b, w]) => Math.abs(px - a) < size + w + 5 && Math.abs(py - b) < 17)) continue;
      if (points.some(p => {
        const [a, b] = coords(p.id);
        return Math.abs(px - a) < size + 12 && Math.abs(py - b) < 18;
      })) continue;
      ctx.lineWidth = 4;
      ctx.strokeStyle = style.getPropertyValue("--surface");
      ctx.strokeText(id, px, py);
      ctx.fillText(id, px, py);
      positions.push([px, py, size]);
      break;
    }
  }
  marker(routes[0].stops[0].node_id, style.getPropertyValue("--ink"), "D");
  routes.forEach((route, i) => route.stops.slice(1, -1).forEach((s, j) =>
    marker(s.node_id, colors[i % colors.length], j + 1)));
  for (const stop of dropped) marker(stop.stop_id, "#db5f55", "×");
}

export function routeView(root, summary, input, data) {
  const nodes = new Map([input.depot, ...input.stops].map(node => [node.id, node]));
  const routes = data.routes;
  const rows = routes.flatMap((route, i) => route.stops.slice(1, -1).map((visit, j) => {
    const node = nodes.get(visit.node_id);
    const arrival = visit.arrival_minutes;
    const [start, end] = node.time_window || [route.start_minutes, route.end_minutes];
    const pct = 100 * (arrival - start) / (end - start || 1);
    return `<tr><th scope="row">${swatch(i)}${escape(route.vehicle_id)} · ${j + 1}</th>
      <td>${escape(node.id)}<small>${node.lat}, ${node.lon}</small></td>
      <td>${clock(arrival)}</td><td>${node.time_window ? `${clock(start)} – ${clock(end)}
        <div class="window"><span style="left:${pct}%"></span></div>` : "Open"}</td>
      <td class="${arrival >= start && arrival <= end ? "success" : "fail"}">${arrival >= start && arrival <= end ? "On time" : "Outside"}</td></tr>`;
  }));
  root.innerHTML = `<div class="bar"><h2>${icon("route")}Route map</h2><span>CVRPTW</span></div>
    <div class="map"><canvas aria-label="Vehicle paths with numbered stops in visit order. D marks the depot."></canvas></div>
    <div class="stops"><h3>Arrival windows <span>${data.total_stops_visited} stops</span></h3>
    ${table("Scheduled arrivals and time windows", ["Vehicle", "Stop", "Arrival", "Window", "Status"], rows.join(""))}</div>`;
  summary.insertAdjacentHTML("beforeend", `<section>
    ${metric("Fleet distance", data.total_fleet_distance_km + " km")}
    ${metric("Stops visited", `${data.total_stops_visited} / ${data.total_stops_requested}`)}
    ${metric("Depot", input.depot.id)}${metric("Coordinates", `${input.depot.lat}, ${input.depot.lon}`)}
    ${data.dropped_stops.map(stop => metric("Dropped", stop.stop_id)).join("")}
    </section><section><h3>Vehicle loads</h3>${routes.map((r, i) =>
      meter(r.vehicle_id, `${r.load_utilization_pct}%`, r.load_utilization_pct, colors[i % colors.length]) +
      `<p class="hint">${r.total_demand} / ${r.capacity} units · ${r.distance_km} km · ${r.visited_stop_count} stops</p>`
    ).join("")}</section>`);
  const paint = (ctx, w, h, style) => drawMap(ctx, w, h, style, nodes, routes, data.dropped_stops);
  return observeCanvas($("canvas"), paint, () => ({
    data,
    title: `CVRPTW route plan · ${input.depot.id}`,
    subtitle: [
      `${data.total_fleet_distance_km} km total`,
      `${data.total_stops_visited} / ${data.total_stops_requested} stops visited`,
      `${routes.length} ${routes.length === 1 ? "vehicle" : "vehicles"}`,
    ].join("    ·    "),
    legend: routes.map((route, i) => [colors[i % colors.length], `${route.vehicle_id} · ${route.distance_km} km`]),
  }));
}
