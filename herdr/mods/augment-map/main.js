// Augment quest map sidebar (v0.3.0, cross-platform macOS / Linux / Windows):
// - Pure ui_state.json reader via readTextFile + watchFolder (0 idle CLI spawns)
// - "今日" daily entry (due cards + recommended quest)
// - Single-click selects quest; Enter / double-click / "开始学习" switches Single Dojo
// - Domain & goal rows expand/fold on click without spawning Coach
// - Inline confirmation when Coach is currently `working`
// - Full keyboard navigation: j/k, Enter, ←/→, a, r
// - Strictly semantic theme() colors only

import { View, div } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import {
  exec,
  home,
  nextCommand,
  readTextFile,
  run,
  terminals,
  theme,
  watchFolder,
  checking,
  window,
  notify,
} from "herdr";

const INSTALL_CMD = "uv tool install git+https://github.com/brick-pid/augment";

const STATUS_META = {
  todo: { icon: "○", label: "未开始", tone: "dim" },
  active: { icon: "●", label: "学习中", tone: "accent" },
  split: { icon: "◇", label: "已拆题", tone: "working" },
  ready: { icon: "★", label: "待合并", tone: "blocked" },
  done: { icon: "✓", label: "已通关", tone: "done" },
  parked: { icon: "◌", label: "已搁置", tone: "muted" },
};

const LEGEND_ITEMS = [
  { key: "todo", icon: "○", label: "未开始", tone: "dim" },
  { key: "active", icon: "●", label: "学习中", tone: "accent" },
  { key: "split", icon: "◇", label: "已拆题", tone: "working" },
  { key: "ready", icon: "★", label: "待合并", tone: "blocked" },
  { key: "done", icon: "✓", label: "已通关", tone: "done" },
  { key: "parked", icon: "◌", label: "已搁置", tone: "muted" },
];

const FILTERS = [
  { id: "all", label: "全部" },
  { id: "active", label: "进行中" },
  { id: "ready", label: "待合并" },
  { id: "done", label: "已通关" },
];

function isMissingCliError(msg) {
  return /not found|enoent|cannot start|no such file|program not found/i.test(String(msg ?? ""));
}

function joinPath(dir, name) {
  const sep = dir.includes("\\") ? "\\" : "/";
  return dir.replace(/[\\/]+$/, "") + sep + name;
}

function defaultDataDir() {
  const h = home();
  if (window()?.platform === "windows") {
    return joinPath(joinPath(joinPath(h, "AppData"), "Local"), "augment");
  }
  return joinPath(joinPath(joinPath(h, ".local"), "share"), "augment");
}

