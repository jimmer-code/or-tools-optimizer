import { $, colors, escape, icon, meter, metric, observeCanvas } from "./ui.js";

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const radians = degrees => degrees * Math.PI / 180;
const cuboid = (x, y, z, a, b, c) => [
  [x, y, z], [a, y, z], [a, b, z], [x, b, z],
  [x, y, c], [a, y, c], [a, b, c], [x, b, c],
];

// Draw distant boxes first. A separating plane places one box behind the
// other unless another axis separates them in the opposite direction.
function backToFront(items, direction) {
  function behind(a, b) {
    let farther = false;
    for (const [axis, sign] of Object.entries(direction)) {
      const size = "d" + axis;
      const [left, right] = sign >= 0 ? [a, b] : [b, a];
      const epsilon = Number.EPSILON * Math.max(left[axis], right[axis], left[size], right[size]);
      if (left[axis] + left[size] <= right[axis] + epsilon) farther = true;
      if (right[axis] + right[size] <= left[axis] + epsilon) return false;
    }
    return farther;
  }
  const seen = new Set(), ordered = [];
  function visit(item) {
    if (seen.has(item)) return;
    seen.add(item);
    for (const other of items) if (behind(other, item)) visit(other);
    ordered.push(item);
  }
  items.forEach(visit);
  return ordered;
}

