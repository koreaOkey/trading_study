// Thin client for /api/practice/server/* (same origin as the app at /m/).

const TOKEN_KEY = "trfj.token";
const BASE = "/api/practice/server";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
  }
}

export function token(): string {
  return localStorage.getItem(TOKEN_KEY) ?? "";
}

export function setToken(value: string): void {
  if (value) localStorage.setItem(TOKEN_KEY, value.trim());
  else localStorage.removeItem(TOKEN_KEY);
}

/** `#token=...` in the address (set up a phone by opening one link). */
export function takeTokenFromHash(): void {
  const match = /(?:^|[#&])token=([^&]+)/.exec(location.hash);
  if (!match?.[1]) return;
  setToken(decodeURIComponent(match[1]));
  // keep the rest (#token=…&s/<id> opens that session)
  const rest = location.hash.slice(1).split("&").filter((p) => p && !p.startsWith("token=")).join("&");
  history.replaceState(null, "", location.pathname + location.search + (rest ? `#${rest}` : ""));
}

function detailCode(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{msg: "Value error, entry_weights_must_sum_100"}]
    const first = detail[0] as { msg?: string; loc?: unknown[] } | undefined;
    const msg = first?.msg ?? "invalid";
    return msg.replace(/^Value error, /, "");
  }
  return "error";
}

export async function api<T>(
  method: "GET" | "POST" | "PUT",
  path: string,
  body?: unknown,
): Promise<T> {
  const response = await fetch(BASE + path, {
    method,
    headers: {
      Authorization: `Bearer ${token()}`,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let code = `http_${response.status}`;
    try {
      code = detailCode(((await response.json()) as { detail?: unknown }).detail);
    } catch {
      // not JSON
    }
    throw new ApiError(response.status, code);
  }
  return (await response.json()) as T;
}

/** An image behind the token (thumbnails): an object URL, or null. */
export async function apiBlobUrl(path: string): Promise<string | null> {
  try {
    const response = await fetch(BASE + path, { headers: { Authorization: `Bearer ${token()}` } });
    if (!response.ok) return null;
    return URL.createObjectURL(await response.blob());
  } catch {
    return null;
  }
}

const MESSAGES: Record<string, string> = {
  invalid_api_token: "토큰이 맞지 않습니다. 다시 넣어 주세요.",
  api_token_required: "서버에 토큰이 설정되지 않았습니다.",
  no_problem_available: "조건에 맞는 문제가 없습니다. 시장·방식을 바꿔 보세요.",
  replay_bar_required: "첫 봉이 공개된 뒤 주문할 수 있습니다 (한 봉 ▶).",
  plan_not_locked: "계획을 먼저 잠가야 합니다.",
  plan_already_locked: "이미 계획을 잠갔습니다.",
  not_trading: "매매 중인 판이 아닙니다.",
  session_finished: "이미 끝난 판입니다.",
  after_hold_end: "평가 기간이 끝났습니다. 판 끝내기로 채점하세요.",
  order_not_pending: "이미 체결됐거나 없는 주문입니다.",
  stop_on_wrong_side: "손절이 진입가의 반대쪽에 있어야 합니다.",
  stop_required: "손절가가 필요합니다.",
  price_required: "가격이 필요합니다.",
  fraction_required: "수량이 필요합니다.",
  partial_exit_disabled: "이 판에서는 나눠 팔 수 없습니다.",
  entries_and_stop_required: "진입가와 손절가를 정하세요.",
  entry_weights_must_sum_100: "진입 비중 합이 100%여야 합니다.",
  target_weights_over_100: "목표 비중 합이 100%를 넘습니다.",
  target_on_wrong_side: "목표가는 진입가보다 이익 쪽에 있어야 합니다.",
  no_stop_plan_has_stop: "손절 없음 계획에 손절가가 있습니다.",
  resolution_not_offered: "이 판에서 쓸 수 없는 봉입니다.",
  horizon_not_offered: "이 판에서 쓸 수 없는 평가 기간입니다.",
  exit_rule_not_offered: "이 판에서 쓸 수 없는 청산 규칙입니다.",
  no_stop_not_offered: "이 셋업은 손절 없음을 쓸 수 없습니다.",
  watch_plan_disabled: "관망 계획은 쓸 수 없습니다.",
};

export function message(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code.startsWith("practice_session_not_found")) return "판을 찾을 수 없습니다.";
    return MESSAGES[error.code] ?? `오류: ${error.code}`;
  }
  if (error instanceof TypeError) return "서버에 연결하지 못했습니다.";
  return error instanceof Error ? error.message : String(error);
}

/** POST that answers with server-sent events (`data: {...}` per event). */
export async function* stream<T>(path: string, body: unknown, signal: AbortSignal): AsyncGenerator<T> {
  const response = await fetch(BASE + path, {
    method: "POST",
    headers: { Authorization: `Bearer ${token()}`, "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    let code = `http_${response.status}`;
    try {
      code = detailCode(((await response.json()) as { detail?: unknown }).detail);
    } catch {
      // not JSON
    }
    throw new ApiError(response.status, code);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += value;
    let cut: number;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      const event = /^event: (.+)$/m.exec(block)?.[1];
      const data = block
        .split("\n")
        .filter((l) => l.startsWith("data: "))
        .map((l) => l.slice(6))
        .join("\n");
      if (!data) continue;
      if (event === "error") throw new ApiError(409, (JSON.parse(data) as { code?: string }).code ?? "error");
      yield JSON.parse(data) as T;
    }
  }
}

/** A network failure (not a server answer). */
export const offline = (error: unknown): boolean => error instanceof TypeError || (error instanceof DOMException && error.name === "NetworkError");
