// Augment quest map sidebar (cross-platform: macOS, Linux, Windows):
// renders the quest tree & due cards counter, watches Augment's resolved data directory,
// and invokes the `augment` CLI on clicks.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import { exec, run, theme, watchFolder, checking, window, notify } from "herdr";

const INSTALL_CMD = "uv tool install git+https://github.com/brick-pid/augment";

const STATUS_META = {
  todo: { icon: "○", label: "待开始", tone: "dim" },
  in_progress: { icon: "●", label: "学习中", tone: "accent" },
  decomposed: { icon: "◇", label: "已拆题", tone: "working" },
  ready_to_merge: { icon: "★", label: "待合并", tone: "blocked" },
  passed: { icon: "✓", label: "已通关", tone: "done" },
  mastered: { icon: "✦", label: "已沉淀", tone: "done" },
};

const FILTERS = [
  { id: "all", label: "全部" },
  { id: "active", label: "进行中" },
  { id: "merge", label: "待合并" },
  { id: "done", label: "已通关" },
];

function isMissingCliError(msg) {
  return /not found|enoent|cannot start|no such file|program not found/i.test(String(msg ?? ""));
}

export default class AugmentMap extends View {
  init(_props, cx) {
    this.state = null;
    this.error = null;
    this.missingCli = false;
    this.loading = false;
    this.switchingId = null;
    this.filter = "all";
    this.collapsed = new Set();
    this.scroll = ScrollHandle.new();
    this.handle = cx.focus_handle();
    this.watchPending = null;
    this.watchedDir = null;
    this.watchGen = 0;
    this.closed = false;

    try {
      const saved = JSON.parse(localStorage.getItem("augment.map.collapsed") ?? "[]");
      if (Array.isArray(saved)) this.collapsed = new Set(saved);
    } catch {}

    if (checking()) return;

    this.refresh(cx);
    cx.timer.every(15000, (cx) => {
      if (window()?.visible !== false && !this.loading) this.refresh(cx);
    });
  }

  async close() {
    this.closed = true;
    this.watchGen += 1;
    this.watchPending?.cancel();
    this.watchPending = null;
  }

  ensureWatch(dir, cx) {
    if (!dir || this.closed || this.watchedDir === dir) return;
    this.watchPending?.cancel();
    this.watchPending = null;
    this.watchedDir = dir;
    const gen = ++this.watchGen;

    cx.spawn(async (cx) => {
      while (!this.closed && this.watchGen === gen) {
        try {
          this.watchPending = watchFolder(dir);
          const changed = await this.watchPending;
          this.watchPending = null;
          if (this.closed || this.watchGen !== gen) break;
          if (Array.isArray(changed) && changed.length > 0) {
            await cx.sleep(120);
            if (!this.closed && this.watchGen === gen) this.refresh(cx);
          } else {
            await cx.sleep(1000);
          }
        } catch {
          this.watchPending = null;
          if (this.closed || this.watchGen !== gen) break;
          await cx.sleep(2500);
        }
      }
    });
  }

