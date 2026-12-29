// Augment FSRS review dialog: fetches due cards via `augment _api due`, reveals answer,
// and submits ratings (1..4) via `augment _api rate`.

import { View, div } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import { exec, props, closeOverlay, theme, checking } from "herdr";

const RATING_TONES = {
  1: "blocked",
  2: "working",
  3: "done",
  4: "accent",
};

const RATING_SHORT = {
  1: "1 重来",
  2: "2 困难",
  3: "3 良好",
  4: "4 简单",
};

export default class AugmentReview extends View {
  init(_props, cx) {
    this.cards = [];
    this.index = 0;
    this.revealed = false;
    this.loading = false;
    this.submitting = false;
    this.reviewedCount = 0;
    this.reviewsToday = 0;
    this.error = null;
    this.startedAt = Date.now();
    this.cardStartedAt = Date.now();
    this.scroll = ScrollHandle.new();
    this.handle = cx.focus_handle();

    if (checking()) return;

    this.handle.focus();
    cx.timer.after(200, () => this.handle.focus());
    this.loadDue(cx);
  }

  dismiss() {
    const overlay = props()?.overlay;
    if (overlay) closeOverlay(overlay);
  }

  loadDue(cx) {
    this.loading = true;
    this.error = null;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", ["_api", "due"]);
        if (res.code === 0 && res.stdout.trim()) {
          const data = JSON.parse(res.stdout);
          this.cards = data.cards ?? [];
          this.reviewsToday = data.reviews_today ?? 0;
          this.index = 0;
          this.revealed = false;
          this.cardStartedAt = Date.now();
        } else {
          this.error = (res.stderr || res.stdout || "加载到期卡片失败").trim();
        }
      } catch (err) {
        const msg = String(err?.message ?? err);
        this.error = /not found|enoent|cannot start|program not found/i.test(msg)
          ? "未找到 augment 命令，请先安装：uv tool install git+https://github.com/brick-pid/augment"
          : msg;
      } finally {
        this.loading = false;
        cx.notify();
      }
    });
  }

  currentCard() {
    return this.cards[this.index] ?? null;
  }

  reveal(cx) {
    if (!this.currentCard() || this.revealed) return;
    this.revealed = true;
    cx.notify();
  }

  rate(rating, cx) {
    const card = this.currentCard();
    if (!card || !this.revealed || this.submitting) return;
    this.submitting = true;
    const durationMs = Math.max(0, Date.now() - this.cardStartedAt);
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await exec("augment", [
          "_api",
          "rate",
          card.id,
          String(rating),
          "--duration-ms",
          String(durationMs),
        ]);
        if (res.code !== 0) {
          this.error = (res.stderr || res.stdout || "提交评分失败").trim();
        } else {
          const data = JSON.parse(res.stdout);
          this.reviewedCount += 1;
          this.reviewsToday = data.reviews_today ?? this.reviewsToday + 1;
          this.index += 1;
          this.revealed = false;
          this.cardStartedAt = Date.now();
          this.error = null;
        }
      } catch (err) {
        const msg = String(err?.message ?? err);
        this.error = /not found|enoent|cannot start|program not found/i.test(msg)
          ? "未找到 augment 命令，请先安装：uv tool install git+https://github.com/brick-pid/augment"
          : msg;
      } finally {
        this.submitting = false;
        cx.notify();
      }
    });
  }

  onKey(e, cx) {
    if (e.key === "escape") {
      this.dismiss();
      cx.stop_propagation();
      return;
    }
    if (!this.currentCard()) return;
    if (!this.revealed && (e.key === " " || e.key === "space" || e.key === "enter")) {
      this.reveal(cx);
      cx.stop_propagation();
      return;
    }
    if (this.revealed && ["1", "2", "3", "4"].includes(e.key)) {
      this.rate(Number(e.key), cx);
      cx.stop_propagation();
    }
  }

  renderBody(t) {
    if (this.loading) {
      return v_flex()
        .flex_1()
        .items_center()
        .justify_center()
        .child(div().text_size(13).text_color(t.muted).child("正在加载到期卡片…"));
    }

    const card = this.currentCard();
    if (!card) {
      const doneMsg =
        this.reviewedCount > 0
          ? `本次已复习 ${this.reviewedCount} 张，今日累计 ${this.reviewsToday} 次。`
          : "当前没有到期卡片，保持得好！";
      return v_flex()
        .flex_1()
        .items_center()
        .justify_center()
        .gap(10)
        .child(div().text_size(18).font_semibold().text_color(t.done).child("✓ 到期卡片已清空"))
        .child(div().text_size(13).text_color(t.muted).child(doneMsg))
        .child(
          h_flex()
            .id("ar-done-btn")
            .mt(8)
            .h(34)
            .px(18)
            .items_center()
            .rounded(8)
            .bg(t.solid)
            .text_color(t.solid_foreground)
            .text_size(13)
            .font_medium()
            .cursor_pointer()
            .hover((s) => s.opacity(0.88))
            .on_click(() => this.dismiss())
            .child("完成")
        );
    }

    const isIdea = card.card_type === "idea";
    const badgeColor = isIdea ? t.accent : t.working;
    const badgeLabel = isIdea ? "思想卡 · 结论与直觉" : "结构卡 · 拆法与合法";

    return v_flex()
      .flex_1()
      .min_h(0)
      .gap(12)
      // Card meta
      .child(
        h_flex()
          .flex_none()
          .gap(8)
          .items_center()
          .child(
            div()
              .px(8)
              .py(3)
              .rounded(5)
              .bg(badgeColor + "24")
              .text_size(11)
              .font_semibold()
              .text_color(badgeColor)
              .child(badgeLabel)
          )
          .child(
            div()
              .flex_1()
              .truncate()
              .text_size(11.5)
              .text_color(t.dim)
              .child(`${card.quest_title} (${card.quest_id})`)
          )
          .child(div().text_size(11).text_color(t.dim).child(card.id))
      )
      // Scrollable Q&A area
      .child(
        v_flex()
          .id("ar-qa-scroll")
          .flex_1()
          .min_h(0)
          .overflow_y_scrollbar()
          .track_scroll(this.scroll)
          .gap(12)
          // Question box
          .child(
            v_flex()
              .w_full()
              .p(14)
              .gap(6)
              .rounded(10)
              .border_1()
              .border_color(t.border)
              .bg(t.surface)
              .child(div().text_size(11).font_semibold().text_color(t.dim).child("问"))
              .child(div().text_size(14.5).font_medium().text_color(t.foreground).child(card.question))
          )
          // Answer box (when revealed)
          .when(this.revealed, (el) =>
            el.child(
              v_flex()
                .w_full()
                .p(14)
                .gap(6)
                .rounded(10)
                .border_1()
                .border_color(t.done + "66")
                .bg(t.done + "14")
                .child(div().text_size(11).font_semibold().text_color(t.done).child("答"))
                .child(div().text_size(14).text_color(t.foreground).child(card.answer))
            )
          )
      )
      // Action footer
      .child(
        !this.revealed
          ? h_flex()
              .flex_none()
              .justify_center()
              .pt(4)
              .child(
                h_flex()
                  .id("ar-reveal-btn")
                  .h(38)
                  .px(24)
                  .items_center()
                  .rounded(9)
                  .bg(t.solid)
                  .text_color(t.solid_foreground)
                  .text_size(13)
                  .font_semibold()
                  .cursor_pointer()
                  .hover((s) => s.opacity(0.88))
                  .on_click((_e, cx) => this.reveal(cx))
                  .child("显示答案  (Space / Enter)")
              )
          : h_flex()
              .flex_none()
              .gap(8)
              .pt(4)
              .children(
                (card.previews ?? [1, 2, 3, 4].map((r) => ({ rating: r, interval: "" }))).map((p) => {
                  const tone = t[RATING_TONES[p.rating]] ?? t.accent;
                  return v_flex()
                    .id(`ar-rate-${p.rating}`)
                    .flex_1()
                    .py(8)
                    .px(8)
                    .gap(2)
                    .items_center()
                    .rounded(8)
                    .border_1()
                    .border_color(tone + "66")
                    .bg(tone + "1a")
                    .when(this.submitting, (el) => el.opacity(0.5))
                    .when(!this.submitting, (el) =>
                      el
                        .cursor_pointer()
                        .hover((s) => s.bg(tone + "30").border_color(tone))
                        .on_click((_e, cx) => this.rate(p.rating, cx))
                    )
                    .child(
                      div()
                        .text_size(12.5)
                        .font_semibold()
                        .text_color(tone)
                        .child(RATING_SHORT[p.rating] ?? String(p.rating))
                    )
                    .child(div().text_size(10.5).text_color(t.muted).child(p.interval || ""));
                })
              )
      );
  }

  render() {
    const t = theme();
    const total = this.cards.length;
    const progress = total > 0 && this.index < total ? `${this.index + 1} / ${total}` : `${this.reviewedCount} 完成`;

    return v_flex()
      .id("augment-review-dialog")
      .track_focus(this.handle)
      .on_key_down((e, cx) => this.onKey(e, cx))
      .size_full()
      .p(18)
      .gap(12)
      .bg(t.popover)
      .text_color(t.foreground)
      // Header
      .child(
        h_flex()
          .flex_none()
          .items_center()
          .gap(10)
          .child(div().flex_1().text_size(15).font_semibold().child("FSRS 间隔复习"))
          .child(
            div()
              .px(8)
              .py(3)
              .rounded(6)
              .bg(t.surface)
              .text_size(11.5)
              .text_color(t.muted)
              .child(progress)
          )
          .child(
            div()
              .id("ar-close")
              .px(6)
              .py(2)
              .rounded(4)
              .text_size(11)
              .text_color(t.dim)
              .cursor_pointer()
              .hover((s) => s.bg(t.hover).text_color(t.foreground))
              .on_click(() => this.dismiss())
              .child("Esc")
          )
      )
      .when(Boolean(this.error), (el) =>
        el.child(
          div()
            .flex_none()
            .p(8)
            .rounded(6)
            .bg(t.blocked + "22")
            .text_size(11.5)
            .text_color(t.blocked)
            .child(this.error)
        )
      )
      .child(this.renderBody(t));
  }
}
