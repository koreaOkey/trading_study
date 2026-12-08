// 주문표 (docs/mobile-replay.md §10.B): OKX-style order panel in the bottom sheet.
// 진입/청산 tabs, 지정가/시장가/조건부, price with ▲▼ and 현재가, a 0–100% slider
// of the plan size, TP/SL on new entries, "손절 시 −x.xR · 목표 시 +y.yR", then
// 미체결 주문 / 포지션 / 체결 내역 below. Colours: 매수/롱 red, 매도/숏 blue.

import { h, prefs, savePrefs, signedR, tone } from "./dom";
import { pct } from "./orders";
import type { PriceSpace } from "./ticks";
import type { Fill, LiveState, Market, PendingOrder } from "./types";

export type TicketType = "limit" | "market" | "trigger";
export type TicketTab = "open" | "close";
export type ListTab = "orders" | "position" | "fills";
export type Side = "buy" | "sell";

export interface TicketState {
  tab: TicketTab;
  type: TicketType;
  side: Side;
  price: number | null; // display; null = follow the current price
  fraction: number; // of the plan size (open) or of the holding (close), 0..1
  tpsl: boolean;
  tp: number | null;
  sl: number | null;
  list: ListTab;
  edit: string | null; // order id being edited in the list
  editPrice: number | null;
}

export function newTicket(): TicketState {
  return { tab: "open", type: "limit", side: "buy", price: null, fraction: prefs().size || 0.25, tpsl: false, tp: null, sl: null, list: "position", edit: null, editPrice: null };
}

export type Body = Record<string, unknown>;

export interface TicketContext {
  space: PriceSpace;
  market: Market;
  current: number; // display
  live: LiveState | null;
  planSide: "long" | "short" | "watch";
  planStop: number | null; // display
  planTarget: number | null; // display (first plan target)
  firstBar: boolean;
  done: boolean;
  fmtTime: (realS: number) => string;
  /** Send intents in order (stops at the first error). */
  send: (bodies: Body[], label: string) => void;
  rerender: () => void;
  sourceText: Record<string, string>;
}

const MAX_HOLD = 2; // 최대 보유 200%
const STEPS = [0, 0.25, 0.5, 0.75, 1];
const ACCOUNT: Record<Market, { size: number; unit: string; qty: string }> = {
  kr: { size: 100_000_000, unit: "원", qty: "주" },
  us: { size: 100_000, unit: "달러", qty: "주" },
  crypto: { size: 100_000, unit: "USDT", qty: "개" },
};

function money(v: number, market: Market): string {
  if (market === "kr") {
    if (Math.abs(v) >= 100_000_000) return `${(v / 100_000_000).toFixed(2)}억 원`;
    if (Math.abs(v) >= 10_000) return `${Math.round(v / 10_000).toLocaleString("ko-KR")}만 원`;
    return `${Math.round(v).toLocaleString("ko-KR")}원`;
  }
  const unit = market === "crypto" ? " USDT" : "달러";
  return `${Math.round(v).toLocaleString("en-US")}${unit}`;
}

/** 가상 계좌 (1R = 계좌의 1%): shares and money for `fraction` of the plan size. */
export function virtual(
  ctx: Pick<TicketContext, "market" | "live" | "space">,
  fraction: number,
  price: number,
): { qty: string; amount: string; r: string } | null {
  const r = ctx.live?.r_unit;
  if (!prefs().acct || !r) return null;
  const acct = ACCOUNT[ctx.market];
  const perR = acct.size * 0.01;
  const units = (perR / r) * fraction;
  const real = ctx.space.real(price);
  const qty = ctx.market === "crypto" ? units.toFixed(units < 10 ? 3 : 1) : Math.floor(units).toLocaleString("ko-KR");
  return { qty: `${qty}${acct.qty}`, amount: money(units * real, ctx.market), r: money(perR, ctx.market) };
}

function holding(live: LiveState | null): number {
  return live?.position_units ?? 0;
}

