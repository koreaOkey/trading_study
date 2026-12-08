// Indicators (docs/mobile-replay.md §6) — filled in at stage 4.

import type { CandlestickData, IChartApi, Time } from "lightweight-charts";

import type { Market } from "./types";

export class Indicators {
  constructor(
    readonly chart: IChartApi,
    readonly market: Market,
  ) {}

  update(_data: CandlestickData<Time>[]): void {}

  chips(): HTMLElement | null {
    return null;
  }
}