function batchTouchesSnapshot(paths, dir) {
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

function isCoachWorking() {
  try {
    for (const term of terminals()) {
      if (term?.state !== "live") continue;
      const role = term?.labels?.["augment.role"];
      if (role !== "coach") continue;
      if (term?.status === "working" || term?.report?.state === "working") {
        return true;
      }
    }
  } catch {}
  return false;
}

export default class AugmentMap extends View {
  init(_props, cx) {
    this.state = null;
    this.error = null;
    this.missingCli = false;
    this.loading = false;
    this.switchingId = null;
    this.pendingSwitchQuest = null;
    this.selectedId = null;
    this.lastClickId = null;
    this.lastClickAt = 0;
    this.filter = "all";
    this.collapsed = new Set();
    this.scroll = ScrollHandle.new();
    this.handle = cx.focus_handle();
    this.watchPending = null;
    this.watchedDir = null;
    this.watchGen = 0;
    this.watchFailed = false;
    this.fallbackStarted = false;
    this.lastSnapshotRaw = null;
    this.closed = false;

    try {
      const saved = JSON.parse(localStorage.getItem("augment.map.collapsed") ?? "[]");
      if (Array.isArray(saved)) this.collapsed = new Set(saved);
    } catch {}

    try {
      this.dataDir = localStorage.getItem("augment.data_dir") || null;
    } catch {
      this.dataDir = null;
    }

    if (checking()) return;

    this.bootstrap(cx);
    this.listenCommands(cx);
  }

  async close() {
    this.closed = true;
    this.watchGen += 1;
    this.watchPending?.cancel();
    this.watchPending = null;
  }

  listenCommands(cx) {
    cx.spawn(async (cx) => {
      while (!this.closed) {
        try {
          const cmd = await nextCommand();
          if (this.closed) break;
          if (cmd === "focus") {
            this.handle.focus();
            cx.notify();
          }
        } catch {
          break;
        }
      }
    });
  }

  resolveDataDir() {
    return this.dataDir || defaultDataDir();
  }

  snapshotPath() {
    return joinPath(this.resolveDataDir(), "ui_state.json");
  }

  bootstrap(cx) {
    cx.spawn(async (cx) => {
      const ok = await this.readSnapshot(cx);
      if (ok) {
        this.ensureWatch(this.resolveDataDir(), cx);
        return;
      }
      await this.initViaCliOnce(cx);
    });
  }

  syncSelectedAfterLoad(parsed) {
    const quests = parsed?.quests ?? [];
    if (!quests.length) {
      this.selectedId = null;
      return;
    }
    if (this.selectedId && quests.some((q) => q.id === this.selectedId)) return;
    this.selectedId = parsed.current_quest_id || parsed.today_recommended_quest_id || quests[0].id;
  }

  async readSnapshot(cx) {
    try {
      const raw = await readTextFile(this.snapshotPath());
      if (!raw) return false;
      if (raw === this.lastSnapshotRaw) return true;
      const parsed = JSON.parse(raw);
      this.lastSnapshotRaw = raw;
      this.state = parsed;
      this.error = null;
      this.missingCli = false;
      this.syncSelectedAfterLoad(parsed);
      if (parsed?.augment_home && parsed.augment_home !== this.dataDir) {
        this.dataDir = parsed.augment_home;
        try {
          localStorage.setItem("augment.data_dir", this.dataDir);
        } catch {}
        this.ensureWatch(this.dataDir, cx);
      }
      cx.notify();
      return true;
    } catch {
      return false;
    }
  }

  async initViaCliOnce(cx) {
    if (this.loading) return;
    this.loading = true;
    cx.notify();
    try {
      const res = await exec("augment", ["_api", "state"]);
      if (res.code === 0 && res.stdout.trim()) {
        const parsed = JSON.parse(res.stdout);
        this.state = parsed;
        this.error = null;
        this.missingCli = false;
        this.syncSelectedAfterLoad(parsed);
        if (parsed?.augment_home) {
          this.dataDir = parsed.augment_home;
          try {
            localStorage.setItem("augment.data_dir", this.dataDir);
          } catch {}
          this.ensureWatch(this.dataDir, cx);
        }
        try {
          const diskRaw = await readTextFile(this.snapshotPath());
          if (diskRaw) this.lastSnapshotRaw = diskRaw;
        } catch {}
      } else {
        const msg = (res.stderr || res.stdout || `命令退出码 ${res.code}`).trim();
        this.error = msg;
        this.missingCli = isMissingCliError(msg);
      }
    } catch (err) {
      const msg = String(err?.message ?? err);
      this.error = msg;
      this.missingCli = isMissingCliError(msg);
    } finally {
      this.loading = false;
      cx.notify();
    }
  }

  startFallbackTimer(cx) {
    if (this.fallbackStarted || this.closed) return;
    this.fallbackStarted = true;
    cx.timer.every(10000, (cx) => {
      if (this.closed || !this.watchFailed) return;
      if (window()?.visible === false) return;
      cx.spawn(async (cx) => {
        await this.readSnapshot(cx);
      });
    });
  }

  ensureWatch(dir, cx) {
    if (!dir || this.closed || this.watchedDir === dir) return;
    this.watchPending?.cancel();
    this.watchPending = null;
    this.watchedDir = dir;
    this.watchFailed = false;
    const gen = ++this.watchGen;

    cx.spawn(async (cx) => {
      while (!this.closed && this.watchGen === gen) {
        try {
          this.watchPending = watchFolder(dir);
          const changed = await this.watchPending;
          this.watchPending = null;
          if (this.closed || this.watchGen !== gen) break;
          this.watchFailed = false;
          if (batchTouchesSnapshot(changed, dir)) {
            await cx.sleep(25);
            if (!this.closed && this.watchGen === gen) {
              await this.readSnapshot(cx);
            }
          }
        } catch {
          this.watchPending = null;
          if (this.closed || this.watchGen !== gen) break;
          this.watchFailed = true;
          this.startFallbackTimer(cx);
          await cx.sleep(10000);
        }
      }
    });
  }

  manualRefresh(cx) {
    cx.spawn(async (cx) => {
      this.lastSnapshotRaw = null;
      const ok = await this.readSnapshot(cx);
      if (!ok) {
        await this.initViaCliOnce(cx);
      } else {
        this.ensureWatch(this.resolveDataDir(), cx);
      }
    });
  }

  saveCollapsed() {
    try {
      localStorage.setItem("augment.map.collapsed", JSON.stringify([...this.collapsed]));
    } catch {}
  }

  toggleCollapse(questId, cx) {
    if (this.collapsed.has(questId)) this.collapsed.delete(questId);
    else this.collapsed.add(questId);
    this.saveCollapsed();
    cx.notify();
  }

  isGroupNode(q) {
    return q && (q.kind === "goal" || q.kind === "domain");
  }

  requestStudy(quest, force, cx) {
    if (!quest || this.isGroupNode(quest)) return;
    if (this.switchingId) return;

    if (!force && isCoachWorking()) {
      this.pendingSwitchQuest = quest;
      cx.notify();
      return;
    }

    this.pendingSwitchQuest = null;
    this.switchingId = quest.id;
    this.selectedId = quest.id;
    cx.notify();

    const args = ["study", quest.id, "--json"];
    if (force) args.push("--force");

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", args);
        if (res.code !== 0) {
          let parsed = null;
          try {
            parsed = JSON.parse(res.stdout);
          } catch {}
          if (parsed?.busy && !force) {
            this.pendingSwitchQuest = quest;
          } else {
            const msg = parsed?.error || (res.stderr || res.stdout || "切换课题失败").trim();
            notify({ title: "切换课题失败", body: msg, level: "error" });
          }
        }
      } catch (err) {
        notify({ title: "切换课题失败", body: String(err?.message ?? err), level: "error" });
      } finally {
        this.switchingId = null;
        await this.readSnapshot(cx);
        cx.notify();
      }
    });
  }

  onRowClick(q, cx) {
    this.handle.focus();
    this.selectedId = q.id;
    this.pendingSwitchQuest = null;

    // Goals and capability domains never start Coach; single click expands/folds.
    if (this.isGroupNode(q)) {
      if ((q.children_total ?? 0) > 0 && this.filter === "all") {
        this.toggleCollapse(q.id, cx);
      } else {
        cx.notify();
      }
      return;
    }

    // Leaf/subquest: single click selects, double click starts study.
    const now = Date.now();
    const isDouble = this.lastClickId === q.id && now - this.lastClickAt <= 400;
    this.lastClickId = q.id;
    this.lastClickAt = now;
    if (isDouble) {
      this.lastClickId = null;
      this.requestStudy(q, false, cx);
      return;
    }
    cx.notify();
  }

  visibleQuests() {
    const quests = this.state?.quests ?? [];
    if (!quests.length) return [];

    if (this.filter !== "all") {
      return quests.filter((q) => {
        if (this.filter === "active") {
          return q.status === "active" || q.status === "split" || q.status === "ready";
        }
        if (this.filter === "ready") return q.status === "ready";
        if (this.filter === "done") return q.status === "done";
        return true;
      });
    }

    const byId = new Map(quests.map((q) => [q.id, q]));
    return quests.filter((q) => {
      let p = q.parent_id;
      while (p) {
        if (this.collapsed.has(p)) return false;
        p = byId.get(p)?.parent_id ?? null;
      }
      return true;
    });
  }

  moveSelection(delta, cx) {
    const rows = this.visibleQuests();
    if (!rows.length) return;
    let idx = rows.findIndex((q) => q.id === this.selectedId);
    if (idx < 0) idx = 0;
    else idx = Math.max(0, Math.min(rows.length - 1, idx + delta));
    this.selectedId = rows[idx].id;
    this.scroll.scroll_to_item(idx);
    cx.notify();
  }

  onKeyDown(e, cx) {
    const key = String(e.key ?? "").toLowerCase();
    if (this.pendingSwitchQuest) {
      if (key === "escape") {
        this.pendingSwitchQuest = null;
        cx.stop_propagation();
        cx.notify();
        return;
      }
      if (key === "enter") {
        const target = this.pendingSwitchQuest;
        cx.stop_propagation();
        this.requestStudy(target, true, cx);
        return;
      }
    }

    if (key === "j" || key === "down") {
      this.moveSelection(1, cx);
      cx.stop_propagation();
      return;
    }
    if (key === "k" || key === "up") {
      this.moveSelection(-1, cx);
      cx.stop_propagation();
      return;
    }
    if (key === "a") {
      run("mod.open", { name: "augment-add" });
      cx.stop_propagation();
      return;
    }
    if (key === "r") {
      run("mod.open", { name: "augment-review" });
      cx.stop_propagation();
      return;
    }

    const rows = this.visibleQuests();
    const cur = rows.find((q) => q.id === this.selectedId) ?? null;
    if (!cur) return;

    if (key === "enter") {
      if (this.isGroupNode(cur)) {
        if ((cur.children_total ?? 0) > 0 && this.filter === "all") this.toggleCollapse(cur.id, cx);
      } else {
        this.requestStudy(cur, false, cx);
      }
      cx.stop_propagation();
      return;
    }

    if (key === "left" || key === "h") {
      if (this.filter === "all" && (cur.children_total ?? 0) > 0 && !this.collapsed.has(cur.id)) {
        this.toggleCollapse(cur.id, cx);
      } else if (cur.parent_id) {
        const pIdx = rows.findIndex((q) => q.id === cur.parent_id);
        if (pIdx >= 0) {
          this.selectedId = rows[pIdx].id;
          this.scroll.scroll_to_item(pIdx);
          cx.notify();
        }
      }
      cx.stop_propagation();
      return;
    }

    if (key === "right" || key === "l") {
      if (this.filter === "all" && (cur.children_total ?? 0) > 0) {
        if (this.collapsed.has(cur.id)) {
          this.toggleCollapse(cur.id, cx);
        } else {
          const childIdx = rows.findIndex((q) => q.parent_id === cur.id);
          if (childIdx >= 0) {
            this.selectedId = rows[childIdx].id;
            this.scroll.scroll_to_item(childIdx);
            cx.notify();
          }
        }
      }
      cx.stop_propagation();
    }
  }

  toneColor(t, tone) {
    return t[tone] ?? t.muted;
  }

  renderRow(q, t, activeId) {
    const meta = STATUS_META[q.status] ?? STATUS_META.todo;
    const isSelected = q.id === this.selectedId;
    const isCurrent = q.id === activeId;
    const isSwitching = q.id === this.switchingId;
    const hasChildren = (q.children_total ?? 0) > 0;
    const isFolded = this.collapsed.has(q.id);
    const indent = this.filter === "all" ? Math.min(q.depth ?? 0, 5) * 12 : 0;
    const isGroup = this.isGroupNode(q);

    return h_flex()
      .id(`aq-${q.id}`)
      .w_full()
      .min_h(28)
      .px(8)
      .py(4)
      .gap(6)
      .items_center()
      .rounded(6)
      .cursor_pointer()
      .when(isSelected, (el) => el.bg(t.selected))
      .when(!isSelected && isCurrent, (el) => el.bg(t.raised))
      .hover((s) => s.bg(isSelected ? t.selected : t.hover))
      .on_click((_e, cx) => this.onRowClick(q, cx))
      .when(indent > 0, (el) => el.child(div().w(indent).flex_none()))
      .child(
        hasChildren && this.filter === "all"
          ? h_flex()
              .id(`aq-fold-${q.id}`)
              .w(14)
              .h(18)
              .flex_none()
              .items_center()
              .justify_center()
              .rounded(4)
              .text_size(10)
              .text_color(t.dim)
              .hover((s) => s.bg(t.raised).text_color(t.foreground))
              .on_click((_e, cx) => {
                cx.stop_propagation();
                this.toggleCollapse(q.id, cx);
              })
              .child(isFolded ? "▸" : "▾")
          : div().w(14).flex_none()
      )
      .child(
        div()
          .w(13)
          .flex_none()
          .text_size(12)
          .text_color(this.toneColor(t, meta.tone))
          .child(isSwitching ? "◌" : meta.icon)
      )
      .child(
        div()
          .flex_1()
          .min_w(0)
          .truncate()
          .text_size(isGroup ? 12.5 : 12)
          .when(isGroup || isSelected || isCurrent, (el) => el.font_semibold())
          .text_color(isSelected || isCurrent || isGroup ? t.foreground : t.muted)
          .child(q.title)
      )
      .when(Boolean(q.needs_rework), (el) =>
        el.child(
          div()
            .flex_none()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.blocked)
            .text_size(9.5)
            .font_semibold()
            .text_color(t.background)
            .child("回炉")
        )
      )
      .when(hasChildren, (el) =>
        el.child(
          div()
            .flex_none()
            .text_size(10.5)
            .text_color(q.status === "ready" ? t.blocked : t.dim)
            .child(`${q.children_done ?? q.children_passed ?? 0}/${q.children_total}`)
        )
      )
      .when((q.cards_count ?? 0) > 0 && !q.needs_rework, (el) =>
        el.child(
          div()
            .flex_none()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.surface)
            .text_size(10)
            .text_color((q.due_cards_count ?? 0) > 0 ? t.working : t.dim)
            .child((q.due_cards_count ?? 0) > 0 ? `到期${q.due_cards_count}` : `卡${q.cards_count}`)
        )
      );
  }

  render() {
    const t = theme();
    const stats = this.state?.stats ?? {
      due_cards: 0,
      total_cards: 0,
      total_quests: 0,
      ready_quests: 0,
      rework_quests: 0,
      reviews_today: 0,
    };
    const quests = this.state?.quests ?? [];
    const activeId = this.state?.current_quest_id ?? null;
    const recId = this.state?.today_recommended_quest_id ?? null;
    const recQuest = quests.find((q) => q.id === recId) ?? null;
    const selectedQuest = quests.find((q) => q.id === this.selectedId) ?? quests.find((q) => q.id === activeId) ?? null;
    const rows = this.visibleQuests();

    return v_flex()
      .id("augment-map-root")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKeyDown(e, cx))
      .size_full()
      .bg(t.chrome)
      .text_color(t.foreground)
      // Header
      .child(
        h_flex()
          .flex_none()
          .px(12)
          .pt(10)
          .pb(6)
          .gap(6)
          .items_center()
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .child(div().text_size(13.5).font_semibold().text_color(t.foreground).child("Augment 练功房"))
              .child(
                div()
                  .text_size(10.5)
                  .text_color(t.dim)
                  .child(`Coach ${this.state?.coach_agent ?? "agy"} · ${stats.total_quests} 课题`)
              )
          )
          .child(
            h_flex()
              .id("am-add-btn")
              .flex_none()
              .h(24)
              .px(8)
              .items_center()
              .rounded(6)
              .border_1()
              .border_color(t.border)
              .bg(t.surface)
              .text_size(11.5)
              .font_medium()
              .text_color(t.foreground)
              .cursor_pointer()
              .hover((s) => s.bg(t.raised).border_color(t.accent))
              .on_click(() => run("mod.open", { name: "augment-add" }))
              .child("+ 课题")
          )
          .child(
            h_flex()
              .id("am-refresh-btn")
              .flex_none()
              .w(24)
              .h(24)
              .items_center()
              .justify_center()
              .rounded(6)
              .text_size(12)
              .text_color(t.dim)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click((_e, cx) => this.manualRefresh(cx))
              .child(this.loading ? "…" : "↻")
          )
      )
      // "今日" daily entry card
      .child(
        div()
          .flex_none()
          .px(10)
          .pb(8)
          .child(
            v_flex()
              .w_full()
              .p(9)
              .gap(7)
              .rounded(8)
              .border_1()
              .border_color(stats.due_cards > 0 ? t.accent : t.border)
              .bg(t.surface)
              .child(
                h_flex()
                  .items_center()
                  .justify_between()
                  .child(div().text_size(11).font_semibold().text_color(t.dim).child("今日"))
                  .child(
                    div()
                      .text_size(10.5)
                      .text_color(t.dim)
                      .child(`已复习 ${stats.reviews_today} 次`)
                  )
              )
              .child(
                h_flex()
                  .id("am-due-row")
                  .items_center()
                  .gap(8)
                  .cursor_pointer()
                  .on_click(() => run("mod.open", { name: "augment-review" }))
                  .child(
                    div()
                      .flex_1()
                      .text_size(12)
                      .font_semibold()
                      .text_color(stats.due_cards > 0 ? t.accent : t.muted)
                      .child(stats.due_cards > 0 ? `到期卡片 ${stats.due_cards} 张` : "今日卡片已清空")
                  )
                  .child(
                    div()
                      .flex_none()
                      .px(8)
                      .py(2)
                      .rounded(5)
                      .bg(stats.due_cards > 0 ? t.solid : t.raised)
                      .text_size(11)
                      .font_medium()
                      .text_color(stats.due_cards > 0 ? t.solid_foreground : t.muted)
                      .child("复习")
                  )
              )
              .when(Boolean(recQuest) && !this.isGroupNode(recQuest), (el) =>
                el.child(
                  h_flex()
                    .id("am-today-quest")
                    .pt(5)
                    .border_t_1()
                    .border_color(t.border)
                    .items_center()
                    .gap(8)
                    .child(
                      v_flex()
                        .flex_1()
                        .min_w(0)
                        .child(
                          div()
                            .text_size(10)
                            .text_color(recQuest.status === "ready" ? t.blocked : t.dim)
                            .child(recQuest.status === "ready" ? "建议先合并" : "建议继续")
                        )
                        .child(
                          div()
                            .truncate()
                            .text_size(11.5)
                            .font_medium()
                            .text_color(t.foreground)
                            .child(recQuest.title)
                        )
                    )
                    .child(
                      div()
                        .id("am-today-go")
                        .flex_none()
                        .px(8)
                        .py(3)
                        .rounded(5)
                        .bg(t.raised)
                        .border_1()
                        .border_color(t.border)
                        .text_size(11)
                        .font_medium()
                        .text_color(t.foreground)
                        .cursor_pointer()
                        .hover((s) => s.bg(t.hover).border_color(t.accent))
                        .on_click((_e, cx) => this.requestStudy(recQuest, false, cx))
                        .child(this.switchingId === recQuest.id ? "切换中" : "开始")
                    )
                )
              )
          )
      )
      // Coach-working confirmation banner
      .when(Boolean(this.pendingSwitchQuest), (el) =>
        el.child(
          div()
            .flex_none()
            .px(10)
            .pb(8)
            .child(
              v_flex()
                .w_full()
                .p(9)
                .gap(6)
                .rounded(8)
                .border_1()
                .border_color(t.blocked)
                .bg(t.surface)
                .child(
                  div()
                    .text_size(11.5)
                    .font_semibold()
                    .text_color(t.blocked)
                    .child("Coach 正在回答，确认切换课题？")
                )
                .child(
                  div()
                    .truncate()
                    .text_size(11)
                    .text_color(t.muted)
                    .child(`目标：${this.pendingSwitchQuest.title}`)
                )
                .child(
                  h_flex()
                    .gap(6)
                    .justify_end()
                    .child(
                      div()
                        .id("am-confirm-cancel")
                        .px(8)
                        .py(3)
                        .rounded(5)
                        .bg(t.raised)
                        .text_size(11)
                        .text_color(t.foreground)
                        .cursor_pointer()
                        .on_click((_e, cx) => {
                          this.pendingSwitchQuest = null;
                          cx.notify();
                        })
                        .child("取消")
                    )
                    .child(
                      div()
                        .id("am-confirm-ok")
                        .px(8)
                        .py(3)
                        .rounded(5)
                        .bg(t.solid)
                        .text_size(11)
                        .font_medium()
                        .text_color(t.solid_foreground)
                        .cursor_pointer()
                        .on_click((_e, cx) => this.requestStudy(this.pendingSwitchQuest, true, cx))
                        .child("确认切换")
                    )
                )
            )
        )
      )
      // Filter pills
      .child(
        h_flex()
          .flex_none()
          .px(10)
          .pb(6)
          .gap(4)
          .children(
            FILTERS.map((f) => {
              const selected = this.filter === f.id;
              return h_flex()
                .id(`am-flt-${f.id}`)
                .px(7)
                .py(3)
                .rounded(5)
                .cursor_pointer()
                .when(selected, (el) => el.bg(t.raised))
                .text_size(11)
                .font_medium()
                .text_color(selected ? t.foreground : t.dim)
                .hover((s) => s.bg(t.hover).text_color(t.foreground))
                .on_click((_e, cx) => {
                  this.filter = f.id;
                  cx.notify();
                })
                .child(f.label);
            })
          )
      )
      .child(div().flex_none().h(1).w_full().bg(t.border))
      // Error / Missing CLI card
      .when(Boolean(this.error), (el) =>
        el.child(
          v_flex()
            .flex_none()
            .m(10)
            .p(10)
            .gap(6)
            .rounded(8)
            .border_1()
            .border_color(t.blocked)
            .bg(t.surface)
            .child(
              div()
                .text_size(11.5)
                .font_semibold()
                .text_color(t.blocked)
                .child(this.missingCli ? "未检测到 augment 命令" : "读取状态失败")
            )
            .child(
              div()
                .text_size(11)
                .text_color(t.foreground)
                .child(this.missingCli ? `请先安装：\n${INSTALL_CMD}` : this.error)
            )
            .child(
              h_flex()
                .justify_end()
                .child(
                  div()
                    .id("am-retry-btn")
                    .px(8)
                    .py(3)
                    .rounded(5)
                    .bg(t.raised)
                    .text_size(11)
                    .text_color(t.foreground)
                    .cursor_pointer()
                    .on_click((_e, cx) => this.manualRefresh(cx))
                    .child("重试")
                )
            )
        )
      )
      // Quest tree list
      .child(
        v_flex()
          .id("am-tree-scroll")
          .flex_1()
          .min_h(0)
          .overflow_y_scrollbar()
          .track_scroll(this.scroll)
          .px(6)
          .py(6)
          .gap(1)
          .children(
            rows.length > 0
              ? rows.map((q) => this.renderRow(q, t, activeId))
              : [
                  v_flex()
                    .p(14)
                    .gap(8)
                    .items_center()
                    .child(
                      div()
                        .text_size(12)
                        .text_color(t.dim)
                        .child(
                          checking()
                            ? "课题树"
                            : this.missingCli
                              ? ""
                              : this.filter === "all"
                                ? "还没有课题"
                                : "该筛选下暂无课题"
                        )
                    )
                    .when(!checking() && !this.missingCli, (el) =>
                      el.child(
                        div()
                          .id("am-empty-action")
                          .px(10)
                          .py(4)
                          .rounded(6)
                          .bg(t.raised)
                          .border_1()
                          .border_color(t.border)
                          .text_size(11.5)
                          .text_color(t.foreground)
                          .cursor_pointer()
                          .on_click((_e, cx) => {
                            if (this.filter !== "all") {
                              this.filter = "all";
                              cx.notify();
                            } else {
                              run("mod.open", { name: "augment-add" });
                            }
                          })
                          .child(this.filter !== "all" ? "查看全部" : "添加课题")
                      )
                    ),
                ]
          )
      )
      // Selected quest detail bar + Start Study button
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .when(Boolean(selectedQuest), (el) => {
        const meta = STATUS_META[selectedQuest.status] ?? STATUS_META.todo;
        const isGroup = this.isGroupNode(selectedQuest);
        const busy = this.switchingId === selectedQuest.id;
        return el.child(
          v_flex()
            .flex_none()
            .px(10)
            .py(8)
            .gap(6)
            .bg(t.surface)
            .child(
              h_flex()
                .items_center()
                .gap(6)
                .child(
                  div()
                    .text_size(11)
                    .font_semibold()
                    .text_color(this.toneColor(t, meta.tone))
                    .child(`${meta.icon} ${meta.label}`)
                )
                .when((selectedQuest.children_total ?? 0) > 0, (e2) =>
                  e2.child(
                    div()
                      .text_size(10.5)
                      .text_color(t.dim)
                      .child(`子题 ${selectedQuest.children_done ?? selectedQuest.children_passed ?? 0}/${selectedQuest.children_total}`)
                  )
                )
                .when(!isGroup, (e2) =>
                  e2.child(
                    div()
                      .text_size(10.5)
                      .text_color((selectedQuest.study_minutes ?? 0) >= 30 ? t.working : t.dim)
                      .child(`已学 ${selectedQuest.study_minutes ?? 0} 分钟`)
                  )
                )
            )
            .child(
              div()
                .text_size(11.5)
                .text_color(t.foreground)
                .child(selectedQuest.question)
            )
            .when(!isGroup, (e2) =>
              e2.child(
                h_flex()
                  .items_center()
                  .justify_between()
                  .pt(2)
                  .child(
                    div()
                      .text_size(10.5)
                      .text_color(selectedQuest.needs_rework ? t.blocked : t.dim)
                      .child(selectedQuest.needs_rework ? "有卡片连续重来，建议回炉" : "回车或双击开始")
                  )
                  .child(
                    div()
                      .id("am-start-study")
                      .px(10)
                      .py(4)
                      .rounded(6)
                      .bg(t.solid)
                      .text_size(11.5)
                      .font_medium()
                      .text_color(t.solid_foreground)
                      .when(busy, (b) => b.opacity(0.6))
                      .when(!busy, (b) =>
                        b
                          .cursor_pointer()
                          .hover((s) => s.opacity(0.88))
                          .on_click((_e, cx) => this.requestStudy(selectedQuest, false, cx))
                      )
                      .child(busy ? "切换中…" : selectedQuest.status === "ready" ? "开始合并" : "开始学习")
                  )
              )
            )
        );
      })
      // Legend + layout switch footer
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .child(
        v_flex()
          .flex_none()
          .px(10)
          .py(6)
          .gap(4)
          .bg(t.chrome)
          .child(
            h_flex()
              .gap(7)
              .flex_wrap()
              .children(
                LEGEND_ITEMS.map((item) =>
                  h_flex()
                    .gap(2)
                    .items_center()
                    .child(div().text_size(9.5).text_color(this.toneColor(t, item.tone)).child(item.icon))
                    .child(div().text_size(9.5).text_color(t.dim).child(item.label))
                )
              )
          )
          .child(
            h_flex()
              .items_center()
              .justify_between()
              .text_size(10)
              .text_color(t.dim)
              .child("j/k 移动 · ↵ 学习 · a 加题 · r 复习")
              .child(
                div()
                  .id("am-back-main")
                  .px(5)
                  .py(1)
                  .rounded(4)
                  .cursor_pointer()
                  .hover((s) => s.bg(t.hover).text_color(t.foreground))
                  .on_click(() => run("layout.switch", { name: "main" }))
                  .child("回默认视图")
              )
          )
      );
  }
}
