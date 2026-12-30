// Augment quest map sidebar (v0.5.0, macOS and Windows):
// Pure ui_state.json reader via readTextFile + watchFolder (0 idle CLI spawns),
// 3-step learning loop (study -> request Coach summary -> complete), semantic theme() only.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import {
  exec, home, nextCommand, readTextFile, run, terminals,
  theme, watchFolder, checking, window, notify,
} from "herdr";
import {
  FILTERS, INSTALL_CMD, STATUS_LIST, batchTouchesSnapshot, defaultDataDir,
  isCoachWorking, isGroupNode, isMissingCliError, joinPath, pickSelectedId,
  readStorage, readStorageJson, statusMeta, toneColor, tryParseJson,
  unfoldAncestors, visibleQuests, writeStorage,
} from "./lib.js";

export default class AugmentMap extends View {
  init(_props, cx) {
    Object.assign(this, {
      state: null, error: null, missingCli: false, loading: false,
      switchingId: null, summarizingId: null, completingId: null,
      pendingAction: null, selectedId: null, lastExpandedActiveId: null,
      lastClickId: null, lastClickAt: 0, filter: "all",
      scroll: ScrollHandle.new(), handle: cx.focus_handle(),
      watchPending: null, watchedDir: null, watchGen: 0,
      watchFailed: false, fallbackStarted: false, lastSnapshotRaw: null, closed: false,
    });
    const savedCollapsed = readStorageJson("augment.map.collapsed", []);
    this.collapsed = new Set(Array.isArray(savedCollapsed) ? savedCollapsed : []);
    this.dataDir = readStorage("augment.data_dir", null) || null;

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
          if (cmd === "focus") { this.handle.focus(); cx.notify(); }
        } catch { break; }
      }
    });
  }

  resolveDataDir() { return this.dataDir || defaultDataDir(home(), window()?.platform); }
  snapshotPath() { return joinPath(this.resolveDataDir(), "ui_state.json"); }
  isBusy() { return Boolean(this.switchingId || this.summarizingId || this.completingId); }
  currentRows() { return visibleQuests(this.state?.quests ?? [], this.filter, this.collapsed); }

  bootstrap(cx) {
    cx.spawn(async (cx) => {
      if (await this.readSnapshot(cx)) this.ensureWatch(this.resolveDataDir(), cx);
      else await this.initViaCliOnce(cx);
    });
  }

  applyLoadedState(parsed, cx) {
    this.state = parsed;
    this.error = null;
    this.missingCli = false;
    const activeId = parsed?.current_quest_id;
    if (activeId && activeId !== this.lastExpandedActiveId) {
      this.lastExpandedActiveId = activeId;
      if (unfoldAncestors(parsed?.quests, activeId, this.collapsed)) {
        writeStorage("augment.map.collapsed", JSON.stringify([...this.collapsed]));
      }
    }
    this.selectedId = pickSelectedId(parsed, this.selectedId);
    if (parsed?.augment_home && parsed.augment_home !== this.dataDir) {
      this.dataDir = parsed.augment_home;
      writeStorage("augment.data_dir", this.dataDir);
      this.ensureWatch(this.dataDir, cx);
    }
  }

  async readSnapshot(cx) {
    try {
      const raw = await readTextFile(this.snapshotPath());
      if (!raw) return false;
      if (raw === this.lastSnapshotRaw) return true;
      const parsed = JSON.parse(raw);
      this.lastSnapshotRaw = raw;
      this.applyLoadedState(parsed, cx);
      cx.notify();
      return true;
    } catch { return false; }
  }

  async initViaCliOnce(cx) {
    if (this.loading) return;
    this.loading = true;
    cx.notify();
    try {
      const res = await exec("augment", ["_api", "state"]);
      if (res.code === 0 && res.stdout.trim()) {
        this.applyLoadedState(JSON.parse(res.stdout), cx);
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
      if (this.closed || !this.watchFailed || window()?.visible === false) return;
      cx.spawn(async (cx) => { await this.readSnapshot(cx); });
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
            if (!this.closed && this.watchGen === gen) await this.readSnapshot(cx);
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
      if (await this.readSnapshot(cx)) this.ensureWatch(this.resolveDataDir(), cx);
      else await this.initViaCliOnce(cx);
    });
  }

  toggleCollapse(questId, cx) {
    if (this.collapsed.has(questId)) this.collapsed.delete(questId);
    else this.collapsed.add(questId);
    writeStorage("augment.map.collapsed", JSON.stringify([...this.collapsed]));
    cx.notify();
  }

  requestStudy(quest, force, cx, newSession = false) {
    if (!quest || isGroupNode(quest) || this.isBusy()) return;
    let coachBusy = false;
    try { coachBusy = isCoachWorking(terminals()); } catch {}
    if (!force && coachBusy) {
      this.pendingAction = { type: "study", quest, reason: "coach_busy", newSession };
      cx.notify();
      return;
    }
    this.pendingAction = null;
    this.switchingId = quest.id;
    this.selectedId = quest.id;
    cx.notify();

    const args = ["study", quest.id, "--json"];
    if (force) args.push("--force");
    if (newSession) args.push("--new-session");
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", args);
        if (res.code !== 0) {
          const parsed = tryParseJson(res.stdout);
          if (parsed?.busy && !force) this.pendingAction = { type: "study", quest, reason: "coach_busy", newSession };
          else if (parsed?.unsaved_editor && !force) this.pendingAction = { type: "study", quest, reason: "unsaved_editor", editor: parsed.unsaved_editor, newSession };
          else notify({ title: "切换课题失败", body: parsed?.error || (res.stderr || res.stdout || "切换课题失败").trim(), level: "error" });
        }
      } catch (err) {
        notify({ title: "切换课题失败", body: String(err?.message ?? err), level: "error" });
      } finally {
        this.switchingId = null;
        this.lastSnapshotRaw = null;
        await this.readSnapshot(cx);
        cx.notify();
      }
    });
  }

  requestSummary(quest, cx) {
    if (!quest || this.isBusy()) return;
    this.pendingAction = null;
    this.summarizingId = quest.id;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["_api", "request-summary", quest.id]);
        const parsed = tryParseJson(res.stdout);
        if (res.code === 0 && parsed?.ok) {
          notify({ title: "已通知 Coach 写总结", body: "总结会写入中栏 notes.md，微调后点「完成本节」即可。", level: "success" });
        } else {
          notify({ title: "请求总结失败", body: parsed?.error || (res.stderr || res.stdout || "无法联系 Coach").trim(), level: "error" });
        }
      } catch (err) {
        notify({ title: "请求总结失败", body: String(err?.message ?? err), level: "error" });
      } finally {
        this.summarizingId = null;
        cx.notify();
      }
    });
  }

  requestComplete(quest, force, cx) {
    if (!quest || isGroupNode(quest) || this.isBusy()) return;
    this.pendingAction = null;
    this.completingId = quest.id;
    cx.notify();

    const args = ["_api", "complete", quest.id];
    if (force) args.push("--force");
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", args);
        const parsed = tryParseJson(res.stdout);
        if (res.code === 0 && parsed?.ok) {
          const nextTitle = parsed.next_quest_title ? `，下一题推荐：${parsed.next_quest_title}` : "";
          notify({ title: "✓ 已完成本节", body: `${quest.title}${nextTitle}`, level: "success" });
          if (parsed.next_quest_id) this.selectedId = parsed.next_quest_id;
        } else if (parsed?.unsaved_editor && !force) {
          this.pendingAction = { type: "complete", quest, reason: "unsaved_editor", editor: parsed.unsaved_editor };
        } else {
          notify({ title: "标记完成失败", body: parsed?.error || (res.stderr || res.stdout || "完成失败").trim(), level: "error" });
        }
      } catch (err) {
        notify({ title: "标记完成失败", body: String(err?.message ?? err), level: "error" });
      } finally {
        this.completingId = null;
        this.lastSnapshotRaw = null;
        await this.readSnapshot(cx);
        cx.notify();
      }
    });
  }

  onRowClick(q, cx) {
    this.handle.focus();
    this.selectedId = q.id;
    this.pendingAction = null;
    if (isGroupNode(q)) {
      if ((q.children_total ?? 0) > 0 && this.filter === "all") this.toggleCollapse(q.id, cx);
      else cx.notify();
      return;
    }
    const now = Date.now();
    const isDouble = this.lastClickId === q.id && now - this.lastClickAt <= 400;
    this.lastClickId = q.id;
    this.lastClickAt = now;
    if (isDouble) { this.lastClickId = null; this.requestStudy(q, false, cx); return; }
    cx.notify();
  }

  selectByIndex(rows, idx, cx) {
    if (idx < 0 || idx >= rows.length) return;
    this.selectedId = rows[idx].id;
    this.scroll.scroll_to_item(idx);
    cx.notify();
  }

  onKeyDown(e, cx) {
    const key = String(e.key ?? "").toLowerCase();
    if (this.pendingAction) {
      if (key === "escape") { this.pendingAction = null; cx.stop_propagation(); cx.notify(); return; }
      if (key === "enter") {
        cx.stop_propagation();
        if (this.pendingAction.type === "complete") this.requestComplete(this.pendingAction.quest, true, cx);
        else this.requestStudy(this.pendingAction.quest, true, cx, Boolean(this.pendingAction.newSession));
        return;
      }
    }
    const rows = this.currentRows();
    if (key === "j" || key === "down" || key === "k" || key === "up") {
      if (rows.length) {
        const idx = rows.findIndex((q) => q.id === this.selectedId);
        const delta = key === "j" || key === "down" ? 1 : -1;
        this.selectByIndex(rows, idx < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, idx + delta)), cx);
      }
      cx.stop_propagation();
      return;
    }
    if (key === "a" || key === "r") {
      run("mod.open", { name: key === "a" ? "augment-add" : "augment-review" });
      cx.stop_propagation();
      return;
    }
    const cur = rows.find((q) => q.id === this.selectedId) ?? null;
    if (!cur) return;

    if (key === "enter") {
      if (isGroupNode(cur)) {
        if ((cur.children_total ?? 0) > 0 && this.filter === "all") this.toggleCollapse(cur.id, cx);
      } else this.requestStudy(cur, false, cx);
      cx.stop_propagation();
    } else if (key === "left" || key === "h") {
      if (this.filter === "all" && (cur.children_total ?? 0) > 0 && !this.collapsed.has(cur.id)) this.toggleCollapse(cur.id, cx);
      else if (cur.parent_id) this.selectByIndex(rows, rows.findIndex((q) => q.id === cur.parent_id), cx);
      cx.stop_propagation();
    } else if (key === "right" || key === "l") {
      if (this.filter === "all" && (cur.children_total ?? 0) > 0) {
        if (this.collapsed.has(cur.id)) this.toggleCollapse(cur.id, cx);
        else this.selectByIndex(rows, rows.findIndex((q) => q.parent_id === cur.id), cx);
      }
      cx.stop_propagation();
    }
  }

  renderHeader(t, stats) {
    return h_flex().flex_none().px(12).pt(10).pb(6).gap(6).items_center()
      .child(v_flex().flex_1().min_w(0).child(div().text_size(13.5).font_semibold().text_color(t.foreground).child("Augment 练功房")).child(div().text_size(10.5).text_color(t.dim).child(`Coach ${this.state?.coach_agent ?? "agy"} · ${stats.total_quests} 课题`)))
      .child(h_flex().id("am-add-btn").flex_none().h(24).px(8).items_center().rounded(6).border_1().border_color(t.border).bg(t.surface).text_size(11.5).font_medium().text_color(t.foreground).cursor_pointer().hover((s) => s.bg(t.raised).border_color(t.accent)).on_click(() => run("mod.open", { name: "augment-add" })).child("+ 课题"))
      .child(h_flex().id("am-refresh-btn").flex_none().w(24).h(24).items_center().justify_center().rounded(6).text_size(12).text_color(t.dim).cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click((_e, cx) => this.manualRefresh(cx)).child(this.loading ? "…" : "↻"));
  }

  renderTodayCard(t, stats, activeQuest, recQuest) {
    const showActive = Boolean(activeQuest && !isGroupNode(activeQuest) && activeQuest.status === "active");
    const targetQuest = showActive ? activeQuest : recQuest;
    return div().flex_none().px(10).pb(8).child(
      v_flex().w_full().p(9).gap(7).rounded(8).border_1().border_color(stats.due_cards > 0 ? t.accent : t.border).bg(t.surface)
        .child(
          h_flex().items_center().justify_between()
            .child(div().text_size(11).font_semibold().text_color(t.dim).child("今日"))
            .child(div().text_size(10.5).text_color(t.dim).child(`已复习 ${stats.reviews_today} 次`))
        )
        .child(
          h_flex().id("am-due-row").items_center().gap(8).cursor_pointer()
            .on_click(() => run("mod.open", { name: "augment-review" }))
            .child(div().flex_1().text_size(12).font_semibold().text_color(stats.due_cards > 0 ? t.accent : t.muted).child(stats.due_cards > 0 ? `到期卡片 ${stats.due_cards} 张` : "今日卡片已清空"))
            .child(div().flex_none().px(8).py(2).rounded(5).bg(stats.due_cards > 0 ? t.solid : t.raised).text_size(11).font_medium().text_color(stats.due_cards > 0 ? t.solid_foreground : t.muted).child("复习"))
        )
        .when(Boolean(targetQuest) && !isGroupNode(targetQuest), (el) =>
          el.child(
            h_flex().id("am-today-quest").pt(5).border_t_1().border_color(t.border).items_center().gap(8)
              .when(showActive, (r) => r.cursor_pointer().on_click((_e, cx) => {
                const idx = this.currentRows().findIndex((q) => q.id === targetQuest.id);
                if (idx >= 0) this.selectByIndex(this.currentRows(), idx, cx);
                else { this.selectedId = targetQuest.id; cx.notify(); }
              }))
              .child(
                v_flex().flex_1().min_w(0)
                  .child(div().text_size(10).text_color(showActive ? t.accent : targetQuest.status === "ready" ? t.blocked : t.dim).child(showActive ? "● 当前学习中" : targetQuest.status === "ready" ? "★ 建议先合并" : "下一题建议"))
                  .child(div().truncate().text_size(11.5).font_medium().text_color(t.foreground).child(targetQuest.title))
              )
              .child(
                showActive
                  ? div().flex_none().text_size(10.5).text_color(t.dim).child("定位 ↘")
                  : div().id("am-today-go").flex_none().px(8).py(3).rounded(5).bg(t.raised).border_1().border_color(t.border).text_size(11).font_medium().text_color(t.foreground)
                      .cursor_pointer().hover((s) => s.bg(t.hover).border_color(t.accent))
                      .on_click((_e, cx) => this.requestStudy(targetQuest, false, cx))
                      .child(this.switchingId === targetQuest.id ? "切换中" : "开始")
              )
          )
        )
    );
  }

  renderConfirmBanner(t) {
    const isUnsaved = this.pendingAction.reason === "unsaved_editor";
    const isComplete = this.pendingAction.type === "complete";
    const heading = isUnsaved
      ? `检测到 ${this.pendingAction.editor} 正在编辑 notes.md，请先保存后再${isComplete ? "完成" : "切换"}`
      : "Coach 正在回答，确认切换课题？";
    return div().flex_none().px(10).pb(8).child(
      v_flex().w_full().p(9).gap(6).rounded(8).border_1().border_color(t.blocked).bg(t.surface)
        .child(div().text_size(11.5).font_semibold().text_color(t.blocked).child(heading))
        .child(div().truncate().text_size(11).text_color(t.muted).child(`目标：${this.pendingAction.quest.title}`))
        .child(
          h_flex().gap(6).justify_end()
            .child(div().id("am-confirm-cancel").px(8).py(3).rounded(5).bg(t.raised).text_size(11).text_color(t.foreground).cursor_pointer().on_click((_e, cx) => { this.pendingAction = null; cx.notify(); }).child("取消"))
            .child(
              div().id("am-confirm-ok").px(8).py(3).rounded(5).bg(t.solid).text_size(11).font_medium().text_color(t.solid_foreground).cursor_pointer()
                .on_click((_e, cx) => isComplete ? this.requestComplete(this.pendingAction.quest, true, cx) : this.requestStudy(this.pendingAction.quest, true, cx, Boolean(this.pendingAction.newSession)))
                .child(isUnsaved ? (isComplete ? "已保存，完成本节" : "已保存，继续切换") : "确认切换")
            )
        )
    );
  }

  renderRow(q, t, activeId) {
    const meta = statusMeta(q.status);
    const isSelected = q.id === this.selectedId;
    const isCurrent = q.id === activeId;
    const hasChildren = (q.children_total ?? 0) > 0;
    const indent = this.filter === "all" ? Math.min(q.depth ?? 0, 5) * 12 : 0;
    const isGroup = isGroupNode(q);

    return h_flex().id(`aq-${q.id}`).w_full().min_h(28).px(8).py(4).gap(6).items_center().rounded(6).cursor_pointer()
      .when(isSelected, (el) => el.bg(t.selected))
      .when(!isSelected && isCurrent, (el) => el.bg(t.raised))
      .hover((s) => s.bg(isSelected ? t.selected : t.hover))
      .on_click((_e, cx) => this.onRowClick(q, cx))
      .when(indent > 0, (el) => el.child(div().w(indent).flex_none()))
      .child(
        hasChildren && this.filter === "all"
          ? h_flex().id(`aq-fold-${q.id}`).w(14).h(18).flex_none().items_center().justify_center().rounded(4)
              .text_size(10).text_color(t.dim).hover((s) => s.bg(t.raised).text_color(t.foreground))
              .on_click((_e, cx) => { cx.stop_propagation(); this.toggleCollapse(q.id, cx); })
              .child(this.collapsed.has(q.id) ? "▸" : "▾")
          : div().w(14).flex_none()
      )
      .child(div().w(13).flex_none().text_size(12).text_color(toneColor(t, meta.tone)).child(q.id === this.switchingId ? "◌" : meta.icon))
      .child(
        div().flex_1().min_w(0).truncate().text_size(isGroup ? 12.5 : 12)
          .when(isGroup || isSelected || isCurrent, (el) => el.font_semibold())
          .text_color(isSelected || isCurrent || isGroup ? t.foreground : t.muted).child(q.title)
      )
      .when(Boolean(q.needs_rework), (el) =>
        el.child(div().flex_none().px(5).py(1).rounded(4).bg(t.blocked).text_size(9.5).font_semibold().text_color(t.background).child("回炉"))
      )
      .when(hasChildren, (el) =>
        el.child(div().flex_none().text_size(10.5).text_color(q.status === "ready" ? t.blocked : t.dim).child(`${q.children_done ?? q.children_passed ?? 0}/${q.children_total}`))
      )
      .when((q.cards_count ?? 0) > 0 && !q.needs_rework, (el) =>
        el.child(div().flex_none().px(5).py(1).rounded(4).bg(t.surface).text_size(10).text_color((q.due_cards_count ?? 0) > 0 ? t.working : t.dim).child((q.due_cards_count ?? 0) > 0 ? `到期${q.due_cards_count}` : `卡${q.cards_count}`))
      );
  }

  renderDetailBar(t, selectedQuest, activeId) {
    const meta = statusMeta(selectedQuest.status);
    const isGroup = isGroupNode(selectedQuest);
    const isLeaf = !isGroup && (selectedQuest.children_total ?? 0) === 0;
    const isCurrentOpen = isLeaf && selectedQuest.id === activeId && (selectedQuest.status === "active" || selectedQuest.status === "done");
    const isDoneOpen = isCurrentOpen && selectedQuest.status === "done";
    const hasSession = Boolean(selectedQuest.has_coach_session);
    const busy = this.isBusy();
    const startLabel = selectedQuest.status === "ready" ? "开始合并" : hasSession ? "继续原对话" : "开始学习";

    return v_flex().flex_none().px(10).py(8).gap(6).bg(t.surface)
      .child(
        h_flex().items_center().gap(6)
          .child(div().text_size(11).font_semibold().text_color(toneColor(t, meta.tone)).child(`${meta.icon} ${meta.label}`))
          .when((selectedQuest.children_total ?? 0) > 0, (el) => el.child(div().text_size(10.5).text_color(t.dim).child(`子题 ${selectedQuest.children_done ?? selectedQuest.children_passed ?? 0}/${selectedQuest.children_total}`)))
          .when(!isGroup, (el) => el.child(div().text_size(10.5).text_color((selectedQuest.study_minutes ?? 0) >= 30 ? t.working : t.dim).child(`已学 ${selectedQuest.study_minutes ?? 0} 分钟`)))
      )
      .child(div().text_size(11.5).text_color(t.foreground).child(selectedQuest.question))
      .when(isCurrentOpen, (el) =>
        el.child(
          v_flex().gap(6).pt(2)
            .child(div().text_size(10.5).text_color(t.dim).child(isDoneOpen ? "已通关，可继续聊并更新笔记总结" : "聊懂后点「让 Coach 写总结」，微调笔记后点「完成本节」"))
            .child(
              h_flex().gap(6)
                .child(
                  h_flex().id("am-coach-summary").flex_1().h(28).px(8).items_center().justify_center().rounded(6)
                    .bg(t.raised).border_1().border_color(t.accent).text_size(11).font_medium().text_color(t.accent)
                    .when(busy, (b) => b.opacity(0.6))
                    .when(!busy, (b) => b.cursor_pointer().hover((s) => s.bg(t.selected)).on_click((_e, cx) => this.requestSummary(selectedQuest, cx)))
                    .child(this.summarizingId === selectedQuest.id ? "发送中…" : "让 Coach 写总结")
                )
                .child(
                  h_flex().id("am-complete-quest").flex_none().h(28).px(10).items_center().justify_center().rounded(6)
                    .bg(t.solid).text_size(11.5).font_medium().text_color(t.solid_foreground)
                    .when(busy, (b) => b.opacity(0.6))
                    .when(!busy, (b) => b.cursor_pointer().hover((s) => s.opacity(0.88)).on_click((_e, cx) => this.requestComplete(selectedQuest, false, cx)))
                    .child(this.completingId === selectedQuest.id ? "保存中…" : isDoneOpen ? "同步笔记" : "完成本节")
                )
            )
        )
      )
      .when(!isGroup && !isCurrentOpen, (el) =>
        el.child(
          h_flex().items_center().justify_between().gap(6).pt(2)
            .child(div().flex_1().min_w(0).truncate().text_size(10.5).text_color(selectedQuest.needs_rework ? t.blocked : t.dim).child(selectedQuest.needs_rework ? "有卡片连续重来，建议回炉" : hasSession ? "双击恢复上次对话" : "回车或双击开始"))
            .when(hasSession, (r) =>
              r.child(
                div().id("am-new-session").flex_none().px(7).py(4).rounded(6).bg(t.raised).border_1().border_color(t.border)
                  .text_size(11).text_color(t.muted)
                  .when(busy, (b) => b.opacity(0.6))
                  .when(!busy, (b) => b.cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click((_e, cx) => this.requestStudy(selectedQuest, false, cx, true)))
                  .child("新开")
              )
            )
            .child(
              div().id("am-start-study").flex_none().px(10).py(4).rounded(6).bg(t.solid).text_size(11.5).font_medium().text_color(t.solid_foreground)
                .when(busy, (b) => b.opacity(0.6))
                .when(!busy, (b) => b.cursor_pointer().hover((s) => s.opacity(0.88)).on_click((_e, cx) => this.requestStudy(selectedQuest, false, cx, false)))
                .child(this.switchingId === selectedQuest.id ? "切换中…" : startLabel)
            )
        )
      );
  }

  render() {
    const t = theme();
    const stats = this.state?.stats ?? { due_cards: 0, total_cards: 0, total_quests: 0, ready_quests: 0, rework_quests: 0, reviews_today: 0 };
    const quests = this.state?.quests ?? [];
    const activeId = this.state?.current_quest_id ?? null;
    const activeQuest = quests.find((q) => q.id === activeId) ?? null;
    const recQuest = quests.find((q) => q.id === this.state?.today_recommended_quest_id) ?? null;
    const selectedQuest = quests.find((q) => q.id === this.selectedId) ?? activeQuest ?? null;
    const rows = this.currentRows();

    return v_flex().id("augment-map-root").track_focus(this.handle).on_key_down((e, cx) => this.onKeyDown(e, cx))
      .size_full().bg(t.chrome).text_color(t.foreground)
      .child(this.renderHeader(t, stats))
      .child(this.renderTodayCard(t, stats, activeQuest, recQuest))
      .when(Boolean(this.pendingAction), (el) => el.child(this.renderConfirmBanner(t)))
      .child(
        h_flex().flex_none().px(10).pb(6).gap(4).children(
          FILTERS.map((f) => {
            const selected = this.filter === f.id;
            return h_flex().id(`am-flt-${f.id}`).px(7).py(3).rounded(5).cursor_pointer()
              .when(selected, (el) => el.bg(t.raised))
              .text_size(11).font_medium().text_color(selected ? t.foreground : t.dim)
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click((_e, cx) => { this.filter = f.id; cx.notify(); }).child(f.label);
          })
        )
      )
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .when(Boolean(this.error), (el) =>
        el.child(
          v_flex().flex_none().m(10).p(10).gap(6).rounded(8).border_1().border_color(t.blocked).bg(t.surface)
            .child(div().text_size(11.5).font_semibold().text_color(t.blocked).child(this.missingCli ? "未检测到 augment 命令" : "读取状态失败"))
            .child(div().text_size(11).text_color(t.foreground).child(this.missingCli ? `请先安装：\n${INSTALL_CMD}` : this.error))
            .child(h_flex().justify_end().child(div().id("am-retry-btn").px(8).py(3).rounded(5).bg(t.raised).text_size(11).text_color(t.foreground).cursor_pointer().on_click((_e, cx) => this.manualRefresh(cx)).child("重试")))
        )
      )
      .child(
        v_flex().id("am-tree-scroll").flex_1().min_h(0).overflow_y_scrollbar().track_scroll(this.scroll).px(6).py(6).gap(1)
          .children(
            rows.length > 0
              ? rows.map((q) => this.renderRow(q, t, activeId))
              : [
                  v_flex().p(14).gap(8).items_center()
                    .child(div().text_size(12).text_color(t.dim).child(checking() ? "课题树" : this.missingCli ? "" : this.filter === "all" ? "还没有课题" : "该筛选下暂无课题"))
                    .when(!checking() && !this.missingCli, (el) =>
                      el.child(
                        div().id("am-empty-action").px(10).py(4).rounded(6).bg(t.raised).border_1().border_color(t.border)
                          .text_size(11.5).text_color(t.foreground).cursor_pointer()
                          .on_click((_e, cx) => { if (this.filter !== "all") { this.filter = "all"; cx.notify(); } else run("mod.open", { name: "augment-add" }); })
                          .child(this.filter !== "all" ? "查看全部" : "添加课题")
                      )
                    ),
                ]
          )
      )
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .when(Boolean(selectedQuest), (el) => el.child(this.renderDetailBar(t, selectedQuest, activeId)))
      .child(div().flex_none().h(1).w_full().bg(t.border))
      .child(
        v_flex().flex_none().px(10).py(6).gap(4).bg(t.chrome)
          .child(h_flex().gap(7).flex_wrap().children(STATUS_LIST.map((item) => h_flex().gap(2).items_center().child(div().text_size(9.5).text_color(toneColor(t, item.tone)).child(item.icon)).child(div().text_size(9.5).text_color(t.dim).child(item.label)))))
          .child(h_flex().items_center().justify_between().text_size(10).text_color(t.dim).child("j/k 移动 · ↵ 学习 · a 加题 · r 复习").child(div().id("am-back-main").px(5).py(1).rounded(4).cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(() => run("layout.switch", { name: "main" })).child("回默认视图")))
      );
  }
}