  refresh(cx) {
    if (this.loading) return;
    this.loading = true;
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["_api", "state"]);
        if (res.code === 0 && res.stdout.trim()) {
          this.state = JSON.parse(res.stdout);
          this.error = null;
          this.missingCli = false;
          if (this.state?.augment_home) {
            this.ensureWatch(this.state.augment_home, cx);
          }
        } else {
          const msg = (res.stderr || res.stdout || `augment exited ${res.code}`).trim();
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
    });
  }

  toggleCollapse(questId, cx) {
    if (this.collapsed.has(questId)) this.collapsed.delete(questId);
    else this.collapsed.add(questId);
    try {
      localStorage.setItem("augment.map.collapsed", JSON.stringify([...this.collapsed]));
    } catch {}
    cx.notify();
  }

  selectQuest(quest, cx) {
    if (this.switchingId === quest.id) return;
    this.switchingId = quest.id;
    if (this.state) this.state.current_quest_id = quest.id;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["study", quest.id, "--json"]);
        if (res.code !== 0) {
          let msg = (res.stderr || res.stdout || "切换课题失败").trim();
          try {
            const parsed = JSON.parse(res.stdout);
            if (parsed?.error) msg = parsed.error;
          } catch {}
          notify({ title: "切换课题失败", body: msg, level: "error" });
        }
      } catch (err) {
        notify({ title: "切换课题失败", body: String(err?.message ?? err), level: "error" });
      } finally {
        this.switchingId = null;
        this.refresh(cx);
        cx.notify();
      }
    });
  }

  visibleQuests() {
    const quests = this.state?.quests ?? [];
    if (!quests.length) return [];

    if (this.filter !== "all") {
      return quests.filter((q) => {
        if (this.filter === "active") {
          return q.status === "in_progress" || q.status === "decomposed" || q.status === "ready_to_merge";
        }
        if (this.filter === "merge") return q.status === "ready_to_merge";
        if (this.filter === "done") return q.status === "passed" || q.status === "mastered";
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

  toneColor(t, tone) {
    return t[tone] ?? t.muted;
  }

  renderRow(q, t, activeId) {
    const meta = STATUS_META[q.status] ?? STATUS_META.todo;
    const isActive = q.id === activeId;
    const isSwitching = q.id === this.switchingId;
    const hasChildren = (q.children_total ?? 0) > 0;
    const isFolded = this.collapsed.has(q.id);
    const indent = this.filter === "all" ? Math.min(q.depth ?? 0, 5) * 12 : 0;
    const isGroup = q.kind === "goal" || q.kind === "domain";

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
      .bg(isActive ? t.selected : "#00000000")
      .hover((s) => s.bg(isActive ? t.selected : t.hover))
      .on_click((_e, cx) => this.selectQuest(q, cx))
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
          .when(isGroup || isActive, (el) => el.font_semibold())
          .text_color(isActive ? t.foreground : isGroup ? t.foreground : t.muted)
          .child(q.title)
      )
      .when(hasChildren, (el) =>
        el.child(
          div()
            .flex_none()
            .text_size(10.5)
            .text_color(q.status === "ready_to_merge" ? t.blocked : t.dim)
            .child(`${q.children_passed}/${q.children_total}`)
        )
      )
      .when((q.due_cards_count ?? 0) > 0, (el) =>
        el.child(
          div()
            .flex_none()
            .px(5)
            .py(1)
            .rounded(4)
            .bg(t.working + "26")
            .text_size(10)
            .font_medium()
            .text_color(t.working)
            .child(`${q.due_cards_count}`)
        )
      );
  }

  render() {
    const t = theme();
    const isMac = window()?.platform === "macos";
    const shortcutHint = isMac ? "⌘⇧A 加题 · ⌘⇧R 复习" : "Ctrl+Shift+A 加题 · R 复习";
    const stats = this.state?.stats ?? {
      due_cards: 0,
      total_cards: 0,
      total_quests: 0,
      ready_to_merge_quests: 0,
      mastered_quests: 0,
      reviews_today: 0,
    };
    const activeId = this.state?.current_quest_id ?? null;
    const activeQuest = (this.state?.quests ?? []).find((q) => q.id === activeId) ?? null;
    const rows = this.visibleQuests();

    return v_flex()
      .id("augment-map-root")
      .track_focus(this.handle)
      .size_full()
      .bg(t.chrome)
      .text_color(t.foreground)
      // Top header
      .child(
        h_flex()
          .flex_none()
          .px(12)
          .pt(12)
          .pb(8)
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
                  .child(`Coach: ${this.state?.coach_agent ?? "agy"} · ${stats.total_quests} 课题`)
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
              .on_click((_e, cx) => this.refresh(cx))
              .child("↻")
          )
      )
      // Due cards card (click to open augment-review dialog)
      .child(
        div()
          .flex_none()
          .px(10)
          .pb(8)
          .child(
            h_flex()
              .id("am-due-banner")
              .w_full()
              .px(10)
              .py(8)
              .gap(8)
              .items_center()
              .rounded(8)
              .border_1()
              .border_color(stats.due_cards > 0 ? t.accent : t.border)
              .bg(stats.due_cards > 0 ? t.accent + "1a" : t.surface)
              .cursor_pointer()
              .hover((s) => s.bg(stats.due_cards > 0 ? t.accent + "2a" : t.raised))
              .on_click(() => run("mod.open", { name: "augment-review" }))
              .child(
                v_flex()
                  .flex_1()
                  .min_w(0)
                  .child(
                    div()
                      .text_size(12)
                      .font_semibold()
                      .text_color(stats.due_cards > 0 ? t.accent : t.foreground)
                      .child(stats.due_cards > 0 ? `到期卡片：${stats.due_cards} 张` : "到期卡片：已清空")
                  )
                  .child(
                    div()
                      .text_size(10.5)
                      .text_color(t.dim)
                      .child(`总计 ${stats.total_cards} 张 · 今日复习 ${stats.reviews_today} 次`)
                  )
              )
              .child(
                div()
                  .flex_none()
                  .px(7)
                  .py(3)
                  .rounded(5)
                  .bg(stats.due_cards > 0 ? t.solid : t.raised)
                  .text_size(11)
                  .font_medium()
                  .text_color(stats.due_cards > 0 ? t.solid_foreground : t.muted)
                  .child("复习")
              )
          )
      )
      // Ready-to-merge callout
      .when(stats.ready_to_merge_quests > 0, (el) =>
        el.child(
          div()
            .flex_none()
            .px(10)
            .pb(6)
            .child(
              h_flex()
                .id("am-merge-banner")
                .w_full()
                .px(9)
                .py(5)
                .rounded(6)
                .bg(t.blocked + "1f")
                .border_1()
                .border_color(t.blocked + "55")
                .text_size(11)
                .font_medium()
                .text_color(t.blocked)
                .cursor_pointer()
                .on_click((_e, cx) => {
                  this.filter = "merge";
                  cx.notify();
                })
                .child(`★ ${stats.ready_to_merge_quests} 个父题子题已通关，待合并回父题`)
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
                .bg(selected ? t.raised : "#00000000")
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
      // Divider
      .child(div().flex_none().h(1).w_full().bg(t.border))
      // Error / Missing CLI onboarding state
      .when(Boolean(this.error), (el) =>
        el.child(
          v_flex()
            .flex_none()
            .m(10)
            .p(10)
            .gap(6)
            .rounded(8)
            .border_1()
            .border_color(t.blocked + "55")
            .bg(t.blocked + "1a")
            .child(
              div()
                .text_size(11.5)
                .font_semibold()
                .text_color(t.blocked)
                .child(this.missingCli ? "未检测到 `augment` 命令行" : "读取状态失败")
            )
            .child(
              div()
                .text_size(11)
                .text_color(t.foreground)
                .child(this.missingCli ? `请先安装 CLI 后点右上角 ↻：\n${INSTALL_CMD}` : this.error)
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
                  div()
                    .p(14)
                    .text_size(12)
                    .text_color(t.dim)
                    .child(checking() ? "Augment 课题树" : this.missingCli ? "" : "当前筛选下暂无课题"),
                ]
          )
      )
      // Footer: active quest summary & layout switch hint
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .child(
        v_flex()
          .flex_none()
          .px(10)
          .py(8)
          .gap(5)
          .bg(t.surface)
          .when(Boolean(activeQuest), (el) =>
            el.child(
              div()
                .text_size(11)
                .text_color(t.muted)
                .truncate()
                .child(`当前：${activeQuest.question}`)
            )
          )
          .child(
            h_flex()
              .items_center()
              .justify_between()
              .text_size(10.5)
              .text_color(t.dim)
              .child(shortcutHint)
              .child(
                div()
                  .id("am-back-main")
                  .px(6)
                  .py(2)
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
