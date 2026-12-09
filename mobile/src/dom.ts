// Tiny DOM helpers (no framework).

type Child = Node | string | number | null | undefined | false;
type Props = Record<string, unknown>;

export function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Props = {},
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = String(value);
    else if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2), value as EventListener);
    } else if (key in el && key !== "list" && key !== "style") {
      (el as unknown as Record<string, unknown>)[key] = value;
    } else el.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    el.append(typeof child === "number" ? String(child) : child);
  }
  return el;
}

/** replaceChildren that skips null / false children. */
export function put(el: Element, ...children: Child[]): void {
  el.replaceChildren(
    ...children.flatMap((c) =>
      c === null || c === undefined || c === false ? [] : [typeof c === "number" ? String(c) : c],
    ),
  );
}

/** Segmented control: one button per option, `value` highlighted. */
export function seg<T extends string>(
  options: readonly (readonly [T, string])[],
  value: T | null,
  onPick: (value: T) => void,
  opts: { disabled?: (value: T) => boolean; small?: boolean } = {},
): HTMLElement {
  return h(
    "div",
    { class: `seg${opts.small ? " small" : ""}`, role: "group" },
    ...options.map(([key, label]) =>
      h(
        "button",
        {
          type: "button",
          class: key === value ? "on" : "",
          "aria-pressed": key === value ? "true" : "false",
          disabled: opts.disabled?.(key) ?? false,
          onclick: () => onPick(key),
        },
        label,
      ),
    ),
  );
}

export function toggle(label: string, on: boolean, onChange: (on: boolean) => void): HTMLElement {
  return h(
    "button",
    {
      type: "button",
      class: `tog${on ? " on" : ""}`,
      "aria-pressed": on ? "true" : "false",
      onclick: () => onChange(!on),
    },
    label,
  );
}

let toastTimer = 0;

export function toast(text: string, kind: "error" | "info" = "error"): void {
  let el = document.getElementById("toast");
  if (!el) {
    el = h("div", { id: "toast", role: "status", "aria-live": "polite" });
    document.body.append(el);
  }
  el.textContent = text;
  el.className = `toast ${kind} show`;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => el?.classList.remove("show"), 3200);
}

/** Toast with one action button (되돌리기); gone after ms. */
export function toastAction(text: string, label: string, fn: () => void, ms = 3000): void {
  let el = document.getElementById("toast");
  if (!el) {
    el = h("div", { id: "toast", role: "status", "aria-live": "polite" });
    document.body.append(el);
  }
  const box = el;
  const btn = h("button", { type: "button", class: "toast-act" }, label);
  const shown = Date.now();
  // Only while it is on screen: a faded toast must not catch taps (it once undid a
  // fill minutes later when the 주 tab under it was tapped).
  const expire = () => {
    btn.disabled = true;
    box.classList.remove("show");
  };
  btn.addEventListener("click", () => {
    if (btn.disabled || !box.classList.contains("show") || Date.now() - shown > ms + 250) {
      expire();
      return;
    }
    window.clearTimeout(toastTimer);
    expire();
    fn();
  });
  box.replaceChildren(h("span", {}, text), btn);
  box.className = "toast info act show";
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(expire, ms);
}

export function signedR(value: number | null | undefined, digits = 2): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${Math.abs(value).toFixed(digits)}R`;
}

export function tone(value: number | null | undefined): string {
  if (value == null) return "";
  return value > 0.005 ? "up" : value < -0.005 ? "down" : "";
}

interface Prefs {
  speed: string;
  near: boolean;
  newDay: boolean;
  cryptoStop: string;
  ind: { ich: boolean; vp: boolean; lower: boolean };
  res: Record<string, string>;
  market: string;
  style: string;
  mode: Record<string, string>;
  setup: string;
  maskSymbol: boolean;
  maskDate: boolean;
  maskPrice: string;
  size: number; // sheet-row 매수·매도 fraction
  dragPlay: boolean; // auto / fast-forward keeps running while an order line is dragged
  mult: number; // ⏩ speed multiplier (1 = 보통)
  acct: boolean; // 가상 계좌 환산 (1R = 계좌의 1%) in the 주문표
  autoFinish: boolean; // trade done (entries ≥ 100%, back to flat) → score and reveal
  quick: boolean; // 빠른 주문선: a buy line just below and a sell line just above the price
}

const PREFS_KEY = "trfj.prefs";
const DEFAULT_PREFS: Prefs = {
  speed: "normal",
  near: false,
  newDay: true,
  cryptoStop: "",
  ind: { ich: true, vp: true, lower: true },
  res: {},
  market: "any",
  style: "scalp",
  mode: { scalp: "random", swing: "random" },
  setup: "any",
  maskSymbol: false,
  maskDate: false,
  maskPrice: "crypto",
  size: 0.25,
  dragPlay: false,
  mult: 1,
  autoFinish: true,
  acct: true,
  quick: true,
};

const PHONE_IND = { ich: false, vp: false, lower: false };
const phone = (): boolean => typeof window !== "undefined" && window.innerWidth < 700;

export function prefs(): Prefs {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) ?? "{}") as Partial<Prefs> & { indV?: number };
    // §10 item 11 (12/8): phones start with the moving averages only; 일목·거래량
    //프로필·거래량/RSI are chips. Applied once to phones that saved the old default.
    if (saved.indV !== 2 && phone()) {
      const next = { ...saved, ind: { ...PHONE_IND }, indV: 2 };
      localStorage.setItem(PREFS_KEY, JSON.stringify(next));
      return { ...DEFAULT_PREFS, ...next };
    }
    return { ...DEFAULT_PREFS, ...saved };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(patch: Partial<Prefs>): void {
  localStorage.setItem(PREFS_KEY, JSON.stringify({ ...prefs(), ...patch }));
}

/** Pane height split [price, volume, RSI] kept per device after dragging a separator. */
export function paneSplit(): number[] | null {
  try {
    const v = JSON.parse(localStorage.getItem("trfj.panes") ?? "null") as unknown;
    return Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === "number" && x > 0) ? (v as number[]) : null;
  } catch {
    return null;
  }
}

export function savePaneSplit(split: number[]): void {
  localStorage.setItem("trfj.panes", JSON.stringify(split.map((x) => Math.round(x * 1000) / 1000)));
}

/** A small modal with choices; resolves to the chosen key (null = closed). */
export function choose(title: string, text: string, options: [string, string, string?][]): Promise<string | null> {
  return new Promise((resolve) => {
    const done = (v: string | null) => {
      back.remove();
      resolve(v);
    };
    const back = h(
      "div",
      { class: "modal-back", onclick: (e: Event) => e.target === back && done(null) },
      h(
        "div",
        { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": title },
        h("h3", {}, title),
        h("p", { class: "muted small" }, text),
        h(
          "div",
          { class: "modal-acts" },
          ...options.map(([key, label, cls]) => h("button", { type: "button", class: `btn ${cls ?? ""}`, onclick: () => done(key) }, label)),
        ),
      ),
    );
    document.body.append(back);
  });
}
