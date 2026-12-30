// Augment quick-add dialog (v0.4.0, macOS and Windows):
// - Reads parent list from ui_state.json, defaults to current quest's capability domain
// - Smart AI parent recommendation via `augment _api suggest-parent` (Gemini 4 Helium / Neon, local fallback)
// - Tall dialog (580x540) showing >= 6 parent rows cleanly without clipping

import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input, ScrollHandle } from "gpui-base";
import { exec, home, readTextFile, props, closeOverlay, theme, notify, checking, window } from "herdr";

function joinPath(dir, name) {
  const sep = dir.includes("\\") ? "\\" : "/";
  return dir.replace(/[\\/]+$/, "") + sep + name;
}

function defaultSnapshotPath() {
  const h = home();
  if (window()?.platform === "windows") {
    return joinPath(joinPath(joinPath(joinPath(h, "AppData"), "Local"), "augment"), "ui_state.json");
  }
  return joinPath(joinPath(joinPath(joinPath(h, ".local"), "share"), "augment"), "ui_state.json");
}

function findDefaultDomainId(allQuests, currentQuestId) {
  if (!Array.isArray(allQuests) || !allQuests.length) return "root";
  const byId = new Map(allQuests.map((q) => [q.id, q]));
  let node = currentQuestId ? byId.get(currentQuestId) : null;
  const seen = new Set();
  while (node && !seen.has(node.id)) {
    seen.add(node.id);
    if (node.kind === "domain") return node.id;
    node = node.parent_id ? byId.get(node.parent_id) : null;
  }
  const root = allQuests.find((q) => q.kind === "goal") ?? allQuests[0];
  return root.id;
}

export default class AugmentAdd extends View {
  init(_props, cx) {
    this.question = "";
    this.isGoal = false;
    this.parentId = "root";
    this.userPickedParent = false;
    this.allQuests = [];
    this.baseParents = [];
    this.loadingParents = false;
    this.suggesting = false;
    this.suggestSource = null;
    this.suggestModel = null;
    this.suggestNote = null;
    this.suggestedTitle = "";
    this.recommendations = [];
    this.lastSuggestedQuestion = "";
    this.suggestGen = 0;
    this.submitting = false;
    this.error = null;
    this.inputFocused = true;
    this.closed = false;
    this.scroll = ScrollHandle.new();
    this.handle = cx.focus_handle();

    this.input = InputState.new({
      placeholder: "输入具体问题，例如：Self-consistency 的多数投票为什么能提升准确率？",
    });
    this.input.on("change", (_e, cx) => {
      this.question = this.input.value();
      this.error = null;
      this.scheduleSuggest(cx);
      cx.notify();
    });
    this.input.on("submit", (_e, cx) => this.submit(false, cx));
    this.input.on("focus", (_e, cx) => {
      this.inputFocused = true;
      cx.notify();
    });
    this.input.on("blur", (_e, cx) => {
      this.inputFocused = false;
      cx.notify();
    });

    if (checking()) return;

    this.input.focus();
    cx.timer.after(120, () => {
      if (!this.closed) this.input.focus();
    });
    this.loadParents(cx);
  }

  close() {
    this.closed = true;
    this.suggestGen += 1;
    this.input?.blur();
    this.input?.release();
  }

  loadParents(cx) {
    this.loadingParents = true;
    cx.spawn(async (cx) => {
      try {
        let data = null;
        try {
          const cachedDir = localStorage.getItem("augment.data_dir");
          const snapPath = cachedDir ? joinPath(cachedDir, "ui_state.json") : defaultSnapshotPath();
          const raw = await readTextFile(snapPath);
          if (raw) data = JSON.parse(raw);
        } catch {}
        if (!data) {
          const res = await exec("augment", ["_api", "state"]);
          if (res.code === 0 && res.stdout.trim()) data = JSON.parse(res.stdout);
        }
        if (data && !this.closed) {
          const all = data.quests ?? [];
          this.allQuests = all;
          const candidates = all.filter(
            (q) => q.kind === "goal" || q.kind === "domain" || q.status === "split" || q.id === data.current_quest_id
          );
          this.baseParents = candidates;
          if (!this.userPickedParent && candidates.length > 0) {
            const defId = findDefaultDomainId(all, data.current_quest_id);
            this.parentId = candidates.some((c) => c.id === defId) ? defId : candidates[0].id;
          }
        }
      } catch {}
      if (!this.closed) {
        this.loadingParents = false;
        cx.notify();
      }
    });
  }

