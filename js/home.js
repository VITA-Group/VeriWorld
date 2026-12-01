import { conditionLabel, loadSnapshot, metricLabel, taskLabel } from "./project-shared.js";

const byId = id => document.getElementById(id);
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const heroVideo = byId("hero-video");
const playToggle = byId("play-toggle");
const demoDialog = byId("demo-dialog");
const demoVideo = byId("demo-video");
let allowHeroPlayback = !reducedMotion.matches;
let heroVisible = true;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function syncHeroPlayback() {
  if (allowHeroPlayback && heroVisible && !document.hidden && !demoDialog.open) {
    heroVideo.play().catch(() => {});
  } else {
    heroVideo.pause();
  }
}

function showPlaybackState() {
  const playing = !heroVideo.paused;
  playToggle.classList.toggle("playing", playing);
  playToggle.setAttribute("aria-label", playing ? "Pause featured demo" : "Play featured demo");
}
for (const eventName of ["play", "pause", "emptied"]) {
  heroVideo.addEventListener(eventName, showPlaybackState);
}
playToggle.addEventListener("click", () => {
  allowHeroPlayback = heroVideo.paused;
  syncHeroPlayback();
});
reducedMotion.addEventListener("change", () => {
  allowHeroPlayback = !reducedMotion.matches;
  syncHeroPlayback();
});
new IntersectionObserver(([entry]) => {
  heroVisible = entry.isIntersecting;
  syncHeroPlayback();
}).observe(heroVideo);
document.addEventListener("visibilitychange", syncHeroPlayback);

function startComparison(snapshot) {
  const taskSelect = byId("task-select");
  const conditionSelect = byId("condition-select");
  const taskNames = [...new Set(snapshot.rows.map(row => row.task))];
  taskNames.sort((a, b) => taskLabel(a).localeCompare(taskLabel(b), "en"));
  taskSelect.replaceChildren(...taskNames.map(name => new Option(taskLabel(name), name)));
  taskSelect.value = "PlaceOnBottom";

  function render() {
    const task = taskSelect.value;
    const condition = conditionSelect.value;
    const rows = snapshot.rows.filter(row => row.task === task && row.condition === condition);
    const cards = snapshot.models.map(model => {
      const row = rows.find(item => item.model === model.id);
      const card = element("div", "model-card");
      const name = element("h3", "model-name", model.label);
      name.title = model.id;
      const value = element("div", "metric-value");
      const score = element("strong", "", row.display ?? "—");
      if (row.score === null) score.setAttribute("aria-label", "No scored cases");
      value.append(score, element("small", "", "n = " + row.n));
      const bar = element("div", "spark-bar");
      bar.setAttribute("aria-hidden", "true");
      const fill = element("i");
      fill.style.setProperty("--score-width", (row.score ?? 0) * 100 + "%");
      bar.append(fill);
      card.append(name, value, bar);
      return card;
    });
    byId("score-cards").replaceChildren(...cards);
    const metric = metricLabel(rows[0].metric);
    byId("metric-name").textContent = metric;
    const notes = [];
    if (task === "PlaceOnBottom" && condition === "V") notes.push(snapshot.method.place_on_bottom_V);
    if (task === "TunnelNav3D") notes.push("One independent tunnel geometry per model and condition.");
    if (task === "DropToTarget") notes.push("These runs use a local fixture-alignment patch.");
    notes.push(metric + " over n valid independent cases per model.");
    byId("condition-note").textContent = notes.join(" ");
    const params = new URLSearchParams({task, condition});
    byId("selected-detail").href = "results.html?" + params;
  }

  function updateConditions() {
    const task = taskSelect.value;
    const conditions = [...new Set(snapshot.rows.filter(row => row.task === task).map(row => row.condition))];
    conditionSelect.replaceChildren(...conditions.map(id => new Option(conditionLabel(task, id), id)));
    const preferred = ["V", "harness_image", "grid_V", "walk", "v_bf", "af"].find(key => conditions.includes(key));
    conditionSelect.value = preferred ?? conditions[0];
    render();
  }
  taskSelect.addEventListener("change", updateConditions);
  conditionSelect.addEventListener("change", render);
  updateConditions();
}

function openDemo(task, recordedOn, startWithReplay = false) {
  byId("demo-title").textContent = taskLabel(task.name);
  byId("demo-family").textContent = task.family;
  byId("demo-result-link").href = "results.html?" + new URLSearchParams({task:task.name});
  byId("demo-sources").hidden = !task.modelReplay;

  function showRecording(useReplay) {
    const recording = useReplay ? task.modelReplay : task;
    byId("demo-scripted").setAttribute("aria-pressed", String(!useReplay));
    byId("demo-model").setAttribute("aria-pressed", String(useReplay));
    byId("demo-caption").textContent = recording.caption;
    const credit = useReplay ? [recording.model, recording.recordedOn, "Round " + recording.round] : ["Scripted recording", recordedOn];
    byId("demo-meta").textContent = [...credit.filter(Boolean), "Seed " + recording.seed].join(" · ");
    demoVideo.poster = recording.poster;
    demoVideo.src = recording.video;
    demoVideo.setAttribute("aria-label", recording.alt);
    demoVideo.play().catch(() => {});
  }
  byId("demo-scripted").onclick = () => showRecording(false);
  byId("demo-model").onclick = () => showRecording(true);
  demoDialog.showModal();
  heroVideo.pause();
  showRecording(startWithReplay);
}

