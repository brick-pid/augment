// Augment quick-add dialog: type a question (or long-term goal), pick parent domain, submit via `augment add`.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input, ScrollHandle } from "gpui-base";
import { exec, props, closeOverlay, theme, notify, checking } from "herdr";

export default class AugmentAdd extends View {
  init(_props, cx) {
    this.question = "";
    this.isGoal = false;
    this.parentId = "root";
    this.parents = [];
    this.submitting = false;
    this.error = null;
    this.inputFocused = true;
    this.scroll = ScrollHandle.new();
    this.handle = cx.focus_handle();

    this.input = InputState.new({
      placeholder: "输入具体问题，例如：Self-consistency 的多数投票为什么能提升准确率？",
    });
    this.input.on("change", (_e, cx) => {
      this.question = this.input.value();
      this.error = null;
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
    cx.timer.after(300, () => this.input.focus());
    this.loadParents(cx);
  }

  close() {
    this.input?.release();
  }

  loadParents(cx) {
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["_api", "state"]);
        if (res.code === 0 && res.stdout.trim()) {
          const data = JSON.parse(res.stdout);
          const all = data.quests ?? [];
          const candidates = all.filter(
            (q) => q.kind === "goal" || q.kind === "domain" || q.status === "decomposed" || q.id === data.current_quest_id
          );
          this.parents = candidates;
          if (data.current_quest_id && candidates.some((c) => c.id === data.current_quest_id)) {
            const cur = candidates.find((c) => c.id === data.current_quest_id);
            this.parentId = cur.kind === "quest" && cur.parent_id ? cur.parent_id : cur.id;
          } else if (candidates.length > 0) {
            this.parentId = candidates[0].id;
          }
        }
      } catch {}
      cx.notify();
    });
  }

  dismiss() {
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
    } else if (this.parentId) {
      args.push("--parent", this.parentId);
    }

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", args);
        if (res.code !== 0) {
          this.error = (res.stderr || res.stdout || "添加失败").trim();
          this.submitting = false;
          cx.notify();
          return;
        }
        const created = JSON.parse(res.stdout);
        notify({
          title: this.isGoal ? "已添加长期目标" : "已添加课题",
          body: `[${created.id}] ${created.title}`,
          level: "success",
        });
        this.dismiss();
        if (openStudy && created?.id) {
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
    const pill = (id, label, active, onClick) =>
      h_flex()
        .id(id)
        .px(9)
        .py(4)
        .rounded(6)
        .border_1()
        .border_color(active ? t.accent : t.border)
        .bg(active ? t.accent + "22" : t.surface)
        .text_size(11.5)
        .font_medium()
        .text_color(active ? t.accent : t.muted)
        .cursor_pointer()
        .hover((s) => s.bg(active ? t.accent + "2e" : t.raised))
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

    return v_flex()
      .id("augment-add-dialog")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKey(e, cx))
      .size_full()
      .p(18)
      .gap(12)
      .bg(t.popover)
      .text_color(t.foreground)
      // Title bar
      .child(
        h_flex()
          .flex_none()
          .items_center()
          .child(div().flex_1().text_size(15).font_semibold().child("添加课题 / 长期目标"))
          .child(div().text_size(11).text_color(t.dim).child("Enter 提交 · Esc 关闭"))
      )
      // Type selector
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
            pill("aa-type-goal", "长期目标 (--goal)", this.isGoal, (_e, cx) => {
              this.isGoal = true;
              cx.notify();
            })
          )
      )
      // Question input
      .child(
        v_flex()
          .flex_none()
          .gap(6)
          .child(div().text_size(11.5).text_color(t.dim).child(this.isGoal ? "长期目标描述" : "具体问题"))
          .child(
            Input.new(this.input)
              .h(38)
              .px(10)
              .rounded(8)
              .border_1()
              .border_color(this.inputFocused ? t.accent : t.input)
              .bg(t.background)
              .text_size(13)
              .text_color(t.foreground)
          )
      )
      // Parent domain picker
      .when(!this.isGoal, (el) =>
        el.child(
          v_flex()
            .flex_1()
            .min_h(0)
            .gap(6)
            .child(div().flex_none().text_size(11.5).text_color(t.dim).child("挂接到课题树节点"))
            .child(
              v_flex()
                .id("aa-parent-list")
                .flex_1()
                .min_h(0)
                .overflow_y_scrollbar()
                .track_scroll(this.scroll)
                .gap(4)
                .children(
                  this.parents.length > 0
                    ? this.parents.map((p) =>
                        h_flex()
                          .id(`aa-p-${p.id}`)
                          .w_full()
                          .px(9)
                          .py(5)
                          .gap(8)
                          .items_center()
                          .rounded(6)
                          .cursor_pointer()
                          .bg(this.parentId === p.id ? t.selected : t.surface)
                          .border_1()
                          .border_color(this.parentId === p.id ? t.accent : t.border)
                          .hover((s) => s.bg(this.parentId === p.id ? t.selected : t.raised))
                          .on_click((_e, cx) => {
                            this.parentId = p.id;
                            cx.notify();
                          })
                          .child(
                            div()
                              .text_size(11)
                              .text_color(this.parentId === p.id ? t.accent : t.dim)
                              .child(this.parentId === p.id ? "●" : "○")
                          )
                          .child(div().flex_1().truncate().text_size(12).child(p.title))
                          .child(div().text_size(10.5).text_color(t.dim).child(p.id))
                      )
                    : [div().text_size(11.5).text_color(t.dim).child("默认挂接到根课题 (root)")]
                )
            )
        )
      )
      .when(this.isGoal, (el) => el.child(div().flex_1()))
      // Error line
      .when(Boolean(this.error), (el) =>
        el.child(div().flex_none().text_size(11.5).text_color(t.blocked).child(this.error))
      )
      // Actions
      .child(
        h_flex()
          .flex_none()
          .pt(4)
          .gap(8)
          .justify_end()
          .child(btn("aa-cancel", "取消", false, this.submitting, () => this.dismiss()))
          .child(btn("aa-add-study", "添加并学习", false, this.submitting, (_e, cx) => this.submit(true, cx)))
          .child(btn("aa-submit", this.submitting ? "提交中…" : "添加课题", true, this.submitting, (_e, cx) => this.submit(false, cx)))
      );
  }
}
