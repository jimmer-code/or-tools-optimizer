import { $, icon, escape } from "./ui.js";
import { presets } from "./presets.js";
import { packingView } from "./packing.js";
import { orderView, rosterView, routeView } from "./charts.js";
import { snapshot, differences, planCSV } from "./plans.js";

const views = { bin_packing_3d: packingView, po_split: orderView, shift_roster: rosterView, vrp: routeView };
const editor = $("#request");
const solve = $("#solve");
const workspace = $(".workspace");
const dialog = $("dialog");
const autoSolve = document.documentElement.dataset.autoSolve === "true";
const drafts = new Map();
const baselines = new Map();
let current, result, view, controller, metrics;
let examples = {};
let snippetType = "cURL";

for (const element of document.querySelectorAll("[data-icon]")) {
  element.replaceWith(document.createRange().createContextualFragment(icon(element.dataset.icon)));
}

function setTheme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  $('meta[name="theme-color"]').content = dark ? "#171b23" : "#ffffff";
  $("#theme").setAttribute("aria-pressed", dark);
  $("#theme").innerHTML = icon(dark ? "sun" : "moon");
  view?.draw?.();
}

$("#theme").onclick = () => {
  const dark = !document.documentElement.classList.contains("dark");
  setTheme(dark);
  try { localStorage.setItem("optimizer-theme", dark ? "dark" : "light"); } catch { /* private browsing */ }
};
try { setTheme(localStorage.getItem("optimizer-theme") === "dark"); } catch { setTheme(false); }

function highlight() {
  const token = /"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null/g;
  $("#highlight").innerHTML = editor.value.split("\n").map(line => {
    let html = "", start = 0;
    for (const { 0: text, index } of line.matchAll(token)) {
      const end = index + text.length;
      const type = text.startsWith('"') ? (line.slice(end).trimStart().startsWith(":") ? "key" : "string") : "literal";
      html += escape(line.slice(start, index)) + `<span class="${type}">${escape(text)}</span>`;
      start = end;
    }
    return `<span class="line">${html}${escape(line.slice(start))}</span>`;
  }).join("\n");
  syncScroll();
}
function syncScroll() {
  $("#highlight").scrollTo(editor.scrollLeft, editor.scrollTop);
}
editor.onscroll = syncScroll;

function showError(message = "") {
  $("#error").textContent = message;
  $("#error").hidden = !message;
  if (message) expand(true);
}

function compare() {
  const baseline = baselines.get(current);
  const comparing = baseline && metrics && baseline !== metrics;
  $("#comparison").hidden = !baseline && !metrics;
  $("#baseline-label").textContent = comparing ? "Change vs baseline" : "Baseline pinned";
  $("#baseline-label").hidden = !baseline;
  $("#baseline").innerHTML = baseline ? icon("close") + "Clear" : icon("pin") + "Pin baseline";
  $("#baseline").setAttribute("aria-label", baseline ? "Clear baseline" : "Pin baseline");
  $("#changes").innerHTML = comparing ? differences(baseline, metrics).map(({ label, text, improvement }) => {
    const tone = improvement > 0 ? "success" : improvement < 0 ? "fail" : "";
    return `<div>${label}<strong class="${tone}">${text}</strong></div>`;
  }).join("") : "";
}

$("#baseline").onclick = () => {
  if (baselines.has(current)) baselines.delete(current);
  else baselines.set(current, metrics);
  compare();
};

