const paths = {
  box: "M12 2 3 7v10l9 5 9-5V7L12 2ZM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5",
  split: "M6 3v12m0 0a3 3 0 1 0 .01 0M6 12c0-5 12 1 12-5V3m-3 3 3-3 3 3M3 6l3-3 3 3",
  calendar: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM7 3v4m10-4v4M3 10h18M8 15h.1m4 0h.1m4 0h.1",
  route: "M6 15a3 3 0 1 0 .01 6A3 3 0 0 0 6 15Zm12-12a3 3 0 1 0 .01 6A3 3 0 0 0 18 3ZM9 18h9a3 3 0 0 0 0-6H6a3 3 0 0 1 0-6h9",
  tune: "M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10M7 4h4v4H7zM13 10h4v4h-4zM7 16h4v4H7z",
  code: "m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  moon: "M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z",
  sun: "M17 12a5 5 0 1 0-10 0 5 5 0 1 0 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
  undo: "M3 4v6h6M3 10a9 9 0 1 1 2 8",
  braces: "M8 3H6v7l-3 2 3 2v7h2m8-18h2v7l3 2-3 2v7h-2",
  play: "M6 4v16l13-8Z",
  back: "M5 5v14m14 0L9 12l10-7Z",
  next: "M19 5v14M5 5v14l10-7Z",
  pause: "M8 5v14M16 5v14",
  chart: "M4 4v16h16M9 15v-4m5 4V5m5 10V9",
  close: "M6 6l12 12M18 6 6 18",
  copy: "M9 9h12v12H9zM5 15H3V3h12v2",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  pin: "m15 3 6 6-3 1-5 5-1 5-8-8 5-1 5-5zM8 16l-5 5",
  check: "m5 12 4 4 10-10",
  shield: "m12 2 8 3v6q0 7-8 11-8-4-8-11V5Z M8.5 11.5l2.5 2.5 5-5",
  clock: "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0M12 7v5l3 2",
  plus: "M5 12h14M12 5v14",
  minus: "M5 12h14",
  fit: "M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5",
  frame: "M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z",
};

export const $ = selector => document.querySelector(selector);
export const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`;
export const colors = ["#527ef4", "#23b3a4", "#f2a74a", "#a082e8", "#e46b75", "#5699b4"];

export function escape(value) {
  const span = document.createElement("span");
  span.textContent = String(value);
  return span.innerHTML;
}

export function metric(name, value) {
  return `<div class="row"><span>${escape(name)}</span><strong>${escape(value)}</strong></div>`;
}

export function meter(name, value, pct, color) {
  return `${metric(name, value)}<div class="track"><div style="width:${Math.min(100, pct)}%;background:${color}"></div></div>`;
}

export function table(title, headers, body) {
  return `<div tabindex="0" role="region" aria-label="${title}" class="scroll">
    <table><thead><tr>${headers.map(h => `<th scope="col">${h}</th>`).join("")}</tr></thead>
    <tbody>${body}</tbody></table></div>`;
}

export function observeCanvas(canvas, paint, describe) {
  const context = canvas.getContext("2d");
  function draw() {
    const { clientWidth: width, clientHeight: height } = canvas;
    const scale = window.devicePixelRatio;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    context.scale(scale, scale);
    paint(context, width, height, getComputedStyle(canvas));
  }
  const observer = new ResizeObserver(draw);
  observer.observe(canvas);
  draw();
  function blueprint() {
    return renderBlueprint(canvas, paint, describe());
  }
  return { draw, blueprint, destroy: () => observer.disconnect() };
}

function renderBlueprint(canvas, paint, { title, subtitle, legend, data }) {
  const sheet = document.createElement("canvas");
  const ctx = sheet.getContext("2d");
  const style = getComputedStyle(canvas);
  const color = name => style.getPropertyValue("--" + name);
  const { clientWidth: width, clientHeight: height } = canvas;
  const scale = 960 / width;
  const sceneHeight = Math.round(height * scale);
  const header = 92;
  const columns = Math.min(4, legend.length);
  const rows = Math.ceil(legend.length / columns);
  sheet.width = 1920;
  sheet.height = 2 * (header + sceneHeight + 32 + rows * 28);
  ctx.scale(2, 2);
  ctx.fillStyle = color("paper");
  ctx.fillRect(0, 0, 960, sheet.height / 2);
  ctx.fillStyle = color("ink");
  ctx.font = "600 23px system-ui";
  ctx.fillText(title, 30, 39, 660);
  ctx.fillStyle = color("muted");
  ctx.font = "15px system-ui";
  ctx.fillText(subtitle, 30, 67, 900);
  const passed = data.verification.passed;
  const status = data.status + (passed ? "  /  Verified" : "  /  Verification failed");
  ctx.font = "600 14px system-ui";
  const badgeWidth = ctx.measureText(status).width + 28;
  ctx.fillStyle = color(passed ? "positive" : "soft");
  ctx.beginPath();
  ctx.roundRect(930 - badgeWidth, 16, badgeWidth, 32, 6);
  ctx.fill();
  ctx.fillStyle = color(passed ? "green" : "error");
  ctx.fillText(status, 944 - badgeWidth, 37);

  // Repaint in the live viewport's coordinates to preserve zoom, labels and framing.
  ctx.save();
  ctx.translate(0, header);
  ctx.beginPath();
  ctx.rect(0, 0, 960, sceneHeight);
  ctx.clip();
  ctx.fillStyle = color("surface");
  ctx.fill();
  ctx.fillStyle = color("grid");
  for (let x = 8; x < 960; x += 16) {
    for (let y = 8; y < sceneHeight; y += 16) ctx.fillRect(x, y, 1.5, 1.5);
  }
  ctx.scale(scale, scale);
  paint(ctx, width, height, style);
  ctx.restore();

  ctx.font = "500 14px system-ui";
  legend.forEach(([swatch, label], index) => {
    const x = 30 + (index % columns) * 900 / columns;
    const y = header + sceneHeight + 34 + Math.floor(index / columns) * 28;
    ctx.fillStyle = swatch;
    ctx.fillRect(x, y - 11, 12, 12);
    ctx.fillStyle = color("ink");
    ctx.fillText(label, x + 21, y, 900 / columns - 32);
  });
  return sheet;
}