/** What the order would do in R: risk to the stop, reward to the target. */
function riskReward(ctx: TicketContext, t: TicketState, price: number): string {
  const r = ctx.live?.r_unit;
  if (!r) return "";
  const stop = t.tpsl && t.sl != null ? t.sl : ctx.live?.stop != null ? ctx.space.disp(ctx.live.stop) : ctx.planStop;
  const target = t.tpsl && t.tp != null ? t.tp : ctx.planTarget;
  const f = t.fraction;
  const real = (v: number) => ctx.space.real(v);
  const parts: string[] = [];
  if (stop != null) parts.push(`손절 시 ${signedR((-f * Math.abs(real(price) - real(stop))) / r, 1)}`);
  if (target != null) parts.push(`목표 시 ${signedR((f * Math.abs(real(target) - real(price))) / r, 1)}`);
  return parts.join(" · ");
}

function segs<T extends string>(items: [T, string][], on: T, pick: (v: T) => void, cls = ""): HTMLElement {
  return h(
    "div",
    { class: `tk-seg ${cls}`, role: "tablist" },
    ...items.map(([v, label]) =>
      h("button", { type: "button", role: "tab", class: v === on ? "on" : "", "aria-selected": String(v === on), onclick: () => pick(v) }, label),
    ),
  );
}

function priceInput(ctx: TicketContext, value: number, set: (v: number) => void, label: string, disabled = false): HTMLElement {
  const tick = ctx.space.tick(value);
  const input = h("input", {
    type: "text",
    inputmode: "decimal",
    value: ctx.space.fmt(value),
    "aria-label": label,
    disabled,
  }) as HTMLInputElement;
  input.addEventListener("change", () => {
    const v = Number(input.value.replace(/[^0-9.]/g, ""));
    if (Number.isFinite(v) && v > 0) set(ctx.space.round(v));
    else input.value = ctx.space.fmt(value);
  });
  return h(
    "div",
    { class: "tk-price" },
    h("span", { class: "k" }, label),
    input,
    h(
      "div",
      { class: "tk-steps" },
      h("button", { type: "button", "aria-label": "한 호가 위", disabled, onclick: () => set(ctx.space.round(value + tick)) }, "▲"),
      h("button", { type: "button", "aria-label": "한 호가 아래", disabled, onclick: () => set(ctx.space.round(value - tick)) }, "▼"),
    ),
    h("button", { type: "button", class: "tk-bbo", disabled, onclick: () => set(ctx.space.round(ctx.current)) }, "현재가"),
  );
}

/** 0·25·50·75·100% slider (dots, drag) + the number. */
function slider(fraction: number, set: (f: number) => void, max: number, disabled: boolean): HTMLElement {
  const track = h("div", { class: "tk-track", role: "slider", "aria-valuemin": "0", "aria-valuemax": String(Math.round(max * 100)), "aria-valuenow": String(Math.round(fraction * 100)), "aria-label": "비중", tabindex: "0" });
  const fill = h("div", { class: "tk-fill" });
  fill.style.width = `${Math.min(100, (fraction / max) * 100)}%`;
  track.append(fill, ...STEPS.map((s) => {
    const dot = h("span", { class: `tk-dot${fraction >= s * max - 1e-9 ? " on" : ""}` });
    dot.style.left = `${s * 100}%`;
    return dot;
  }));
  // While dragging only the bar moves; the value is set (and the panel redrawn) on release.
  let k = Math.min(1, fraction / max);
  let dragging = false;
  const at = (clientX: number) => {
    const r = track.getBoundingClientRect();
    k = Math.round(Math.max(0, Math.min(1, (clientX - r.left) / r.width)) * 20) / 20;
    fill.style.width = `${k * 100}%`;
    track.setAttribute("aria-valuenow", String(Math.round(k * max * 100)));
  };
  if (!disabled) {
    track.addEventListener("pointerdown", (e) => {
      dragging = true;
      try {
        track.setPointerCapture(e.pointerId);
      } catch {
        // synthetic events
      }
      at(e.clientX);
    });
    track.addEventListener("pointermove", (e) => {
      if (dragging) at(e.clientX);
    });
    const end = () => {
      if (!dragging) return;
      dragging = false;
      set(Math.round(k * max * 100) / 100);
    };
    track.addEventListener("pointerup", end);
    track.addEventListener("pointercancel", end);
    track.addEventListener("keydown", (e) => {
      const step = 0.25 * max;
      if (e.key === "ArrowRight") set(Math.min(max, fraction + step));
      if (e.key === "ArrowLeft") set(Math.max(0, fraction - step));
    });
  }
  return h(
    "div",
    { class: `tk-slider${disabled ? " off" : ""}` },
    track,
    h("div", { class: "tk-ticks" }, ...STEPS.map((s) => h("button", { type: "button", disabled, onclick: () => set(Math.round(s * max * 100) / 100) }, `${Math.round(s * 100)}%`))),
  );
}