  scheduleSuggest(cx) {
    if (this.isGoal || this.closed) return;
    const text = this.question.trim();
    const gen = ++this.suggestGen;
    if (text.length < 6) {
      if (!text) {
        this.recommendations = [];
        this.suggestSource = null;
        this.suggestModel = null;
        this.suggestNote = null;
        this.lastSuggestedQuestion = "";
      }
      return;
    }
    cx.timer.after(900, (cx) => {
      if (this.closed || this.isGoal || this.suggestGen !== gen) return;
      if (this.question.trim() === this.lastSuggestedQuestion && this.recommendations.length > 0) return;
      this.requestSuggestion(cx, gen);
    });
  }

  requestSuggestion(cx, expectedGen) {
    const text = this.question.trim();
    if (!text) {
      this.error = "请先输入核心问题，再进行智能推荐。";
      cx.notify();
      return;
    }
    const gen = expectedGen ?? ++this.suggestGen;
    this.suggesting = true;
    this.suggestNote = null;
    this.error = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["_api", "suggest-parent", text]);
        if (this.closed || this.suggestGen !== gen) return;
        if (res.code === 0 && res.stdout.trim()) {
          const parsed = JSON.parse(res.stdout);
          const recs = Array.isArray(parsed?.recommendations) ? parsed.recommendations : [];
          this.recommendations = recs;
          this.suggestSource = parsed?.source ?? null;
          this.suggestModel = parsed?.model ?? null;
          this.suggestNote = parsed?.fallback_reason ?? null;
          this.suggestedTitle = parsed?.suggested_title ?? "";
          this.lastSuggestedQuestion = text;
          if (!this.userPickedParent && recs.length > 0) {
            this.parentId = recs[0].parent_id;
            this.scroll.scroll_to_item(0);
          }
        } else {
          this.suggestNote = "推荐失败，请手动选择父节点";
        }
      } catch {
        if (!this.closed && this.suggestGen === gen) {
          this.suggestNote = "推荐暂不可用，请手动选择父节点";
        }
      } finally {
        if (!this.closed && this.suggestGen === gen) {
          this.suggesting = false;
          cx.notify();
        }
      }
    });
  }

  orderedParentItems() {
    const byId = new Map(this.allQuests.map((q) => [q.id, q]));
    const recMap = new Map(this.recommendations.map((r, i) => [r.parent_id, { ...r, rank: i + 1 }]));
    const items = [];
    const seen = new Set();

    // Put AI-recommended parents at the top (including specific quests if recommended).
    for (const rec of this.recommendations) {
      if (seen.has(rec.parent_id)) continue;
      seen.add(rec.parent_id);
      const q = byId.get(rec.parent_id) ?? { id: rec.parent_id, title: rec.title, kind: rec.kind };
      items.push({ ...q, recReason: rec.reason, recRank: recMap.get(rec.parent_id)?.rank ?? 1 });
    }
    for (const p of this.baseParents) {
      if (seen.has(p.id)) continue;
      seen.add(p.id);
      items.push({ ...p, recReason: null, recRank: null });
    }
    return items;
  }

  dismiss() {
    this.input?.blur();
    const overlay = props()?.overlay;
    if (overlay) closeOverlay(overlay);
  }

  submit(openStudy, cx) {
    const text = this.question.trim();
    if (!text) {
      this.error = "请先输入问题或长期目标。";
      cx.notify();
      return;
    }
    if (this.submitting) return;
    this.submitting = true;
    this.error = null;
    cx.notify();

    const args = ["add", text, "--json"];
    if (this.isGoal) {
      args.push("--goal");
    } else {
      if (this.parentId) args.push("--parent", this.parentId);
      if (this.suggestedTitle && text.length > 24) args.push("--title", this.suggestedTitle);
    }

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", args);
        if (res.code !== 0) {
          let msg = (res.stderr || res.stdout || "添加失败").trim();
          try {
            const p = JSON.parse(res.stdout);
            if (p?.error) msg = p.error;
          } catch {}
          this.error = msg;
          this.submitting = false;
          cx.notify();
          return;
        }
        const created = JSON.parse(res.stdout);
        notify({
          title: this.isGoal ? "已添加长期目标" : "已添加课题",
          body: created.title,
          level: "success",
        });
        this.dismiss();
        if (openStudy && created?.id && !this.isGoal) {
          await exec("augment", ["study", created.id, "--json"]);
        }
      } catch (err) {
        const msg = String(err?.message ?? err);
        this.error = /not found|enoent|cannot start|program not found/i.test(msg)
          ? "未找到 augment 命令，请先安装：uv tool install git+https://github.com/brick-pid/augment"
          : msg;
        this.submitting = false;
        cx.notify();
      }
    });
  }

  onKey(e, cx) {
    if (e.key === "escape") {
      this.dismiss();
      cx.stop_propagation();
    }
  }

  render() {
    const t = theme();
    const parents = this.orderedParentItems();
    const pill = (id, label, active, onClick) =>
      h_flex()
        .id(id)
        .px(10)
        .py(4)
        .rounded(6)
        .border_1()
        .border_color(active ? t.accent : t.border)
        .bg(active ? t.selected : t.surface)
        .text_size(11.5)
        .font_medium()
        .text_color(active ? t.accent : t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(active ? t.selected : t.raised))
        .on_click(onClick)
        .child(label);

    const btn = (id, label, primary, disabled, onClick) =>
      h_flex()
        .id(id)
        .h(32)
        .px(14)
        .items_center()
        .rounded(8)
        .border_1()
        .border_color(primary ? t.solid : t.input)
        .bg(primary ? t.solid : t.raised)
        .text_color(primary ? t.solid_foreground : t.foreground)
        .text_size(12.5)
        .font_medium()
        .when(disabled, (el) => el.opacity(0.5))
        .when(!disabled, (el) => el.cursor_pointer().hover((s) => s.opacity(0.88)).on_click(onClick))
        .child(label);

    const suggestStatus = this.suggesting
      ? "正在智能推荐…"
      : this.suggestSource === "ai"
        ? `✦ ${this.suggestModel || "AI"} 推荐`
        : this.suggestSource === "local"
          ? "本地主题匹配"
          : null;

    return v_flex()
      .id("augment-add-dialog")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKey(e, cx))
      .size_full()
      .p(18)
      .gap(12)
      .bg(t.popover)
      .text_color(t.foreground)
      .child(
        h_flex()
          .flex_none()
          .items_center()
          .child(div().flex_1().text_size(15).font_semibold().child("添加课题"))
          .child(div().text_size(11).text_color(t.dim).child("Enter 提交 · Esc 关闭"))
      )
      .child(
        h_flex()
          .flex_none()
          .gap(8)
          .child(
            pill("aa-type-quest", "具体课题", !this.isGoal, (_e, cx) => {
              this.isGoal = false;
              cx.notify();
            })
          )
          .child(
            pill("aa-type-goal", "长期目标", this.isGoal, (_e, cx) => {
              this.isGoal = true;
              cx.notify();
            })
          )
      )
      .child(
        v_flex()
          .flex_none()
          .gap(6)
          .child(div().text_size(11.5).text_color(t.dim).child(this.isGoal ? "目标描述" : "核心问题"))
          .child(
            Input.new(this.input)
              .h(38)
              .px(10)
              .rounded(8)
              .border_1()
              .border_color(this.inputFocused ? t.accent : t.input)
              .bg(t.surface)
              .text_size(13)
              .text_color(t.foreground)
          )
      )
      .when(!this.isGoal, (el) =>
        el.child(
          v_flex()
            .flex_1()
            .min_h(0)
            .gap(6)
            .child(
              h_flex()
                .flex_none()
                .items_center()
                .gap(8)
                .child(div().text_size(11.5).text_color(t.dim).child("挂接父节点"))
                .when(Boolean(suggestStatus), (s) =>
                  s.child(
                    div()
                      .text_size(10.5)
                      .text_color(this.suggestSource === "ai" ? t.accent : t.dim)
                      .child(suggestStatus)
                  )
                )
                .child(div().flex_1())
                .child(
                  h_flex()
                    .id("aa-suggest-btn")
                    .px(8)
                    .py(3)
                    .rounded(5)
                    .border_1()
                    .border_color(this.suggesting ? t.border : t.accent)
                    .bg(t.surface)
                    .text_size(11)
                    .font_medium()
                    .text_color(this.suggesting ? t.dim : t.accent)
                    .when(!this.suggesting, (b) =>
                      b
                        .cursor_pointer()
                        .hover((s) => s.bg(t.selected))
                        .on_click((_e, cx) => {
                          this.userPickedParent = false;
                          this.requestSuggestion(cx);
                        })
                    )
                    .child(this.suggesting ? "推荐中…" : "✦ 智能推荐")
                )
            )
            .when(Boolean(this.suggestNote), (n) =>
              n.child(div().flex_none().text_size(10.5).text_color(t.dim).child(this.suggestNote))
            )
            .child(
              v_flex()
                .id("aa-parent-list")
                .flex_1()
                .min_h(0)
                .overflow_y_scrollbar()
                .track_scroll(this.scroll)
                .gap(4)
                .children(
                  parents.length > 0
                    ? parents.map((p) => {
                        const selected = this.parentId === p.id;
                        return v_flex()
                          .id(`aa-p-${p.id}`)
                          .w_full()
                          .px(10)
                          .py(6)
                          .gap(2)
                          .rounded(6)
                          .cursor_pointer()
                          .bg(selected ? t.selected : t.surface)
                          .border_1()
                          .border_color(selected ? t.accent : p.recRank ? t.input : t.border)
                          .hover((s) => s.bg(selected ? t.selected : t.raised))
                          .on_click((_e, cx) => {
                            this.parentId = p.id;
                            this.userPickedParent = true;
                            cx.notify();
                          })
                          .child(
                            h_flex()
                              .w_full()
                              .gap(8)
                              .items_center()
                              .child(
                                div()
                                  .text_size(11)
                                  .text_color(selected ? t.accent : t.dim)
                                  .child(selected ? "●" : "○")
                              )
                              .child(
                                div()
                                  .flex_1()
                                  .min_w(0)
                                  .truncate()
                                  .text_size(12)
                                  .when(selected || Boolean(p.recRank), (x) => x.font_semibold())
                                  .child(p.title)
                              )
                              .when(Boolean(p.recRank), (r) =>
                                r.child(
                                  div()
                                    .flex_none()
                                    .px(5)
                                    .py(1)
                                    .rounded(4)
                                    .bg(t.raised)
                                    .text_size(9.5)
                                    .font_semibold()
                                    .text_color(t.accent)
                                    .child(p.recRank === 1 ? "✦ 最佳推荐" : "✦ 推荐")
                                )
                              )
                              .child(div().flex_none().text_size(10.5).text_color(t.dim).child(p.id))
                          )
                          .when(Boolean(p.recReason), (r) =>
                            r.child(
                              div()
                                .pl(19)
                                .truncate()
                                .text_size(10.5)
                                .text_color(t.muted)
                                .child(p.recReason)
                            )
                          );
                      })
                    : [
                        div()
                          .text_size(11.5)
                          .text_color(t.dim)
                          .child(this.loadingParents ? "正在加载课题树…" : "默认挂接到根课题"),
                      ]
                )
            )
        )
      )
      .when(this.isGoal, (el) => el.child(div().flex_1()))
      .when(Boolean(this.error), (el) =>
        el.child(div().flex_none().text_size(11.5).text_color(t.blocked).child(this.error))
      )
      .child(
        h_flex()
          .flex_none()
          .pt(4)
          .gap(8)
          .justify_end()
          .child(btn("aa-cancel", "取消", false, this.submitting, () => this.dismiss()))
          .when(!this.isGoal, (el) =>
            el.child(btn("aa-add-study", "添加并学习", false, this.submitting, (_e, cx) => this.submit(true, cx)))
          )
          .child(
            btn("aa-submit", this.submitting ? "提交中…" : "添加课题", true, this.submitting, (_e, cx) =>
              this.submit(false, cx)
            )
          )
      );
  }
}