function download(name, blob) {
  $("#export-error").hidden = !!blob;
  if (!blob) {
    $("#export-error").textContent = "PNG export failed. Try again.";
    return;
  }
  const link = document.createElement("a");
  link.download = name;
  link.href = URL.createObjectURL(blob);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

function enableExports(input, data) {
  $("#csv").disabled = false;
  $("#csv").onclick = () => {
    const { name, text } = planCSV(current, data, input);
    download(name, new Blob([text], { type: "text/csv;charset=utf-8" }));
  };
  if (!view?.blueprint) return;
  const name = current === "vrp" ? "vrp-routes.png" : "packing-plan.png";
  $(".workspace .bar").insertAdjacentHTML("beforeend",
    `<button id="png" class="outlined" aria-label="Download blueprint PNG">${icon("download")}PNG</button>`);
  $("#png").onclick = () => view.blueprint().toBlob(blob => download(name, blob));
}

function clear(message) {
  controller?.abort();
  controller = null;
  view?.destroy?.();
  view = result = metrics = null;
  compare();
  $("#csv").disabled = true;
  $("#csv").onclick = null;
  $("#export-error").hidden = true;
  $("#summary").replaceChildren();
  $(".status").replaceChildren();
  $("#raw").disabled = true;
  solve.disabled = false;
  $("#solve span").textContent = "Run solver";
  workspace.innerHTML = `<p class="notice">${escape(message)}</p>`;
  showError();
}

editor.oninput = () => {
  highlight();
  clear("Run the solver to update the view.");
};

function expand(open) {
  $(".config").classList.toggle("expanded", open);
  $("#edit").setAttribute("aria-expanded", open);
  $("#edit").textContent = open ? "Close editor" : "Edit JSON";
}
$("#edit").onclick = () => expand(!$(".config").classList.contains("expanded"));

function preset() {
  return $("#preset").value === "example" ? examples[current] : presets[current][1];
}

function selectSolver(name, reset = false) {
  if (!reset && current) drafts.set(current, [editor.value, $("#preset").value]);
  current = name;
  for (const button of document.querySelectorAll("[data-solver]")) {
    button.setAttribute("aria-pressed", button.dataset.solver === name);
  }
  const selected = reset ? $("#preset").value : drafts.get(name)?.[1];
  $("#preset").replaceChildren(new Option(presets[name][0], "preset"));
  if (examples[name]) $("#preset").add(new Option("API quickstart", "example"));
  $("#preset").value = selected || "preset";
  editor.value = (!reset ? drafts.get(name)?.[0] : null) ?? JSON.stringify(preset(), null, 2);
  editor.scrollTo(0, 0);
  highlight();
  clear("Run the solver to view this scenario. Each run uses one solve event.");
  if (autoSolve) run();
}

for (const button of document.querySelectorAll("[data-solver]")) {
  button.onclick = () => {
    if (current !== button.dataset.solver) selectSolver(button.dataset.solver);
  };
}
$("#preset").onchange = $("#reset").onclick = () => selectSolver(current, true);

function readInput() {
  try {
    const value = JSON.parse(editor.value);
    if (!value || Array.isArray(value) || typeof value !== "object") throw Error("Enter a JSON object.");
    showError();
    return value;
  } catch (error) {
    showError(error.message);
  }
}
$("#format").onclick = () => {
  const input = readInput();
  if (input) {
    editor.value = JSON.stringify(input, null, 2);
    highlight();
  }
};

function certificates(verification, input) {
  const labels = {
    no_overlap: "Zero overlap", support: "Full support", bounds: "In bounds", weight: "Weight limit",
    fragile: "Fragile clearance", upright_only: "Upright", moq: "MOQ", max_qty: "Order limits",
    customs_cap: "Cap & duty flags", rest: `${input.min_rest_hours ?? 11} h rest`, skills: "Skills",
    coverage: "Coverage", capacity: "Capacity", time_windows: "Time windows", distance: "Distance",
    routes: "Depot returns", dropped: "Stop accounting", availability: "Availability",
  };
  const checks = Object.entries(verification.checks);
  const rows = checks.filter(([key, pass]) => labels[key] || !pass).map(([key, pass]) =>
    `<span class="${pass ? "success" : "fail"}">${icon(pass ? "check" : "close")}${escape(labels[key] ?? key)}</span>`);
  return `<section class="certificate">
    <h3>${icon("shield")}Verification <span class="${verification.passed ? "success" : "fail"}">
    ${verification.passed ? `${checks.length} passed` : "Failed"}</span></h3>
    <div class="checks">${rows.join("")}</div>
    ${verification.violations.map(text => `<p class="fail">${escape(text)}</p>`).join("")}
    </section>`;
}

function endpoint() {
  return "/v1/solve/" + current.replaceAll("_", "-");
}

async function run() {
  clear("Solving…");
  const input = readInput();
  if (!input) {
    $(".notice").textContent = "Correct the request JSON to run the solver.";
    return;
  }
  const request = new AbortController();
  controller = request;
  solve.disabled = true;
  $("#solve span").textContent = "Solving…";
  try {
    const response = await fetch(endpoint(), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input), signal: request.signal,
    });
    const data = await response.json();
    if (request.signal.aborted) return;
    if (!response.ok) {
      const issue = data.details?.[0];
      throw Error(issue ? `${issue.loc.join(".")} ${issue.msg}` : (data.message || response.statusText));
    }
    result = data;
    $("#raw").disabled = false;
    const feasible = ["OPTIMAL", "FEASIBLE"].includes(data.status);
    $(".status").innerHTML = `<strong class="${feasible ? "success" : "fail"}">${data.status}</strong>
      <span>${icon("clock")}${data.solve_time_ms} ms</span>`;
    $("#summary").innerHTML = `<div id="details"></div>${certificates(data.verification, input)}`;
    if (data.message) $("#details").innerHTML = `<p class="warning">${escape(data.message)}</p>`;
    if (feasible || data.selected_containers?.length) {
      workspace.replaceChildren();
      view = views[current](workspace, $("#details"), input, data);
      if (feasible) {
        metrics = snapshot(current, data);
        compare();
        enableExports(input, data);
      }
    } else {
      workspace.innerHTML = `<div class="notice">${escape(data.message || data.status)}
        ${(data.unmet_requirements || []).map(item => `<p>${escape(item)}</p>`).join("")}</div>`;
    }
    expand(false);
    $("aside").scrollTop = 0;
  } catch (error) {
    if (request.signal.aborted) return;
    clear("Check the input and run again.");
    showError(error.message);
  } finally {
    if (controller === request) {
      solve.disabled = false;
      $("#solve span").textContent = "Run solver";
    }
  }
}
solve.onclick = run;
$("kbd").textContent = /Mac/.test(navigator.platform) ? "⌘ ↵" : "Ctrl ↵";
document.addEventListener("keydown", event => {
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter" && !dialog.open) {
    event.preventDefault();
    solve.click();
  }
});

