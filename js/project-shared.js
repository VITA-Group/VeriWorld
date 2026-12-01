const taskNames = {
  Billiards: "Billiards", BoxFold: "Box folding", CurvyBilliards: "Curvy billiards",
  DropToTarget: "Drop to target", LightWar: "LightWar", MazeNavFPS: "Maze navigation",
  MovingShooter: "Moving shooter", ObjectGrounding: "Object grounding", PlaceOnBottom: "Place on bottom",
  SceneGrounding: "Scene grounding", TunnelNav3D: "Tunnel navigation"
};

export function taskLabel(task) {
  return taskNames[task] || task;
}

const conditions = {
  V: "Visual (V)", S: "Symbolic (S)", C: "Combined (C)",
  grid_V: "Grid · visual", grid_C: "Grid · combined",
  single_V: "Single view · visual", single_C: "Single view · combined",
  teleport: "Teleport", walk: "Walk",
  harness_image: "Image", harness_groundtruth: "Ground-truth state",
  harness_visiongroundtruth: "Image + ground-truth state", harness_visionposition: "Image + positions",
  harness_aimline_confirm: "Aim-line confirmation", harness_image_aimline_confirm: "Image + aim-line confirmation"
};

const mazeViews = {
  pr: "Wall distances + position log", pv: "Current view + screenshot history",
  v: "Current view", vp: "Current view + position log", vrp: "Current view + wall distances + position log"
};

export function conditionLabel(task, condition) {
  if (task === "TunnelNav3D") {
    return condition === "af" ? "Current view + move feedback · aim-and-fly" : "Current view + position log · batched 3D moves";
  }
  if (task === "MazeNavFPS") {
    const [view, action] = condition.split("_");
    return mazeViews[view] + " · " + (action === "bf" ? "batched moves" : "one move per turn");
  }
  return conditions[condition] || condition;
}

export function metricLabel(metric) {
  return metric === "mean_pocketed_fraction" ? "Mean fraction pocketed" : "Success rate";
}

export async function loadSnapshot() {
  const response = await fetch("data/frontier-snapshot.json");
  if (!response.ok) throw new Error("Could not load the frontier evaluation snapshot.");
  return response.json();
}