/** The order panel (주문표). */
export function renderTicket(ctx: TicketContext, t: TicketState): HTMLElement {
  const held = holding(ctx.live);
  const long = held > 0 || (held === 0 && ctx.planSide !== "short");
  const closing = t.tab === "close";
  if (closing) t.side = held > 0 ? "sell" : "buy";
  const set = (patch: Partial<TicketState>) => {
    Object.assign(t, patch);
    ctx.rerender();
  };
  const market = t.type === "market";
  const price = market ? ctx.current : (t.price ?? ctx.current);
  const max = closing ? Math.abs(held) : 1;
  const disabled = ctx.done || (closing && held === 0);
  // 최대 매수/매도: same direction up to 200%; the other way closes what is held.
  const roomBuy = held >= 0 ? MAX_HOLD - held : -held;
  const roomSell = held <= 0 ? MAX_HOLD + held : held;
  const sizeText = closing ? `보유의 ${pct(held === 0 ? 0 : t.fraction / Math.abs(held))}` : `계획의 ${pct(t.fraction)}`;
  const v = virtual(ctx, t.fraction, price);
  const marketLocked = market && !ctx.firstBar;
  const kind = (side: Side): Body[] => {
    const f = Math.round(t.fraction * 1000) / 1000;
    const real = ctx.space.real(price);
    if (market) return [{ kind: side, fraction: f }];
    if (t.type === "trigger") return [{ kind: "place_trigger", side, fraction: f, price: real }];
    return [{ kind: "place_limit", side, fraction: f, price: real }];
  };
  const submit = (side: Side) => {
    if (t.fraction <= 0) return;
    const bodies = kind(side);
    if (!closing && t.tpsl) {
      const other: Side = side === "buy" ? "sell" : "buy";
      if (t.tp != null) bodies.push({ kind: "place_limit", side: other, fraction: Math.round(t.fraction * 1000) / 1000, price: ctx.space.real(t.tp) });
      if (t.sl != null) bodies.push({ kind: "move_stop", stop: ctx.space.real(t.sl) });
    }
    const typeName = market ? "시장가" : t.type === "trigger" ? "조건부" : "지정가";
    ctx.send(bodies, `${typeName} ${side === "buy" ? "매수" : "매도"} ${pct(t.fraction)}${market ? "" : ` · ${ctx.space.fmt(price)}`}`);
  };
  const triggerHint =
    t.type === "trigger"
      ? h("p", { class: "muted small" }, closing
          ? `${long ? "아래로 내려와 닿으면 매도(이탈 청산)" : "위로 올라와 닿으면 매수(이탈 청산)"} · 닿은 가격에, 건너뛰어 열리면 시가에 체결`
          : "현재가 위 = 돌파 매수, 아래 = 이탈 매도 · 닿으면 그 가격에, 건너뛰어 열리면 시가에 체결")
      : null;
  const tpsl = !closing
    ? h(
        "div",
        { class: "tk-tpsl" },
        h(
          "label",
          { class: "tk-check" },
          (() => {
            const box = h("input", { type: "checkbox" }) as HTMLInputElement;
            box.checked = t.tpsl;
            box.addEventListener("change", () => {
              const on = box.checked;
              const s = ctx.live?.stop != null ? ctx.space.disp(ctx.live.stop) : ctx.planStop;
              set({ tpsl: on, tp: t.tp ?? ctx.planTarget ?? ctx.space.round(price * (long ? 1.02 : 0.98)), sl: t.sl ?? s ?? ctx.space.round(price * (long ? 0.98 : 1.02)) });
            });
            return box;
          })(),
          "TP/SL (익절·손절 붙이기)",
        ),
        t.tpsl && t.tp != null ? priceInput(ctx, t.tp, (p) => set({ tp: p }), "익절(TP)") : null,
        t.tpsl && t.sl != null ? priceInput(ctx, t.sl, (p) => set({ sl: p }), "손절(SL)") : null,
      )
    : null;
  return h(
    "section",
    { class: "ticket" },
    h(
      "div",
      { class: "tk-top" },
      segs<TicketTab>([["open", "진입"], ["close", "청산"]], t.tab, (v) => set({ tab: v, fraction: v === "close" ? Math.abs(held) : prefs().size || 0.25 }), "tk-tabs"),
      h("span", { class: "tk-chip", title: "점수는 R 단위" }, "R 단위"),
    ),
    segs<TicketType>([["limit", "지정가"], ["market", "시장가"], ["trigger", "조건부"]], t.type, (v) => set({ type: v }), "tk-types"),
    market
      ? h("div", { class: "tk-price locked" }, h("span", { class: "k" }, "가격"), h("span", { class: "tk-mkt" }, ctx.firstBar ? `시장가 · 지금 봉 종가 ${ctx.space.fmt(ctx.current)}` : "시장가 · 첫 봉(▶)부터"))
      : priceInput(ctx, price, (p) => set({ price: p }), t.type === "trigger" ? "트리거 가격" : "가격", ctx.done),
    triggerHint,
    h("div", { class: "tk-amount" }, h("span", { class: "k" }, "수량"), h("b", {}, sizeText), v && !closing ? h("span", { class: "muted small" }, `≈ ${v.qty} · ${v.amount}`) : null),
    slider(t.fraction, (f) => set({ fraction: Math.max(0, Math.min(max, f)) }), Math.max(max, 0.0001), disabled),
    h(
      "div",
      { class: "tk-avail muted small" },
      h("span", {}, `보유 ${held > 0 ? "롱" : held < 0 ? "숏" : ""} ${pct(Math.abs(held))}`),
      h("span", {}, closing ? `청산 가능 ${pct(Math.abs(held))}` : `최대 매수 ${pct(Math.max(0, roomBuy))} · 최대 매도 ${pct(Math.max(0, roomSell))}`),
    ),
    tpsl,
    !closing ? h("div", { class: "tk-cost small" }, riskReward(ctx, t, price) || " ") : null,
    h(
      "div",
      { class: "tk-submit" },
      closing
        ? h(
            "button",
            { type: "button", class: `btn ${t.side}`, disabled: disabled || marketLocked || t.fraction <= 0, onclick: () => submit(t.side) },
            `${t.side === "sell" ? "매도" : "매수"} 청산 ${pct(t.fraction)}`,
          )
        : null,
      closing ? null : h("button", { type: "button", class: `btn buy${t.side === "buy" ? " pick" : ""}`, disabled: disabled || marketLocked || t.fraction <= 0, onclick: () => submit("buy") }, "매수/롱"),
      closing ? null : h("button", { type: "button", class: `btn sell${t.side === "sell" ? " pick" : ""}`, disabled: disabled || marketLocked || t.fraction <= 0, onclick: () => submit("sell") }, "매도/숏"),
    ),
    v ? h("p", { class: "muted small tk-acct" }, `가상 계좌 ${money(ACCOUNT[ctx.market].size, ctx.market)} · 1R = ${v.r} (⚙에서 끔)`) : null,
  );
}