function snippet(type) {
  const raw = type === "result";
  const input = raw ? null : readInput();
  if (!raw && !input) return;
  $("#dialog-title").textContent = raw ? "Solver response" : "API examples";
  $("#formats").hidden = raw;
  if (!raw) snippetType = type;
  for (const button of document.querySelectorAll("#formats button")) {
    button.setAttribute("aria-pressed", button.textContent === type);
  }
  const call = { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "optimize_" + current, arguments: input } };
  const payload = JSON.stringify(input, null, 2).replaceAll("'", "'\"'\"'");
  $("#snippet").textContent = type === "cURL"
    ? `curl '${location.origin}${endpoint()}' -H 'Content-Type: application/json' --data-binary '${payload}'`
    : JSON.stringify(raw ? result : call, null, 2);
  $("#copy span").textContent = "Copy";
  dialog.showModal();
  $("#snippet").scrollTo(0, 0);
}
$("#examples").onclick = () => snippet(snippetType);
$("#raw").onclick = () => snippet("result");
$("#close").onclick = () => dialog.close();
for (const button of document.querySelectorAll("#formats button")) {
  button.onclick = () => snippet(button.textContent);
}
$("#copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("#snippet").textContent);
    $("#copy span").textContent = "Copied";
  } catch {
    window.getSelection().selectAllChildren($("#snippet"));
    $("#copy span").textContent = "Selected for manual copy";
  }
};

selectSolver("bin_packing_3d");
fetch("/").then(response => response.json()).then(data => {
  examples = data.quickstart_examples ?? {};
  if (examples[current]) $("#preset").add(new Option("API quickstart", "example"));
}).catch(() => { /* The bundled scenarios remain usable offline from the catalog. */ });
