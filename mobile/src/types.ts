// Server shapes (src/fractal_journal/server_replay.py, practice_models.py).

export type Market = "kr" | "us" | "crypto";
export type Phase = "issued" | "trading" | "finished";
/** [time_s (UTC), open, high, low, close, volume] */
export type Bar = [number, number, number, number, number, number];

export interface ChartBars {
  res: string;
  cursor_s: number;
  bars: Bar[];
  history_count: number;
  partial_last: boolean;
  d0_open_s: number;
  tz: string;
}

export interface PlanLevel {
  price: number;
  weight: number;
}

export interface PendingOrder {
  order_id: string;
  kind: "entry" | "target";
  price: number;
  units: number;
  weight: number;
  trigger?: boolean; // 조건부 (place_trigger)
}

export interface Fill {
  time_s: number;
  price: number;
  units: number;
  source: string;
  order_id: string | null;
  gap: boolean;
}

export interface LiveState {
  bar_count: number;
  last_bar_time_s: number | null;
  last_close: number | null;
  position_units: number;
  average_price: number | null;
  stop: number | null;
  pending: PendingOrder[];
  fills: Fill[];
  r_unit: number | null;
  realized_r: number | null;
  unrealized_r: number | null;
  hold_end_s: number;
  hold_ended: boolean;
}

export interface TradePlan {
  trend: string;
  today: string;
  side: "long" | "short" | "watch";
  entries: PlanLevel[];
  stop: number | null;
  targets: PlanLevel[];
  horizon_days: number;
  decision_resolution: string;
  exit_rule: string;
  no_stop: boolean;
  scenario?: string; // 그때 고른 이유
  tags?: string[];
  replay_time_s?: number; // cursor at the lock
}

export interface StylePreset {
  style: "scalp" | "swing";
  label: string;
  decision_resolutions: string[];
  horizons: number[];
  default_horizon: number;
  trend_exits: string[];
  trend_cap_days: number | null;
}

export interface StopChoice {
  key: string;
  label: string;
  ratio: number | null;
}

export interface SetupInfo {
  setup: string;
  label: string;
  conditions: string[];
  backtest: string;
  default_horizon: number;
  recommend_trend_exit: boolean;
  reference_rule: string;
  stops: StopChoice[];
  stop_note: string;
  decision_resolutions: string[];
}

export interface Window {
  day: string;
  open_utc: string;
  close_utc: string;
}

export interface PublicProblem {
  problem_id: string;
  market: Market;
  style: "scalp" | "swing";
  tv_symbol: string;
  name: string;
  day: string;
  windows: Window[];
  setup: SetupInfo | null;
}

export interface LeaderInfo {
  theme_key: string;
  theme_label: string;
  rank: number;
  score: number | null;
  beta60: number | null;
  top: string[];
  basis: string;
}

export interface DirectionCall {
  predicted: string;
  actual_move_atr: number | null;
  correct: boolean | null;
}

export interface SessionScore {
  scored_resolution: string;
  big_picture: {
    trend: string;
    today: string;
    d0: DirectionCall;
    followups: DirectionCall[];
    conclusion_days: number;
    conclusion_held: boolean | null;
  };
  execution: {
    actual_r: number | null;
    plan_r: number | null;
    diff_r: number | null;
    off_plan_fills: number;
    stop_widened: number;
    stop_tightened: number;
    cancels: number;
    adherent: boolean;
    traded: boolean;
    order_moves: number;
    new_limits: number;
  };
  luck: {
    samples: number;
    plan_percentile: number | null;
    actual_percentile: number | null;
    random_mean_r: number | null;
  } | null;
  reference: {
    rule: string;
    r: number | null;
    user_r_in_rule_units: number | null;
    diff_r: number | null;
    exit_reason: string | null;
  } | null;
  day_type: string;
  warnings: string[];
  live: LiveState;
}

export interface ServerOptions {
  mask_symbol: boolean;
  mask_date: boolean;
  mask_price: boolean;
}

export interface SessionView {
  session_id: string;
  phase: Phase;
  style: "scalp" | "swing";
  preset: StylePreset;
  problem: PublicProblem;
  plan: TradePlan | null;
  live: LiveState | null;
  score: SessionScore | null;
  day_type: string | null;
  feed: string;
  cursor_s: number | null;
  server_options: ServerOptions | null;
  issue_mode: string | null;
  leader: LeaderInfo | null;
  price_source: string | null;
  intents: { seq: number; kind: string }[];
}

export interface ServerInfo {
  decision_resolutions: string[];
  chart_resolutions: string[];
  hold_end_s: number | null;
  last_cursor_s: number | null;
  at_end: boolean;
  atr_price: number | null;
  ref_price: number | null;
  orders_open?: boolean; // added 12/8; older backends leave it out
  first_bar?: boolean; // §10 item 4: a bar revealed since the lock (fills, market orders)
}

export interface ServerView {
  session: SessionView;
  server: ServerInfo;
}

export interface StepResult extends ServerView {
  stopped_by: string;
  moved_bars: number;
  new_fills: Fill[];
  chart: ChartBars | null;
}

export interface SessionSummary {
  session_id: string;
  phase: Phase;
  style: "scalp" | "swing";
  market: Market;
  created_at_utc: string;
  cursor_s: number | null;
}

export interface VolumeProfileView {
  from_s: number;
  to_s: number;
  lo: number | null;
  step: number | null;
  rows: number[];
  poc: number | null;
  bars: number;
  source: string;
}

// ── 기록 tab (/records, docs/mobile-replay.md §9.12) ─────────────────────────
export interface RecordRow {
  session_id: string;
  feed: string; // server (phone) / tradingview (MacBook)
  phase: Phase;
  style: "scalp" | "swing";
  market: Market;
  name: string;
  tv_symbol: string;
  day: string;
  created_at_utc: string;
  finished_at_utc: string | null;
  theme_label: string | null;
  leader_rank: number | null;
  side: string | null;
  decision_resolution: string | null;
  actual_r: number | null;
  plan_r: number | null;
  diff_r: number | null;
  adherent: boolean | null;
  traded: boolean | null;
  luck_percentile: number | null;
  mask_symbol: boolean;
  mask_date: boolean;
}

export interface GroupStats {
  sessions: number;
  win_rate: number | null;
  mean_r: number | null;
  total_r: number;
}

export interface StyleStats {
  style: string;
  sessions_finished: number;
  overall: GroupStats;
  plan_overall: GroupStats;
  adherent: GroupStats;
  deviated: GroupStats;
  by_market: Record<string, GroupStats>;
  by_theme: Record<string, GroupStats>;
  by_decision_resolution: Record<string, GroupStats>;
  by_feed: Record<string, GroupStats>;
  mean_luck_percentile: number | null;
}

export interface RecordStats {
  sessions: number;
  stats: { sessions_finished: number; by_style: Record<string, StyleStats> };
  curve: { session_id: string; finished_at_utc: string | null; r: number; cumulative_r: number }[];
  mean_plan_gap_r: number | null;
  luck_min_sessions: number;
}

export interface RecordDetail {
  row: RecordRow;
  session: {
    plan: (TradePlan & { scenario?: string; tags?: string[] }) | null;
    intents: { seq: number; kind: string; price?: number | null; stop?: number | null; fraction?: number | null; side?: string | null; note?: string; tags?: string[]; replay_time_s: number }[];
    score: SessionScore | null;
    problem: PublicProblem & Record<string, unknown>;
  };
  has_views: boolean;
}