function orderType(o: PendingOrder): string {
  if (o.trigger) return "조건부";
  if (o.order_id.startsWith("E")) return "계획 진입";
  if (o.order_id.startsWith("T")) return "계획 목표";
  return o.kind === "target" ? "지정가 청산" : "지정가";
}

/** 미체결 주문 / 포지션 / 체결 내역. */
export function renderLists(ctx: TicketContext, t: TicketState, onEditTicket: (patch: Partial<TicketState>) => void): HTMLElement {
  const live = ctx.live;
  const pending = live?.pending ?? [];
  const fills = live?.fills ?? [];
  const held = holding(live);
  const set = (patch: Partial<TicketState>) => {
    Object.assign(t, patch);
    ctx.rerender();
  };
  const tabs = segs<ListTab>(
    [
      ["orders", `미체결 주문 ${pending.length + (live?.stop != null ? 1 : 0)}`],
      ["position", `포지션${held ? " 1" : ""}`],
      ["fills", `체결 내역 ${fills.length}`],
    ],
    t.list,
    (v) => set({ list: v, edit: null }),
    "tk-list-tabs",
  );
  let body: HTMLElement;
  if (t.list === "orders") {
    body = pending.length || live?.stop != null
      ? h(
          "ul",
          { class: "tk-orders" },
          ...pending.map((o) => {
            const side = o.units > 0 ? "buy" : "sell";
            const editing = t.edit === o.order_id;
            const p = ctx.space.disp(o.price);
            return h(
              "li",
              { class: side },
              h("div", { class: "tk-o-main" }, h("b", {}, `${orderType(o)} · ${side === "buy" ? "매수" : "매도"}`), h("span", {}, `${pct(Math.abs(o.units))} · ${ctx.space.fmt(p)}`), h("span", { class: "muted small" }, ctx.space.distance(p, ctx.current))),
              h(
                "div",
                { class: "tk-o-act" },
                h("button", { type: "button", class: "btn", disabled: ctx.done, onclick: () => set({ edit: editing ? null : o.order_id, editPrice: p }) }, editing ? "닫기" : "수정"),
                h("button", { type: "button", class: "btn", disabled: ctx.done, onclick: () => ctx.send([{ kind: "cancel", order_id: o.order_id }], `주문 취소 · ${orderType(o)} ${ctx.space.fmt(p)}`) }, "취소"),
              ),
              editing && t.editPrice != null
                ? h(
                    "div",
                    { class: "tk-o-edit" },
                    priceInput(ctx, t.editPrice, (v) => set({ editPrice: v }), "새 가격"),
                    h("button", { type: "button", class: `btn pri`, onclick: () => (ctx.send([{ kind: "move_order", order_id: o.order_id, price: ctx.space.real(t.editPrice ?? p) }], `주문 옮김 · ${ctx.space.fmt(t.editPrice ?? p)}`), set({ edit: null })) }, "옮기기"),
                  )
                : null,
            );
          }),
          live?.stop != null
            ? h("li", { class: "stop" }, h("div", { class: "tk-o-main" }, h("b", {}, "손절(SL) · 보유 전체"), h("span", {}, ctx.space.fmt(ctx.space.disp(live.stop))), h("span", { class: "muted small" }, ctx.space.distance(ctx.space.disp(live.stop), ctx.current))))
            : null,
        )
      : h("p", { class: "muted small" }, "걸린 주문 없음");
  } else if (t.list === "position") {
    if (!held || live?.average_price == null) {
      body = h("p", { class: "muted small" }, "보유 없음");
    } else {
      const avg = ctx.space.disp(live.average_price);
      const v = virtual(ctx, Math.abs(held), avg);
      const exitSide: Side = held > 0 ? "sell" : "buy";
      const targets = pending.filter((o) => o.kind === "target");
      const tpText = targets.length ? targets.map((o) => ctx.space.fmt(ctx.space.disp(o.price))).join(", ") : "—";
      const slText = live.stop != null ? ctx.space.fmt(ctx.space.disp(live.stop)) : "—";
      const editing = t.edit === "pos";
      const tp = t.tp ?? (targets[0] ? ctx.space.disp(targets[0].price) : ctx.space.round(ctx.current * (held > 0 ? 1.02 : 0.98)));
      const sl = t.sl ?? (live.stop != null ? ctx.space.disp(live.stop) : ctx.space.round(ctx.current * (held > 0 ? 0.98 : 1.02)));
      body = h(
        "div",
        { class: `tk-pos ${held > 0 ? "buy" : "sell"}` },
        h("div", { class: "tk-pos-head" }, h("b", {}, `${held > 0 ? "롱" : "숏"} ${pct(Math.abs(held))}`), v ? h("span", { class: "muted small" }, `≈ ${v.qty} · ${v.amount}`) : null),
        h(
          "div",
          { class: "stats" },
          h("div", { class: "stat" }, h("span", {}, "평균가"), h("b", {}, ctx.space.fmt(avg))),
          h("div", { class: "stat" }, h("span", {}, "평가"), h("b", { class: tone(live.unrealized_r) }, signedR(live.unrealized_r ?? 0, 2))),
          h("div", { class: "stat" }, h("span", {}, "실현"), h("b", { class: tone(live.realized_r) }, signedR(live.realized_r ?? 0, 2))),
        ),
        h("p", { class: "small" }, `TP ${tpText} · SL ${slText}`),
        h(
          "div",
          { class: "row wrap tk-pos-act" },
          h("button", { type: "button", class: `btn ${exitSide}`, disabled: ctx.done || !ctx.firstBar, onclick: () => ctx.send([{ kind: exitSide, fraction: Math.abs(held) }], `시장가 청산 ${pct(Math.abs(held))}`) }, "시장가 청산"),
          h("button", { type: "button", class: "btn", disabled: ctx.done, onclick: () => onEditTicket({ tab: "close", type: "limit", price: ctx.space.round(ctx.current), fraction: Math.abs(held) }) }, "지정가 청산"),
          h("button", { type: "button", class: "btn", disabled: ctx.done, onclick: () => set({ edit: editing ? null : "pos", tp, sl }) }, editing ? "닫기" : "TP/SL"),
          h(
            "button",
            { type: "button", class: "btn", disabled: ctx.done || !ctx.firstBar, onclick: () => ctx.send([...pending.map((o) => ({ kind: "cancel", order_id: o.order_id })), { kind: exitSide, fraction: Math.abs(held) }], "모두 청산 · 주문 전부 취소") },
            "모두 청산",
          ),
        ),
        editing
          ? h(
              "div",
              { class: "tk-o-edit" },
              priceInput(ctx, tp, (p) => set({ tp: p }), "익절(TP)"),
              priceInput(ctx, sl, (p) => set({ sl: p }), "손절(SL)"),
              h(
                "button",
                {
                  type: "button",
                  class: "btn pri",
                  onclick: () => {
                    const bodies: Body[] = [];
                    const first = targets[0];
                    if (first) bodies.push({ kind: "move_order", order_id: first.order_id, price: ctx.space.real(tp) });
                    else bodies.push({ kind: "place_limit", side: exitSide, fraction: Math.abs(held), price: ctx.space.real(tp) });
                    bodies.push({ kind: "move_stop", stop: ctx.space.real(sl) });
                    ctx.send(bodies, `TP ${ctx.space.fmt(tp)} · SL ${ctx.space.fmt(sl)}`);
                    set({ edit: null });
                  },
                },
                "적용",
              ),
            )
          : null,
      );
    }
  } else {
    body = fills.length
      ? h(
          "ul",
          { class: "tk-fills" },
          ...[...fills].reverse().map((f: Fill) =>
            h(
              "li",
              { class: f.units > 0 ? "buy" : "sell" },
              h("span", { class: "muted small" }, ctx.fmtTime(f.time_s)),
              h("b", {}, `${f.units > 0 ? "매수" : "매도"} ${pct(Math.abs(f.units))}`),
              h("span", {}, ctx.space.fmt(ctx.space.disp(f.price))),
              h("span", { class: "muted small" }, `${ctx.sourceText[f.source] ?? f.source}${f.gap ? " · 갭" : ""}`),
            ),
          ),
        )
      : h("p", { class: "muted small" }, "체결 없음");
  }
  return h("section", { class: "tk-lists" }, tabs, body);
}

export function toggleAccount(on: boolean): void {
  savePrefs({ acct: on });
}