demoDialog.addEventListener("close", () => {
  demoVideo.pause();
  demoVideo.removeAttribute("src");
  demoVideo.load();
  syncHeroPlayback();
});
byId("close-dialog").addEventListener("click", () => demoDialog.close());
demoDialog.addEventListener("click", event => {
  const box = demoDialog.getBoundingClientRect();
  if (event.target === demoDialog && (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)) demoDialog.close();
});

function buildFilmstrip(tasks, recordedOn) {
  const strip = byId("filmstrip");
  let active = 0;
  const replay = byId("hero-replay");
  replay.hidden = !tasks[active].modelReplay;
  replay.addEventListener("click", () => openDemo(tasks[active], recordedOn, true));

  function selectTask(index) {
    const task = tasks[index];
    active = index;
    replay.hidden = !task.modelReplay;
    for (const [i, tab] of Array.from(strip.children).entries()) {
      tab.setAttribute("aria-pressed", String(i === index));
    }
    heroVideo.poster = task.poster;
    heroVideo.src = task.video;
    heroVideo.setAttribute("aria-label", task.alt);
    byId("hero-name").textContent = taskLabel(task.name);
    byId("hero-family").textContent = task.family;
    byId("clip-index").textContent = (index + 1) + " / " + tasks.length;
    syncHeroPlayback();
  }

  for (const [index, task] of tasks.entries()) {
    const button = element("button", "clip-tab");
    button.type = "button";
    const label = taskLabel(task.name);
    button.setAttribute("aria-pressed", String(index === active));
    button.setAttribute("aria-label", "Show " + label + " demo");
    const thumbnail = element("img");
    thumbnail.src = task.poster;
    thumbnail.alt = "";
    button.append(thumbnail, element("span", "", label));
    button.addEventListener("click", () => {
      if (index !== active) selectTask(index);
    });
    strip.append(button);
  }
  heroVideo.addEventListener("ended", () => {
    if (allowHeroPlayback) selectTask((active + 1) % tasks.length);
  });
}

function buildGallery(manifest) {
  const families = ["All tasks", "Interactive control", "Trial-and-error prediction", "Photoreal grounding", "Computational physics"];
  const controls = byId("families");
  const grid = byId("gallery-grid");
  for (const task of manifest.tasks) {
    const button = element("button", "task-card");
    button.type = "button";
    button.dataset.family = task.family;
    button.setAttribute("aria-label", "Watch " + taskLabel(task.name) + " demo");
    const thumbnail = element("span", "thumb");
    const image = element("img");
    image.src = task.poster;
    image.alt = task.alt;
    image.width = task.width;
    image.height = task.height;
    image.loading = "lazy";
    const icon = element("span", "card-play");
    icon.setAttribute("aria-hidden", "true");
    icon.append(element("span", "play-icon"));
    thumbnail.append(image, icon);
    button.append(thumbnail, element("strong", "", taskLabel(task.name)), element("small", "", task.family));
    button.addEventListener("click", () => openDemo(task, manifest.recordedOn));
    grid.append(button);
  }
  for (const family of families) {
    const button = element("button", "", family);
    button.type = "button";
    button.setAttribute("aria-pressed", String(family === families[0]));
    button.addEventListener("click", () => {
      for (const item of controls.children) item.setAttribute("aria-pressed", String(item === button));
      let count = 0;
      for (const card of grid.children) {
        card.hidden = family !== families[0] && family !== card.dataset.family;
        if (!card.hidden) count++;
      }
      byId("gallery-count").textContent = count + " tasks";
    });
    controls.append(button);
  }
}

async function startMedia() {
  const response = await fetch("assets/task-media/manifest.json");
  if (!response.ok) throw new Error("Missing media manifest");
  const manifest = await response.json();
  buildFilmstrip(manifest.tasks, manifest.recordedOn);
  buildGallery(manifest);
}

byId("copy-citation").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(byId("bibtex").textContent);
    byId("copy-status").textContent = "Copied.";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(byId("bibtex"));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    byId("copy-status").textContent = "Citation selected. Use your device’s copy command.";
  }
});

loadSnapshot().then(startComparison).catch(() => {
  byId("score-cards").replaceChildren(element("p", "", "The evaluation snapshot could not load. Reload to try again."));
});
startMedia().catch(() => {
  byId("gallery-grid").replaceChildren(element("p", "", "The recordings could not load. Reload to try again."));
});
