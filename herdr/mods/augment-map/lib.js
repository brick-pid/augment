// Pure helpers and unified status metadata for augment-map (macOS and Windows).

export const INSTALL_CMD = "uv tool install git+https://github.com/brick-pid/augment";

export const STATUS_LIST = [
  { key: "todo", icon: "○", label: "未开始", tone: "dim" },
  { key: "active", icon: "●", label: "学习中", tone: "accent" },
  { key: "split", icon: "◇", label: "已拆题", tone: "working" },
  { key: "ready", icon: "★", label: "待合并", tone: "blocked" },
  { key: "done", icon: "✓", label: "已通关", tone: "done" },
  { key: "parked", icon: "◌", label: "已搁置", tone: "muted" },
];

const STATUS_BY_KEY = Object.fromEntries(STATUS_LIST.map((item) => [item.key, item]));

export function statusMeta(status) {
  return STATUS_BY_KEY[status] ?? STATUS_BY_KEY.todo;
}

export const FILTERS = [
  { id: "all", label: "全部" },
  { id: "active", label: "进行中" },
  { id: "ready", label: "待合并" },
  { id: "done", label: "已通关" },
];

export function isMissingCliError(msg) {
  return /not found|enoent|cannot start|no such file|program not found/i.test(String(msg ?? ""));
}

export function joinPath(dir, name) {
  const sep = dir.includes("\\") ? "\\" : "/";
  return dir.replace(/[\\/]+$/, "") + sep + name;
}

export function defaultDataDir(homeDir, platform) {
  if (platform === "windows") {
    return joinPath(joinPath(joinPath(homeDir, "AppData"), "Local"), "augment");
  }
  return joinPath(joinPath(joinPath(homeDir, ".local"), "share"), "augment");
}

export function batchTouchesSnapshot(paths, dir) {
  if (!Array.isArray(paths) || paths.length === 0) return false;
  const normDir = dir.replace(/[\\/]+$/, "").toLowerCase();
  for (const raw of paths) {
    const p = String(raw ?? "").replace(/[\\/]+$/, "").toLowerCase();
    if (p === normDir) return true;
    if (p.endsWith("/ui_state.json") || p.endsWith("\\ui_state.json") || p === "ui_state.json") {
      return true;
    }
  }
  return false;
}

export function isGroupNode(q) {
  return Boolean(q && (q.kind === "goal" || q.kind === "domain"));
}

export function visibleQuests(quests, filter, collapsed) {
  if (!Array.isArray(quests) || !quests.length) return [];
  if (filter !== "all") {
    return quests.filter((q) => {
      if (filter === "active") return q.status === "active" || q.status === "split" || q.status === "ready";
      if (filter === "ready") return q.status === "ready";
      if (filter === "done") return q.status === "done";
      return true;
    });
  }
  const byId = new Map(quests.map((q) => [q.id, q]));
  return quests.filter((q) => {
    let p = q.parent_id;
    while (p) {
      if (collapsed.has(p)) return false;
      p = byId.get(p)?.parent_id ?? null;
    }
    return true;
  });
}

export function isCoachWorking(terminalList) {
  if (!Array.isArray(terminalList)) return false;
  for (const term of terminalList) {
    if (term?.state !== "live") continue;
    if (term?.labels?.["augment.role"] !== "coach") continue;
    if (term?.status === "working" || term?.report?.state === "working") return true;
  }
  return false;
}

export function toneColor(t, tone) {
  return t[tone] ?? t.muted;
}

export function pickSelectedId(parsed, currentSelected) {
  const quests = parsed?.quests ?? [];
  if (!quests.length) return null;
  if (currentSelected && quests.some((q) => q.id === currentSelected)) return currentSelected;
  return parsed.current_quest_id || parsed.today_recommended_quest_id || quests[0].id;
}

export function readStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw == null ? fallback : raw;
  } catch {
    return fallback;
  }
}

export function writeStorage(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {}
}

export function readStorageJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

export function tryParseJson(text) {
  try {
    return text ? JSON.parse(text) : null;
  } catch {
    return null;
  }
}

export function unfoldAncestors(quests, activeId, collapsed) {
  if (!activeId || !Array.isArray(quests)) return false;
  const byId = new Map(quests.map((q) => [q.id, q]));
  let cur = byId.get(activeId);
  let changed = false;
  while (cur?.parent_id) {
    if (collapsed.delete(cur.parent_id)) changed = true;
    cur = byId.get(cur.parent_id);
  }
  return changed;
}
