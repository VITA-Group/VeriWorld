import { taskLabel, conditionLabel, metricLabel, loadSnapshot } from "./project-shared.js";

const taskSelect = document.getElementById("task");
const conditionSelect = document.getElementById("condition");
const coverageToggle = document.getElementById("coverage");
const tableList = document.getElementById("results-tables");
const countText = document.getElementById("count");

const exclusionLabels = {
  pending: "pending",
  infrastructure_invalid: "infrastructure fault",
  provider_output_limit_unscored: "output limit",
  provider_refusal_unscored: "provider refusal",
  provider_content_filter_unscored: "content filter",
  deadline_unscored: "deadline exclusion",
  recovered_awaiting_validation: "awaiting validation",
};

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function groupBy(items, key) {
  const groups = new Map();
  for (const item of items) {
    if (!groups.has(item[key])) groups.set(item[key], []);
    groups.get(item[key]).push(item);
  }
  return groups;
}

function conditionGroups(rows) {
  const groups = groupBy(rows, "condition");
  const order = ["V", "S", "C"];
  if ([...groups.keys()].every(key => order.includes(key))) {
    return new Map(order.filter(key => groups.has(key)).map(key => [key, groups.get(key)]));
  }
  return groups;
}

function scoreCell(row, model) {
  const cell = element("td", "results-cell");
  const label = element("span", "results-mobile-model", model.label);
  label.setAttribute("aria-hidden", "true");
  cell.append(label, element("strong", "results-value", row.display ?? "—"));
  if (row.n === 0) cell.classList.add("results-empty");
  cell.append(element("span", "results-sample", `n = ${row.n}`));

  const details = element("div", "results-cell-coverage");
  details.append(element("span", "", `${row.n} of ${row.planned} planned`));
  details.append(element("span", "", `${row.passed} passed · ${row.failed} failed`));
  for (const [reason, count] of Object.entries(row.excluded)) {
    details.append(element("span", "", `${count} ${exclusionLabels[reason] ?? reason}`));
  }
  cell.append(details);
  return cell;
}

function taskTable(task, rows, snapshot) {
  const section = element("section", "results-task");
  const conditions = conditionGroups(rows);
  const heading = element("h2", "", taskLabel(task));
  heading.id = `task-${task}`;
  section.setAttribute("aria-labelledby", heading.id);
  const sourceModes = new Set(rows.map(row => row.source_mode).filter(Boolean));
  const sources = [...sourceModes].map(mode => snapshot.method.source_modes[mode] ?? mode);
  const meta = element("p", "results-metric");
  meta.append(element("span", "", metricLabel(rows[0].metric)));
  for (const source of sources) meta.append(element("span", "", source));
  const header = element("div", "results-task-title");
  header.append(heading, meta);
  section.append(header);

  const table = element("table", "results-table");
  table.setAttribute("aria-labelledby", heading.id);
  const head = table.createTHead().insertRow();
  for (const name of ["Input condition", ...snapshot.models.map(model => model.label)]) {
    const th = element("th", "", name);
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  for (const [condition, cellRows] of conditions) {
    const tr = body.insertRow();
    const th = element("th", "results-condition");
    th.scope = "row";
    const link = element("a", "", conditionLabel(task, condition));
    const url = new URL("results.html", document.baseURI);
    url.searchParams.set("task", task);
    url.searchParams.set("condition", condition);
    link.href = url;
    th.append(link);
    if (task === "PlaceOnBottom" && condition === "V") {
      th.append(element("small", "results-condition-note", snapshot.method.place_on_bottom_V));
    }
    tr.append(th);
    const byModel = new Map(cellRows.map(row => [row.model, row]));
    for (const model of snapshot.models) tr.append(scoreCell(byModel.get(model.id), model));
  }
  section.append(table);
  return section;
}

function showVersionList(models) {
  const versions = element("dl", "results-version-list");
  for (const model of models) {
    const entry = element("div", "");
    entry.append(element("dt", "", model.label));
    const description = element("dd", "");
    description.append(element("code", "", model.id));
    entry.append(description);
    versions.append(entry);
  }
  document.getElementById("version-list").replaceChildren(versions);
}

function start(snapshot) {
  const tasks = groupBy(snapshot.rows, "task");
  // Keep the homepage's complete placement panel first in the full view.
  const order = [...tasks.keys()].sort((a, b) => {
    const featured = Number(b === "PlaceOnBottom") - Number(a === "PlaceOnBottom");
    return featured || taskLabel(a).localeCompare(taskLabel(b), "en");
  });
  for (const task of order) taskSelect.add(new Option(taskLabel(task), task));
  taskSelect.disabled = false;
  coverageToggle.disabled = false;
  showVersionList(snapshot.models);

  function syncConditions(requested = "") {
    const rows = tasks.get(taskSelect.value);
    conditionSelect.replaceChildren(new Option("All conditions", ""));
    conditionSelect.disabled = !rows;
    if (!rows) return;
    const conditions = conditionGroups(rows);
    for (const condition of conditions.keys()) {
      conditionSelect.add(new Option(conditionLabel(taskSelect.value, condition), condition));
    }
    if (conditions.has(requested)) conditionSelect.value = requested;
  }

  function render() {
    const fragment = document.createDocumentFragment();
    let conditions = 0;
    let scored = 0;
    let total = 0;
    for (const task of taskSelect.value ? [taskSelect.value] : order) {
      const rows = tasks.get(task).filter(row => !conditionSelect.value || row.condition === conditionSelect.value);
      fragment.append(taskTable(task, rows, snapshot));
      conditions += new Set(rows.map(row => row.condition)).size;
      total += rows.length;
      scored += rows.filter(row => row.n > 0).length;
    }
    tableList.replaceChildren(fragment);
    countText.textContent = `${conditions} ${conditions === 1 ? "condition" : "conditions"} · ${scored} of ${total} scores available`;
  }

  function syncUrl(mode) {
    const url = new URL(location.href);
    for (const [name, select] of [["task", taskSelect], ["condition", conditionSelect]]) {
      if (select.value) url.searchParams.set(name, select.value);
      else url.searchParams.delete(name);
    }
    if (url.href !== location.href) history[mode](null, "", url);
  }

  function readUrl() {
    const params = new URLSearchParams(location.search);
    taskSelect.value = tasks.has(params.get("task")) ? params.get("task") : "";
    syncConditions(params.get("condition"));
    syncUrl("replaceState");
    render();
  }
  taskSelect.addEventListener("change", () => {
    syncConditions();
    syncUrl("pushState");
    render();
  });
  conditionSelect.addEventListener("change", () => {
    syncUrl("pushState");
    render();
  });
  function setCoverage() {
    tableList.classList.toggle("results-expanded", coverageToggle.checked);
  }
  coverageToggle.addEventListener("change", setCoverage);
  document.getElementById("filters").addEventListener("submit", event => event.preventDefault());
  window.addEventListener("popstate", readUrl);
  setCoverage();
  readUrl();
  if (location.hash) {
    // Loading the tables moves the notes far below their initial position.
    document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }
}

loadSnapshot().then(start).catch(() => {
  countText.textContent = "The evaluation table could not load. Reload the page or download the JSON snapshot.";
});