export function packingView(root, summary, input, data) {
  const containers = data.selected_containers;
  const palette = new Map([...new Set(input.items.map(item => item.sku))].map((name, i) => [name, colors[i % colors.length]]));
  root.innerHTML = `<div class="bar">
      <h2>${icon("box")}Packing view</h2>
      <select id="angle" aria-label="Camera angle"><option>Isometric</option><option>Top</option><option>Front</option><option>Side</option><option hidden>Custom</option></select>
    </div>
    <div class="scene">
      <canvas tabindex="0" aria-label="3D packing. Drag or use arrow keys to rotate. Scroll or use plus and minus to zoom."></canvas>
      <div class="scene-tools">
        <button id="zoom-in" aria-label="Zoom in">${icon("plus")}</button>
        <button id="zoom-out" aria-label="Zoom out">${icon("minus")}</button>
        <button id="fit" aria-label="Reset view">${icon("fit")}</button>
      </div>
      <select id="container" aria-label="Container"></select>
      <div id="inspect" hidden></div>
    </div>
    <div class="timeline">
      <div class="row"><h3>Loading sequence</h3><output for="step"></output></div>
      <div class="controls">
        <button id="play" aria-label="Play loading sequence">${icon("play")}</button>
        <button id="back" aria-label="Previous item">${icon("back")}</button>
        <input type="range" id="step" aria-label="Items loaded" min="0">
        <button id="next" aria-label="Next item">${icon("next")}</button>
      </div>
    </div>`;

  const canvas = $("canvas"), slider = $("#step"), angle = $("#angle"), inspect = $("#inspect");
  const selector = $("#container");
  containers.forEach(box => selector.add(new Option(`${box.container_id} · #${box.instance_index + 1}`)));
  selector.disabled = containers.length === 1;
  const info = document.createElement("div");
  summary.append(info);
  let container, contents, count, timer, drag, hover, selected;
  let azimuth = 35, elevation = 29, zoom = 1;
  let faces = [];
  const viewer = observeCanvas(canvas, paint, () => ({
    data,
    title: `3D packing plan · ${selector.value}`,
    subtitle: [
      `${count} / ${container.placements.length} items loaded`,
      `Planned volume ${container.volume_utilization_pct}%`,
      `Weight ${container.total_weight} / ${container.max_weight}`,
    ].join("    ·    "),
    legend: contents.map(({ sku, items }) => [palette.get(sku), `${sku} × ${items.length}`]),
  }));

  function paint(ctx, width, height, style) {
    if (!container || !width || !height) return;
    const { length: L, width: W, height: H, placements } = container;
    const c = Math.cos(radians(azimuth)), s = Math.sin(radians(azimuth));
    const ce = Math.cos(radians(elevation)), se = Math.sin(radians(elevation));
    const pad = width < 500 ? 70 : 148;
    const scale = zoom * Math.min((width - pad) / (Math.abs(c) * L + Math.abs(s) * W),
      (height - 146) / (se * (Math.abs(s) * L + Math.abs(c) * W) + H * ce));
    const project = ([x, y, z]) => [
      width / 2 + scale * (c * (x - L / 2) + s * (y - W / 2)),
      height / 2 - 4 + scale * (se * (s * (x - L / 2) - c * (y - W / 2)) - ce * (z - H / 2)),
    ];
    const muted = style.getPropertyValue("--muted");
    const ink = style.getPropertyValue("--ink");
    function path(points) {
      const shape = new Path2D();
      shape.moveTo(...points[0]);
      points.slice(1).forEach(p => shape.lineTo(...p));
      return shape;
    }
    function line(a, b, color, weight = 1) {
      ctx.strokeStyle = color;
      ctx.lineWidth = weight;
      ctx.stroke(path([a, b]));
    }
    const frame = cuboid(0, 0, 0, L, W, H).map(project);
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.fillStyle = style.getPropertyValue("--floor");
    ctx.fill(path(frame.slice(0, 4)));
    ctx.globalAlpha = 0.19;
    for (let i = 1; i < 10; i++) {
      line(project([L * i / 10, 0, 0]), project([L * i / 10, W, 0]), muted);
      line(project([0, W * i / 10, 0]), project([L, W * i / 10, 0]), muted);
    }
    ctx.globalAlpha = 0.68;
    ctx.setLineDash([4, 5]);
    for (let i = 0; i < 4; i++) {
      line(frame[i], frame[(i + 1) % 4], muted);
      line(frame[i], frame[i + 4], muted);
    }
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    faces = [];
    const active = hover || selected;
    const order = backToFront(placements.slice(0, count), { x: s, y: -c, z: 1 });
    for (const item of order) {
      const { x, y, z, dx, dy, dz, sku } = item;
      const points = cuboid(x, y, z, x + dx, y + dy, z + dz).map(project);
      const color = palette.get(sku);
      const front = c >= 0 ? [0, 1, 5, 4] : [2, 3, 7, 6];
      const side = s >= 0 ? [1, 2, 6, 5] : [3, 0, 4, 7];
      const highlight = item === active;
      for (const [indices, shade] of [[side, "#15294b40"], [front, "#ffffff09"], [[4, 5, 6, 7], "#ffffff46"]]) {
        const face = path(indices.map(i => points[i]));
        face.closePath();
        ctx.fillStyle = color;
        ctx.fill(face);
        ctx.fillStyle = shade;
        ctx.fill(face);
        if (active && !highlight) {
          ctx.fillStyle = style.getPropertyValue("--veil");
          ctx.fill(face);
        }
        ctx.lineWidth = highlight ? 2.6 : 1.15;
        ctx.strokeStyle = highlight ? ink : "#ffffffcf";
        ctx.stroke(face);
        faces.push({ face, item });
      }
    }
    ctx.globalAlpha = 0.72;
    for (let i = 0; i < 4; i++) {
      line(frame[4 + i], frame[4 + (i + 1) % 4], muted, 1.15);
      if ((s >= 0 ? i === 1 || i === 2 : i === 0 || i === 3) ||
          (c >= 0 ? i < 2 : i >= 2)) line(frame[i], frame[4 + i], muted);
    }
    ctx.globalAlpha = 1;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = "12px ui-monospace, monospace";
    function dimension(a, b, value) {
      const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (length < 55) return;
      const midX = (a[0] + b[0]) / 2, midY = (a[1] + b[1]) / 2;
      let theta = Math.atan2(b[1] - a[1], b[0] - a[0]);
      if (Math.abs(theta) > Math.PI / 2) theta += Math.PI;
      const sign = Math.sign((midY - height / 2) * Math.cos(theta) - (midX - width / 2) * Math.sin(theta)) || 1;
      ctx.save();
      ctx.translate(midX, midY);
      ctx.rotate(theta);
      ctx.translate(0, sign * (width < 500 ? 14 : 23));
      const gap = ctx.measureText(value).width / 2 + 7;
      for (const edge of [-1, 1]) {
        const end = edge * length / 2;
        line([end, -4], [end, 4], muted);
        line([edge * gap, 0], [end, 0], muted);
      }
      ctx.fillStyle = muted;
      ctx.fillText(value, 0, 0);
      ctx.restore();
    }
    const near = c >= 0 ? (s >= 0 ? 1 : 0) : (s >= 0 ? 2 : 3);
    const right = (near + 1) % 4;
    dimension(frame[near], frame[right], near % 2 ? W : L);
    dimension(frame[near], frame[(near + 3) % 4], near % 2 ? L : W);
    if (elevation < 70) dimension(frame[right], frame[right + 4], H);

    const origin = [42, height - 37];
    ctx.font = "600 11px system-ui";
    for (const [axis, dx, dy, color] of [["X", c, s * se, "#df4759"], ["Y", s, -c * se, "#169777"], ["Z", 0, -ce, "#4a78ed"]]) {
      if (Math.hypot(dx, dy) < 0.2) continue;
      line(origin, [origin[0] + dx * 25, origin[1] + dy * 25], color, 2);
      ctx.fillStyle = color;
      ctx.fillText(axis, origin[0] + dx * 35, origin[1] + dy * 35);
    }
  }

  function refresh() {
    const item = hover || selected;
    inspect.hidden = !item;
    if (item) inspect.innerHTML = `<strong>${escape(item.sku)}</strong>
      <div>x, y, z &nbsp; (${item.x}, ${item.y}, ${item.z})</div>
      <div>dx, dy, dz &nbsp; (${item.dx}, ${item.dy}, ${item.dz})</div>`;
    viewer.draw();
  }

  function hit(event) {
    const rect = canvas.getBoundingClientRect();
    const ctx = canvas.getContext("2d");
    return faces.findLast(({ face }) => ctx.isPointInPath(face,
      (event.clientX - rect.left) * canvas.width / rect.width,
      (event.clientY - rect.top) * canvas.height / rect.height))?.item;
  }
  function rotate(x, y) {
    azimuth += x;
    elevation = clamp(elevation + y, 0, 90);
    angle.value = "Custom";
    hover = null;
    refresh();
  }
  function magnify(factor) {
    zoom = clamp(zoom * factor, 0.5, 3);
    refresh();
  }
  canvas.onpointerdown = event => {
    if (event.button !== 0 || !event.isPrimary) return;
    canvas.setPointerCapture(event.pointerId);
    drag = { x: event.clientX, y: event.clientY, moved: false };
  };
  canvas.onpointermove = event => {
    if (!event.isPrimary) return;
    if (drag) {
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 3) return;
      drag = { x: event.clientX, y: event.clientY, moved: true };
      rotate(dx * 0.5, dy * 0.4);
    } else if (event.pointerType !== "touch") {
      const item = hit(event);
      if (item !== hover) { hover = item; refresh(); }
    }
  };
  canvas.onpointerup = event => {
    if (!event.isPrimary || !drag) return;
    if (!drag.moved) {
      const item = hit(event);
      selected = selected === item ? null : item;
      hover = null;
      refresh();
    }
    drag = null;
  };
  canvas.onlostpointercapture = () => { drag = null; };
  canvas.onpointerleave = () => { hover = null; refresh(); };
  canvas.onwheel = event => {
    if (event.ctrlKey) return;
    event.preventDefault();
    magnify(Math.exp(-event.deltaY / 600));
  };
  canvas.onkeydown = event => {
    const moves = { ArrowLeft: [-10, 0], ArrowRight: [10, 0], ArrowUp: [0, 10], ArrowDown: [0, -10] };
    if (moves[event.key]) {
      event.preventDefault();
      rotate(...moves[event.key]);
    } else if (event.key === "+" || event.key === "-") magnify(event.key === "+" ? 1.2 : 1 / 1.2);
  };
  angle.onchange = () => {
    [azimuth, elevation] = [[35, 29], [0, 90], [0, 0], [90, 0]][angle.selectedIndex];
    zoom = 1;
    refresh();
  };
  $("#fit").onclick = () => {
    selected = hover = null;
    angle.selectedIndex = 0;
    angle.onchange();
  };
  $("#zoom-in").onclick = () => magnify(1.2);
  $("#zoom-out").onclick = () => magnify(1 / 1.2);

  function pause() {
    clearInterval(timer);
    timer = null;
    $("#play").innerHTML = icon("play");
    $("#play").setAttribute("aria-label", "Play loading sequence");
  }
  function step(value) {
    count = clamp(value, 0, container.placements.length);
    slider.value = count;
    slider.style.setProperty("--progress", `${100 * count / container.placements.length}%`);
    $("output").textContent = `${count} / ${container.placements.length} items`;
    $("#back").disabled = !count;
    $("#next").disabled = count === container.placements.length;
    if ($("#next").disabled) pause();
    hover = selected = null;
    refresh();
  }
  slider.oninput = () => { pause(); step(slider.valueAsNumber); };
  $("#next").onclick = () => { pause(); step(count + 1); };
  $("#back").onclick = () => { pause(); step(count - 1); };
  $("#play").onclick = () => {
    if (timer) return pause();
    if (count === container.placements.length) step(0);
    $("#play").innerHTML = icon("pause");
    $("#play").setAttribute("aria-label", "Pause loading sequence");
    timer = setInterval(() => step(count + 1), 600);
  };
  selector.onchange = () => {
    pause();
    container = containers[selector.selectedIndex];
    const box = container;
    contents = [...palette.keys()].map(sku => ({
      sku, items: box.placements.filter(item => item.sku === sku),
    })).filter(group => group.items.length);
    info.innerHTML = `<section>
      ${metric("Items packed", `${data.total_items_packed} / ${data.total_items_requested}`)}
      ${metric("Containers", data.total_containers_used)}
      ${metric("Total cost", data.total_cost)}
      </section>
      <section><h3>Container utilization</h3>
      ${meter("Volume", box.volume_utilization_pct + "%", box.volume_utilization_pct, colors[0])}
      ${meter(`Weight · ${box.total_weight} / ${box.max_weight}`, box.weight_utilization_pct + "%", box.weight_utilization_pct, colors[1])}
      </section>
      <section><h3>Contents <span>${contents.length} SKUs</span></h3>
      ${contents.map(({ sku, items }, index) => `<button class="sku" data-index="${index}">
        <span class="swatch" style="background:${palette.get(sku)}"></span>${escape(sku)}
        <b>× ${items.length}</b></button>`).join("")}
      </section>`;
    for (const button of info.querySelectorAll(".sku")) {
      button.onclick = () => {
        const { items } = contents[button.dataset.index];
        const item = items[(items.indexOf(selected) + 1) % items.length];
        pause();
        step(box.placements.indexOf(item) + 1);
        selected = item;
        refresh();
      };
    }
    slider.max = box.placements.length;
    step(box.placements.length);
  };
  selector.onchange();
  return { ...viewer, destroy() { pause(); viewer.destroy(); } };
}
